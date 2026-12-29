"""HWP·이미지 → PDF 변환 — M7(PRD §4-8 F7, §7).

`C:\\Users\\aros\\Dev\\PDF_Maker_260406\\src\\converter.py`(PC마다 사용자 계정 경로가
다름 — 이 저장소 기준은 `C:\\Users\\KBS\\Dev\\PDF_Maker_260406`)에서 그대로 복사·포팅.
방향은 단방향만(HWP→PDF, 이미지→PDF) — PDF→HWP·PDF→이미지는 원본(PDF_Maker)에도 없고
이번 범위 밖(사용자 확인, 2026-09-09).

이 파일이 이식하는 것은 로직뿐 아니라 함정 회피까지 포함한다(CLAUDE.md "기존
PDF_Maker와의 관계" 참조):
- `SaveAs("PDF")` 금지 — 한컴에 저장된 인쇄 '모아 찍기'(PrintMethod=4)를 물려받아
  2-up 가로 PDF로 나온다. `PrintToPDFEx` + `PrintMethod=0`을 쓴다.
- `img_doc.tobytes()` 금지 — PyMuPDF 1.27+에서 assert 실패. `insert_image(stream=...)`도
  촬영 방향(EXIF)을 무시하므로 `convert_to_pdf()`를 쓴다.
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import fitz  # PyMuPDF

SUPPORTED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp"}
SUPPORTED_HWP_SUFFIXES = {".hwp", ".hwpx"}


class ConversionError(Exception):
    pass


def resolve_output_path(path: Path) -> Path:
    """path가 이미 있으면 뒤에 _1, _2 ...를 붙여 비어있는 경로를 찾는다."""
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    i = 1
    while True:
        candidate = parent / f"{stem}_{i}{suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def _is_lock_error(e: Exception) -> bool:
    msg = str(e)
    return "Permission denied" in msg or "cannot remove file" in msg or "used by another" in msg or "File exists" in msg


def _save_with_retry(save_fn: Callable[[Path], None], desired_path: Path, attempts: int = 5) -> Path:
    """desired_path(또는 그 충돌회피본)에 save_fn으로 저장, 잠김이면 다음 후보로 재시도.

    실측(2026-09-09, 사용자 보고) — 우클릭 "PDF Studio로 병합"을 짧은 간격으로 여러 번
    실행하면(예: 여러 파일조합을 연달아 테스트) 매번 같은 기본 이름("병합.pdf")을 먼저
    고르는데, 직전 결과가 PDF Studio 창에 열려 있어 잠긴 상태다. `resolve_output_path`가
    처음 한 번 존재 여부를 확인한 뒤 실제 저장(HWP 변환 등으로 수 초~수십 초 걸림)까지
    시간차가 있어, 그 사이 동시에 실행 중인 다른 변환·병합이 같은 후보 이름을 먼저
    차지할 수 있다 — 그 결과가 `code=2: cannot remove file '...': Permission denied`
    (fitz.Document.save가 기존 파일을 열린 채로 덮어쓰려 할 때의 에러)로 나타남을 재현
    확인했다. 저장 시점에 다시 한번 잠김을 확인하고, 잠겨 있으면 다음 후보 이름으로
    넘어가는 재시도 루프로 근본 해결한다."""
    stem = desired_path.stem
    suffix = desired_path.suffix
    parent = desired_path.parent
    candidate = resolve_output_path(desired_path)
    for attempt in range(attempts):
        try:
            save_fn(candidate)
            return candidate
        except Exception as e:
            if attempt == attempts - 1 or not _is_lock_error(e):
                raise
            i = attempt + 1
            candidate = parent / f"{stem}_{i}{suffix}"
            while candidate.exists():
                i += 1
                candidate = parent / f"{stem}_{i}{suffix}"
    raise ConversionError(f"저장할 파일명을 찾지 못함(다른 프로그램이 계속 사용 중): {desired_path}")


def _wait_for_file(dst: Path, timeout: float = 30.0) -> bool:
    """비동기 프린터 스풀 대비: 파일이 생기고 크기가 안정될 때까지 대기."""
    deadline = time.time() + timeout
    last = -1
    stable = 0
    while time.time() < deadline:
        if dst.exists():
            size = dst.stat().st_size
            if size > 0 and size == last:
                stable += 1
                if stable >= 2:  # 연속 2회 동일 크기 → 쓰기 완료로 간주
                    return True
            else:
                stable = 0
            last = size
        time.sleep(0.3)
    return dst.exists() and dst.stat().st_size > 0


def _hwp_save_pdf(hwp, dst: Path) -> None:
    """열려 있는 현재 한글 문서를 dst(PDF)로 저장. 모아찍기(2-up) 방지.

    (한컴 개발자 포럼 forum.developer.hancom.com/t/saveas-pdf/1670 + PDF_Maker에서
    2026-07-22 실조건검증) Hancom PDF 프린터 경로가 실패하면 SaveAs로 폴백(2-up이라도
    PDF는 생성).
    """
    dst.unlink(missing_ok=True)
    try:
        pset = hwp.HParameterSet.HPrint
        hwp.HAction.GetDefault("PrintToPDFEx", pset.HSet)
        pset.PrinterName = "Hancom PDF"
        pset.FileName = str(dst)
        pset.PrintMethod = 0  # 0=자동 인쇄(1쪽씩) / 4=2쪽 모아찍기
        pset.PrintToFile = 1
        if hwp.HAction.Execute("PrintToPDFEx", pset.HSet) and _wait_for_file(dst):
            return
    except Exception:
        pass
    dst.unlink(missing_ok=True)  # 스풀 잔여 파일 제거(이중쓰기 방지)
    hwp.SaveAs(str(dst), "PDF", "")
    if not dst.exists():
        raise ConversionError("PDF 저장 실패 (PrintToPDFEx·SaveAs 모두 실패)")


def _hwp_session_convert(
    jobs: List[Tuple[Path, Path]],
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Tuple[List[Path], List[Tuple[Path, Exception]]]:
    """한컴오피스 COM 1세션으로 각 (src, dst) HWP를 dst(PDF)로 저장.

    한컴 미설치·pywin32 미설치·개별 변환 실패는 예외로 잡아 errors에 담고 나머지는
    계속 진행한다. dst가 이미 있으면 덮어씀(충돌 해소는 호출측 책임).
    반환: (성공한 dst 목록, [(src, 예외)] 실패 목록)
    """
    done: List[Path] = []
    errors: List[Tuple[Path, Exception]] = []
    if not jobs:
        return done, errors

    try:
        import pythoncom
        import win32com.client
    except ImportError:
        e = ConversionError("pywin32 미설치 — HWP 변환 불가")
        return done, [(src, e) for src, _ in jobs]

    pythoncom.CoInitialize()
    hwp = None
    try:
        try:
            hwp = win32com.client.Dispatch("HWPFrame.HwpObject")
            try:
                # 보안 승인창('모두 허용') 억제. PC당 1회 레지스트리 등록이 있어야
                # 효과 있음(PDF_Maker install.py의 _register_security_module 참조 —
                # PC 전역 설정이라 PDF_Maker가 이미 등록했으면 이 프로젝트에서 재등록
                # 불필요).
                hwp.RegisterModule("FilePathCheckDLL", "FilePathCheckerModule")
            except Exception:
                pass
            try:
                hwp.SetMessageBoxMode(0x1)  # 확인만 있는 정보성 팝업 자동 확인
            except Exception:
                pass
        except Exception:
            e = ConversionError("한컴오피스(한글) 미설치 또는 COM 사용 불가")
            return done, [(src, e) for src, _ in jobs]

        for i, (src, dst) in enumerate(jobs):
            try:
                hwp.Open(str(src), "", "versionwarning:False;suspendpassword:True")
                _hwp_save_pdf(hwp, dst)
                done.append(dst)
                try:
                    hwp.Clear(1)  # 현재 문서 닫기(변경 무시)
                except Exception:
                    pass
            except Exception as e:
                errors.append((src, e))
            if progress_cb:
                progress_cb(i + 1, len(jobs), src.name)
    finally:
        if hwp is not None:
            try:
                hwp.Quit()
            except Exception:
                pass
        pythoncom.CoUninitialize()

    return done, errors


def hwp_to_pdf(hwp_path: Path, output_path: Optional[Path] = None) -> Path:
    """단일 HWP를 PDF로 변환. output_path 미지정 시 원본 옆 .pdf(충돌 시 _N)."""
    dst = output_path or resolve_output_path(hwp_path.with_suffix(".pdf"))
    done, errors = _hwp_session_convert([(hwp_path, dst)])
    if errors:
        raise errors[0][1]
    return dst


def hwp_batch_to_pdf(
    hwp_paths: List[Path],
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Tuple[List[Path], List[Tuple[Path, Exception]]]:
    """여러 HWP를 각각 원본 옆 PDF로 개별 변환(한컴 1세션). (성공 목록, 실패 목록) 반환."""
    jobs = [(p, resolve_output_path(p.with_suffix(".pdf"))) for p in hwp_paths]
    return _hwp_session_convert(jobs, progress_cb)


def image_to_pdf(img_path: Path) -> Path:
    # 병합과 같은 방식(convert_to_pdf). 쪽을 만들어 insert_image로 원본 바이트를 넣으면
    # 촬영 방향(EXIF)이 무시돼 세로로 찍은 휴대폰 사진이 옆으로 눕는다(2026-12-29).
    # JPEG 원본은 다시 압축되지 않고 그대로 들어간다.
    # img_doc.tobytes()는 PDF 전용이라 이미지 문서에 쓰면 PyMuPDF 1.27+에서 크래시한다.
    img_doc = fitz.open(str(img_path))
    pdf_bytes = img_doc.convert_to_pdf()
    img_doc.close()
    doc = fitz.open("pdf", pdf_bytes)
    output = resolve_output_path(img_path.with_suffix(".pdf"))
    doc.save(str(output))
    doc.close()
    return output


def convert_to_pdf(path: Path) -> Path:
    """확장자로 변환 함수를 골라 단일 파일을 PDF로 변환. 지원 안 하는 확장자·존재하지
    않는 파일이면 예외.

    존재 확인이 필요한 이유(실측) — 한컴 `hwp.Open()`은 없는 경로를 주면 예외 대신
    새 빈 문서를 여는 것으로 보인다: 없는 .hwp 경로로 `hwp_to_pdf`를 호출하면 예외 없이
    빈 1쪽짜리 PDF가 조용히 만들어짐을 확인했다(2026-09-09) — 우클릭에서 파일이
    선택된 뒤 지워지는 것 같은 드문 경합에서도 조용한 빈 PDF 대신 명확한 에러가 나오게
    이 계층에서 막는다."""
    if not path.exists():
        raise ConversionError(f"파일을 찾을 수 없음: {path}")
    suffix = path.suffix.lower()
    if suffix in SUPPORTED_HWP_SUFFIXES:
        return hwp_to_pdf(path)
    if suffix in SUPPORTED_IMAGE_SUFFIXES:
        return image_to_pdf(path)
    raise ConversionError(f"지원하지 않는 확장자: {suffix}")


def merge_to_pdf(
    file_paths: List[Path],
    output_path: Path,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Tuple[Path, List[Tuple[Path, Exception]]]:
    """여러 파일(이미지·PDF·HWP 혼합)을 output_path(또는 잠겨 있으면 그 다음 후보 이름)
    하나의 PDF로 순서대로 병합.

    HWP는 한컴 COM 1세션으로 임시 PDF 일괄 변환 후 합친다(승인창 1회·성능).
    반환: (실제로 저장된 경로, [(실패한 path, 예외)]) — 개별 실패는 건너뛰고 계속 진행.
    저장 경로가 output_path와 다를 수 있다(`_save_with_retry` 참조) — 호출측은 반드시
    이 반환값을 써야 한다, output_path를 그대로 믿으면 안 된다."""
    hwp_paths = [
        p for p in file_paths
        if p.suffix.lower() in SUPPORTED_HWP_SUFFIXES and p.exists()
    ]
    hwp_pdf_map: dict[Path, Path] = {}
    # 존재하지 않는 HWP 경로는 배치에서 미리 뺀다 — 한컴 hwp.Open()이 없는 경로를
    # 예외 대신 새 빈 문서로 여는 것으로 보여(실측 확인, 2026-09-09) 그대로 두면
    # 조용히 빈 페이지가 병합 결과에 섞여 들어간다.
    hwp_errors: dict[Path, Exception] = {
        p: ConversionError(f"파일을 찾을 수 없음: {p}")
        for p in file_paths
        if p.suffix.lower() in SUPPORTED_HWP_SUFFIXES and not p.exists()
    }
    temp_pdfs: List[Path] = []
    if hwp_paths:
        tmp_dir = Path(tempfile.gettempdir())
        jobs = [
            (p, tmp_dir / f"pdfstudio_hwp_{os.getpid()}_{idx}.pdf")
            for idx, p in enumerate(hwp_paths)
        ]
        for p, dst in jobs:
            hwp_pdf_map[p] = dst
        temp_pdfs = [dst for _, dst in jobs]
        _, errs = _hwp_session_convert(jobs)
        for src, e in errs:
            hwp_errors[src] = e

    result = fitz.open()
    errors: List[Tuple[Path, Exception]] = []
    total = len(file_paths)

    try:
        for i, path in enumerate(file_paths):
            try:
                if not path.exists():
                    raise ConversionError(f"파일을 찾을 수 없음: {path}")
                if path.suffix.lower() in SUPPORTED_HWP_SUFFIXES:
                    if path in hwp_errors:
                        raise hwp_errors[path]
                    src = fitz.open(str(hwp_pdf_map[path]))
                    try:
                        result.insert_pdf(src)
                    finally:
                        src.close()
                else:
                    src = fitz.open(str(path))
                    try:
                        if src.is_pdf:
                            result.insert_pdf(src)
                        else:
                            pdf_bytes = src.convert_to_pdf()
                            pdf_src = fitz.open("pdf", pdf_bytes)
                            result.insert_pdf(pdf_src)
                            pdf_src.close()
                    finally:
                        src.close()
            except Exception as e:
                errors.append((path, e))
            if progress_cb:
                progress_cb(i + 1, total, path.name)

        if result.page_count == 0:
            # fitz.Document.save()는 0쪽 문서에서 ValueError("cannot save with zero
            # pages")를 던진다(실측 확인, 2026-09-09) — 선택된 파일이 전부 실패했을 때
            # 이 원시 예외 대신 다른 실패들과 같은 형태(ConversionError)로 통일한다.
            result.close()
            raise ConversionError("병합할 파일이 하나도 성공하지 못함")
        saved_path = _save_with_retry(lambda p: result.save(str(p)), output_path)
        result.close()
    finally:
        for tp in temp_pdfs:
            try:
                tp.unlink(missing_ok=True)
            except Exception:
                pass
    return saved_path, errors
