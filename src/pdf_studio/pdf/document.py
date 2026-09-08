from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

import fitz
from PySide6.QtCore import QPointF, QRectF, QSizeF
from PySide6.QtGui import QImage, QPixmap

from .render_cache import LRUCache

# 페이지는 이 배율(72dpi 기준 2배 = 144dpi)로 한 번만 래스터화하고, 줌은 QGraphicsItem
# 변환(setScale)으로 처리한다 — 줌마다 재래스터화하면 캐시가 있어도 60fps가 안 나온다
# (PRD §5 N6). 200% 안팎까지는 이 고정 해상도로 충분히 선명하고, 그 이상은 Qt의
# SmoothTransformation이 보간한다.
RENDER_SCALE_FACTOR = 2.0

# 페이지 렌더 캐시 상한(개수). 100쪽 문서를 무제한 캐시하면 메모리 상한이 없어지므로
# "설계 전제"(PRD)에 맞춰 처음부터 상한을 둔다. 구체 수치는 추정치 — 화면에 동시에
# 보이는 페이지 수(보통 2~3장) 대비 여유 있게 잡음.
DEFAULT_CACHE_SIZE = 24

# 이미지를 페이지로 변환할 때 가정하는 해상도. 이미지 픽셀 크기를 이 dpi로 나눠 페이지의
# pt 크기를 정한다 — 실제 원본 dpi 메타데이터는 신뢰할 수 없는 경우가 많아(스캔·스크린샷)
# 문서 페이지들과 비슷한 크기감을 주는 상수 하나로 통일한다(M3, PRD §4-6 F5).
IMAGE_PAGE_DPI = 150.0

INSERTABLE_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}

# fitz 주석 타입 이름 → 이 앱이 다루는 7종 키(M4, PRD §4-7 F6). 목록 패널·undo는 이 7종만
# 대상으로 한다 — 인식 못 하는 타입(외부 PDF에 이미 있던 Popup/Widget/Link 등)은
# list_annotations()에서 제외하지만, 화면에서 사라지면 안 되므로 오버레이 렌더(뷰어 쪽)는
# 이것과 무관하게 페이지의 모든 주석을 그린다 — 이 매핑은 어디까지나 "우리가 만들고
# 지울 수 있는 것"의 판정용이다.
ANNOTATION_TYPE_TO_KIND = {
    "Highlight": "highlight",
    "Underline": "underline",
    "StrikeOut": "strikeout",
    "Ink": "ink",
    "Square": "shape",
    "FreeText": "freetext",
    "Text": "note",
}

ANNOTATION_KIND_LABELS = {
    "highlight": "하이라이트",
    "underline": "밑줄",
    "strikeout": "취소선",
    "ink": "잉크",
    "shape": "도형",
    "freetext": "텍스트 상자",
    "note": "메모",
}

# 주석 기본색(0~1 RGB, fitz 관례). 코랄(#da7756)은 크롬 강조색이라 문서 위에 그려지는
# 마크업 색으로는 안 씀 — 하이라이트/밑줄/취소선/도형은 관용적인 색을 그대로 채택.
_HIGHLIGHT_COLOR = (1.0, 0.92, 0.30)
_UNDERLINE_COLOR = (0.15, 0.4, 0.95)
_STRIKEOUT_COLOR = (0.9, 0.2, 0.2)
_SHAPE_COLOR = (0.85, 0.47, 0.34)  # 코랄과 가깝지만 살짝 진하게 — 도형 테두리 전용
_INK_COLOR = (0.05, 0.05, 0.05)


@dataclass(frozen=True)
class AnnotationEntry:
    """주석 목록 패널·삭제 undo가 쓰는 뷰. geometry는 kind별로 다른 타입을 담는다 —
    add_annotation()에 그대로 다시 넘기면 삭제된 주석을 복원할 수 있다(undo-of-delete).

    annotation_id는 xref가 아니라 PDF `/NM`(고유 이름) 필드다 — 실측으로 확인한 이유:
    xref는 페이지가 바이트로 복사됐다가 다시 삽입될 때(M3 DeletePageCommand.undo가
    insert_pdf로 페이지를 되살릴 때) 새로 매겨지지만, `/NM`에 심어둔 값은 그 복사를
    그대로 통과한다. 주석 추가 → 그 페이지 삭제 → undo → 다시 undo(주석 추가 취소)
    시퀀스를 xref로 추적하면 두 번째 undo가 "그 페이지의 주석이 아님"으로 실패했다
    (재현·확인함) — `/NM` 기반으로 바꿔 이 크로스-마일스톤 상호작용을 근본적으로 고쳤다."""

    page_index: int
    annotation_id: str
    kind: str  # ANNOTATION_TYPE_TO_KIND의 값 중 하나
    content: str
    rect: QRectF  # 페이지-로컬 pt, 오버레이 그리기·점프용(모든 kind 공통)
    geometry: object  # QRectF(highlight/underline/strikeout/shape/freetext) | list[list[QPointF]](ink) | QPointF(note)


def classify_insertable(path: Path) -> str | None:
    """확장자로 삽입 가능 종류를 판정. "pdf" / "image" / None(지원 안 함, 예: .hwp — M7 범위)."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return "pdf"
    if suffix in INSERTABLE_IMAGE_SUFFIXES:
        return "image"
    return None


def _qrectf_to_fitz(rect: QRectF) -> fitz.Rect:
    return fitz.Rect(rect.left(), rect.top(), rect.right(), rect.bottom())


class PdfOpenError(Exception):
    """손상·PDF 아님·암호 보호 등으로 열 수 없을 때 — fitz의 다양한 예외를 감싸 호출자가
    한 타입으로 잡을 수 있게 한다(self-review에서 발견: 이전엔 무가드로 전파돼 이전 문서를
    닫은 뒤 실패하면 뷰어가 빈 화면인 채로 멈췄음)."""


class PdfDocument:
    """fitz 문서 래퍼. 페이지 크기 조회와 캐시된 픽스맵 렌더를 제공한다."""

    def __init__(self, path: Path, cache_size: int = DEFAULT_CACHE_SIZE):
        self.path = Path(path)
        try:
            self._doc = fitz.open(str(self.path))
        except Exception as exc:  # fitz는 손상 파일에 RuntimeError 등 다양한 예외를 던짐
            raise PdfOpenError(f"PDF를 열 수 없음: {self.path.name} ({exc})") from exc
        if self._doc.needs_pass:
            self._doc.close()
            raise PdfOpenError(f"암호로 보호된 PDF는 아직 지원하지 않음: {self.path.name}")
        self._cache: LRUCache[int, QPixmap] = LRUCache(max_size=cache_size)
        self._dirty = False

    @property
    def is_dirty(self) -> bool:
        """마지막 저장 이후 바뀐 게 있는가 — N3 자동저장이 이걸로 저장 여부를 건너뛴다."""
        return self._dirty

    @property
    def page_count(self) -> int:
        return self._doc.page_count

    def page_size_pt(self, index: int) -> QSizeF:
        rect = self._doc[index].rect
        return QSizeF(rect.width, rect.height)

    def render(self, index: int) -> QPixmap:
        """고정 배율(RENDER_SCALE_FACTOR)로 렌더링한 픽스맵. 캐시 hit면 즉시 반환.

        annots=False로 래스터화한다(M4) — 주석은 PdfViewerWidget이 별도 오버레이
        아이템으로 그린다(대화형 선택·즉시 추가/삭제 반영을 위해서는 픽스맵 재렌더보다
        그쪽이 싸다). fitz 기본값(annots=True)을 그대로 쓰면 주석을 추가한 뒤 캐시가
        비워져 재렌더될 때 픽스맵에도 같은 주석이 구워져 오버레이와 겹쳐 이중으로
        그려진다 — 원인은 fitz get_pixmap의 기본 동작이고 이 한 줄로 원천 차단한다."""
        cached = self._cache.get(index)
        if cached is not None:
            return cached

        page = self._doc[index]
        matrix = fitz.Matrix(RENDER_SCALE_FACTOR, RENDER_SCALE_FACTOR)
        pix = page.get_pixmap(matrix=matrix, alpha=False, annots=False)
        image_format = QImage.Format.Format_RGB888
        image = QImage(pix.samples, pix.width, pix.height, pix.stride, image_format).copy()
        pixmap = QPixmap.fromImage(image)
        self._cache.put(index, pixmap)
        return pixmap

    def cached(self, index: int) -> QPixmap | None:
        return self._cache.get(index)

    def search_page(self, index: int, query: str) -> list[QRectF]:
        """페이지 한 쪽에서 문구가 있는 위치의 bbox 목록(pt, page_size_pt와 같은 좌표계).

        PRD §4-5 F4 — 텍스트 PDF 전용(난이도 낮음, search_for가 bbox까지 반환). 스캔본
        OCR 검색(M6)은 별도 범위."""
        if not query:
            return []
        rects = self._doc[index].search_for(query)
        return [QRectF(r.x0, r.y0, r.width, r.height) for r in rects]

    def search_document(self, query: str) -> list[tuple[int, QRectF]]:
        """문서 전체에서 검색 — (페이지 인덱스, bbox) 목록, 페이지 순 그대로.

        PRD §4-5 "검색 범위: 현재 문서 전체" — 다중 문서로의 확장은 범위 밖."""
        results: list[tuple[int, QRectF]] = []
        if not query:
            return results
        for index in range(self.page_count):
            results.extend((index, rect) for rect in self.search_page(index, query))
        return results

    # ---- 페이지 구성 편집 (M3, PRD §4-6 F5) ----
    #
    # 아래 메서드들은 모두 self._doc를 그 자리에서 변경한다. 구조가 바뀌면(페이지 수·순서가
    # 달라지면) 기존 캐시의 인덱스가 더 이상 같은 페이지를 가리키지 않으므로 항상 전체
    # 캐시를 비운다 — 이 연산들은 프레임마다 일어나지 않으므로 부분 무효화 최적화는 하지
    # 않는다. 디스크 반영은 save()/save_as()(M4)가 담당 — 여기서는 메모리만 바꾼다.

    def insert_pdf(self, index: int, source_path: Path) -> int:
        """source_path의 모든 페이지를 index 앞에 삽입. 삽입된 페이지 수를 반환한다(undo용)."""
        try:
            src = fitz.open(str(source_path))
        except Exception as exc:
            raise PdfOpenError(f"삽입할 PDF를 열 수 없음: {source_path.name} ({exc})") from exc
        try:
            if src.needs_pass:
                raise PdfOpenError(f"암호로 보호된 PDF는 삽입할 수 없음: {source_path.name}")
            count = src.page_count
            self._doc.insert_pdf(src, start_at=index)
        finally:
            src.close()
        self._dirty = True
        self._cache.clear()
        return count

    def insert_image(self, index: int, image_path: Path) -> None:
        """이미지 한 장을 새 페이지로 만들어 index 앞에 삽입한다.

        페이지 크기는 IMAGE_PAGE_DPI로 이미지 픽셀 크기를 환산해 정한다. `insert_image`에
        `stream=`으로 바이트를 직접 넘긴다 — PRD §7의 `tobytes()` assert 실패 함정은
        PdfDocument 자체를 tobytes()하는 별개 경로 얘기지만, 같은 이유로 파일 경로 문자열
        대신 바이트 스트림을 쓰는 쪽이 더 안전하다고 판단해 통일했다.
        """
        try:
            pix = fitz.Pixmap(str(image_path))
        except Exception as exc:
            raise PdfOpenError(f"이미지를 열 수 없음: {image_path.name} ({exc})") from exc
        width_pt = pix.width * 72.0 / IMAGE_PAGE_DPI
        height_pt = pix.height * 72.0 / IMAGE_PAGE_DPI

        img_doc = fitz.open()
        page = img_doc.new_page(width=width_pt, height=height_pt)
        page.insert_image(fitz.Rect(0, 0, width_pt, height_pt), stream=image_path.read_bytes())
        self._doc.insert_pdf(img_doc, start_at=index)
        img_doc.close()
        self._dirty = True
        self._cache.clear()

    def delete_page(self, index: int) -> bytes:
        """index 페이지를 지우고, 되돌릴 수 있도록 그 페이지 하나짜리 PDF 바이트를 반환한다."""
        buf = fitz.open()
        buf.insert_pdf(self._doc, from_page=index, to_page=index)
        data = buf.tobytes()
        buf.close()
        self._doc.delete_page(index)
        self._dirty = True
        self._cache.clear()
        return data

    def insert_page_bytes(self, index: int, data: bytes) -> None:
        """delete_page가 반환한 바이트를 index 앞에 되돌린다(undo 전용)."""
        src = fitz.open(stream=data, filetype="pdf")
        self._doc.insert_pdf(src, start_at=index)
        src.close()
        self._dirty = True
        self._cache.clear()

    def move_page(self, from_index: int, to_index: int) -> None:
        """from_index 페이지를 to_index 위치로 옮긴다 — list.insert와 같은 규약
        (뺀 다음 그 자리에 넣는 최종 위치 기준). fitz의 move_page(pno, to)는 'to 위치에 있던
        페이지 앞에 넣는다'는 다른 규약이라(제거로 인덱스가 밀리는 경우 1칸 어긋남) 여기서
        보정한다 — 5쪽 문서로 모든 (from, to) 조합을 list.insert 기준과 대조해 검증함."""
        if from_index == to_index:
            return
        fitz_to = to_index if to_index < from_index else to_index + 1
        if fitz_to >= self._doc.page_count:
            fitz_to = -1
        self._doc.move_page(from_index, fitz_to)
        self._dirty = True
        self._cache.clear()

    def rotate_page(self, index: int, delta: int) -> int:
        """index 페이지를 delta도(90 단위) 회전하고, 되돌리기용 이전 회전값을 반환한다."""
        page = self._doc[index]
        previous = page.rotation
        page.set_rotation((previous + delta) % 360)
        self._dirty = True
        self._cache.clear()
        return previous

    def set_page_rotation(self, index: int, rotation: int) -> None:
        """rotate_page가 반환한 이전 값으로 되돌린다(undo 전용)."""
        self._doc[index].set_rotation(rotation % 360)
        self._dirty = True
        self._cache.clear()

    # ---- 주석 (M4, PRD §4-7 F6) ----
    #
    # 픽스맵 캐시는 건드리지 않는다 — render()가 annots=False로 래스터화하므로 주석은
    # 픽스맵에 안 구워지고, PdfViewerWidget이 오버레이 아이템으로 그린다. 그래서 이 아래
    # 메서드들은 self._cache.clear()를 호출하지 않는다(M3 구조 편집과의 의도적 차이).

    def add_annotation(self, page_index: int, kind: str, geometry: object, content: str = "") -> str:
        """kind별로 알맞은 fitz 주석을 만들고 annotation_id(고유 `/NM`)를 반환한다(undo가
        삭제 대상을 찾는 키 — xref가 아니다: 페이지가 통째로 복사됐다 되돌아오는 경우
        (M3 페이지 삭제 undo)에도 살아남는 값이어야 해서 xref 대신 이 방식을 쓴다.
        자세한 이유는 AnnotationEntry 문서 참조).

        geometry 타입은 kind에 달렸다 — highlight/underline/strikeout/shape/freetext는
        QRectF(페이지-로컬 pt), ink는 list[list[QPointF]](스트로크 목록), note는
        QPointF(아이콘이 놓일 위치). list_annotations()가 돌려주는 AnnotationEntry.geometry를
        그대로 다시 넘기면 삭제된 주석을 복원할 수 있다(DeleteAnnotationCommand.undo)."""
        page = self._doc[page_index]
        if kind == "highlight":
            annot = page.add_highlight_annot(quads=_qrectf_to_fitz(geometry))
            annot.set_colors(stroke=_HIGHLIGHT_COLOR)
        elif kind == "underline":
            annot = page.add_underline_annot(quads=_qrectf_to_fitz(geometry))
            annot.set_colors(stroke=_UNDERLINE_COLOR)
        elif kind == "strikeout":
            annot = page.add_strikeout_annot(quads=_qrectf_to_fitz(geometry))
            annot.set_colors(stroke=_STRIKEOUT_COLOR)
        elif kind == "shape":
            annot = page.add_rect_annot(_qrectf_to_fitz(geometry))
            annot.set_colors(stroke=_SHAPE_COLOR)
        elif kind == "freetext":
            annot = page.add_freetext_annot(_qrectf_to_fitz(geometry), content)
        elif kind == "note":
            point: QPointF = geometry  # type: ignore[assignment]
            annot = page.add_text_annot((point.x(), point.y()), content)
        elif kind == "ink":
            strokes = [[(p.x(), p.y()) for p in stroke] for stroke in geometry]  # type: ignore[union-attr]
            annot = page.add_ink_annot(strokes)
            annot.set_colors(stroke=_INK_COLOR)
            annot.set_border(width=2)
        else:
            raise ValueError(f"알 수 없는 주석 종류: {kind}")
        if content and kind not in ("freetext", "note"):
            annot.set_info(content=content)
        annotation_id = uuid.uuid4().hex
        annot.set_name(annotation_id)
        annot.update()
        self._dirty = True
        return annotation_id

    def delete_annotation(self, page_index: int, annotation_id: str) -> bool:
        """annotation_id(`/NM`)로 주석을 지운다. 존재하지 않으면 조용히 False를 반환한다
        (예외를 던지지 않는다) — 실측으로 발견한 크로스-마일스톤 상호작용 때문이다:
        xref 기반이던 초기 구현에서는 주석을 단 페이지를 삭제했다가 undo하면(M3
        DeletePageCommand.undo → insert_page_bytes) 그 페이지의 주석은 되살아나지만
        insert_pdf가 페이지를 복사하는 과정에서 xref가 새로 매겨져, 그 뒤
        AddAnnotationCommand.undo()가 원래 xref로 지우려 하면 "그 페이지의 주석이
        아님" 예외로 앱 전체가 죽었다(재현·확인함). `/NM`은 이 복사를 그대로 통과하는
        게 확인돼(실측) 지금은 이걸 키로 쓴다 — 그래도 False 반환 경로는 남겨둔다.
        같은 종류의 아직 못 찾은 경로가 또 있을 수 있고, 예외로 죽는 것보다는
        "이 주석은 이미 없음"으로 조용히 넘어가는 쪽이 훨씬 안전한 실패 모드라서다."""
        page = self._doc[page_index]
        for annot in page.annots():
            if annot.info.get("name") == annotation_id:
                page.delete_annot(annot)
                self._dirty = True
                return True
        return False

    def list_annotations(self) -> list[AnnotationEntry]:
        """주석 목록 패널이 쓰는 목록 — 이 앱이 아는 7종만 대상(PRD §4-7). 인식 못 하는
        타입은 여기서 제외되지만(삭제·재생성 규약이 없음) 화면에서는 여전히 보인다 —
        iter_all_annotation_rects()가 이것과 별개로 페이지의 모든 주석을 그린다."""
        entries: list[AnnotationEntry] = []
        for page_index in range(self.page_count):
            page = self._doc[page_index]
            for annot in page.annots():
                kind = ANNOTATION_TYPE_TO_KIND.get(annot.type[1])
                if kind is None:
                    continue
                annotation_id = annot.info.get("name")
                if not annotation_id:
                    continue  # 이 앱이 만들지 않은(NM 없는) 동종 타입 — 삭제 대상 아님
                r = annot.rect
                rect = QRectF(r.x0, r.y0, r.width, r.height)
                content = annot.info.get("content", "")
                if kind == "ink":
                    geometry: object = [
                        [QPointF(x, y) for x, y in stroke] for stroke in annot.vertices
                    ]
                elif kind == "note":
                    geometry = QPointF(r.x0, r.y0)
                else:
                    geometry = QRectF(rect)
                entries.append(AnnotationEntry(page_index, annotation_id, kind, content, rect, geometry))
        return entries

    def iter_all_annotation_rects(self) -> list[tuple[int, QRectF, str | None, list | None]]:
        """오버레이 렌더 전용 — 페이지의 모든 주석을 (페이지 인덱스, rect, kind|None,
        strokes|None)으로 돌려준다. kind가 None이면 이 앱이 만들지 않은 타입(예: 다른
        뷰어에서 이미 있던 주석)이라는 뜻 — 그래도 안 그리면 "열었더니 주석이 사라짐"이
        되므로 회색 등 일반 스타일로라도 그린다(list_annotations()와의 의도적 비대칭).
        strokes는 kind=="ink"일 때만 값이 있다(list[list[tuple[float,float]]], 페이지-로컬
        pt) — 잉크는 사각형 테두리로는 원래 손글씨 모양이 안 보이므로 실제 경로를 그대로
        넘겨 뷰어가 곡선 그대로 그리게 한다."""
        results: list[tuple[int, QRectF, str | None, list | None]] = []
        for page_index in range(self.page_count):
            for annot in self._doc[page_index].annots():
                r = annot.rect
                rect = QRectF(r.x0, r.y0, r.width, r.height)
                kind = ANNOTATION_TYPE_TO_KIND.get(annot.type[1])
                strokes = annot.vertices if kind == "ink" else None
                results.append((page_index, rect, kind, strokes))
        return results

    # ---- 저장 (M4, PRD §9 완료 기준: "저장·재열람 일치") ----

    def save(self) -> None:
        """열었던 경로 그대로 덮어쓴다. incremental=True로 변경분만 append —
        실측(2026-09-08)으로 확인: Windows에서 열려 있는 파일을 통째로 다시 쓰고
        os.replace로 교체하려 하면 PermissionError(파일이 다른 프로세스에 의해 사용 중)가
        나지만, incremental 저장은 같은 파일 핸들에 쓰기만 하므로 이 문제가 없다.
        구조 편집(삽입/삭제/순서변경/회전) 뒤에도 incremental 저장이 되는 것도 실측 확인.
        드물게 incremental이 안 먹는 상태(예: 저장 방식이 섞인 문서)에 대비해 실패하면
        close+replace+reopen 경로로 한 번 더 시도한다."""
        try:
            self._doc.save(str(self.path), incremental=True, encryption=0)
        except Exception:
            self._save_full_same_path()
        self._dirty = False

    def _save_full_same_path(self) -> None:
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        self._doc.save(str(tmp_path), garbage=3, deflate=True)
        self._doc.close()
        try:
            os.replace(tmp_path, self.path)
            self._doc = fitz.open(str(self.path))
        except Exception:
            # self.path로 교체는 실패했지만(예: 다른 프로세스가 잠금) 방금 저장한 내용은
            # tmp_path에 온전히 있다 — self._doc를 닫아둔 채로 두면 다음 렌더·편집 호출이
            # 전부 "closed document" 예외로 앱이 죽는다. 최소한 거기서라도 다시 열어
            # 메모리 상태를 살려두고(사용자는 save_failed로 안내받음), 원인이 풀리면
            # 다음 저장 시도부터 정상 경로로 돌아온다.
            self._doc = fitz.open(str(tmp_path))
            raise

    def save_as(self, new_path: Path) -> None:
        """다른 경로로 전체 저장하고, 이후 save()가 그 경로를 대상으로 하도록 전환한다.

        incremental 저장은 "열었던 바로 그 파일"에만 되므로(실측: ValueError('incremental
        needs original file')) 새 경로로 저장한 뒤에는 그 경로로 다시 열어야 다음 저장부터
        다시 incremental이 먹는다. PdfDocument 객체(self) 자체는 그대로 유지하므로(속을
        바꿔치기할 뿐) 이미 만들어진 QUndoCommand들이 들고 있는 document 참조는 계속
        유효하다 — undo 스택을 끊지 않는다."""
        self._doc.save(str(new_path), garbage=3, deflate=True)
        self._doc.close()
        self._doc = fitz.open(str(new_path))
        self.path = Path(new_path)
        self._dirty = False
        self._cache.clear()

    def set_evict_callback(self, callback) -> None:
        self._cache.set_on_evict(callback)

    def ensure_cache_capacity(self, min_size: int) -> None:
        """상한을 필요한 만큼만 키운다(줄이지 않음).

        self-review에서 발견: 동시 가시 페이지 수가 캐시 상한(기본 24)을 넘으면
        한 번의 _update_visible_pages() 루프 안에서 방금 렌더한 페이지가 같은 루프의
        나중 렌더에 밀려 빈 화면이 되는 버그가 있었다(작은 페이지 PDF를 큰 화면에서
        저배율로 볼 때 재현). 매 프레임 무제한 확장이 아니라 "지금 필요한 만큼만" 키우므로
        일반 문서(A4 등)는 기본값 그대로 유지된다.
        """
        self._cache.ensure_capacity(min_size)

    def close(self) -> None:
        self._doc.close()
