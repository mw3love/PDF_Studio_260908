from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from .pdf import convert_pipeline
from .ui.main_window import MainWindow


def _report_errors(errors: list[tuple[Path, Exception]], verb: str) -> None:
    if not errors:
        return
    lines = "\n".join(f"- {p.name}: {e}" for p, e in errors)
    QMessageBox.warning(None, f"{verb} 일부 실패", f"다음 파일은 {verb}하지 못했습니다:\n{lines}")


def _convert_paths(paths: list[Path]) -> Path | None:
    """우클릭 'PDF Studio로 변환' — 선택된 각 파일을 PDF로 변환하고 첫 성공 결과를 연다.

    다중 선택(Windows MultiSelectModel="Player")은 이 프로세스 한 번에 전체 파일을
    넘겨받는다. HWP가 여럿이면 파일마다 개별로 `hwp_to_pdf`(매번 한컴 세션을 새로
    열고 닫음)를 부르는 대신 `hwp_batch_to_pdf`로 한 세션에 몰아서 처리한다 — 승인창이
    파일 수만큼 반복해서 뜨는 것과 Dispatch/Quit 왕복 비용을 피한다(자기검토로 발견,
    2026-09-09: 첫 구현은 파일마다 세션을 새로 열고 있었음).
    """
    hwp_paths = [p for p in paths if p.suffix.lower() in convert_pipeline.SUPPORTED_HWP_SUFFIXES]
    other_paths = [p for p in paths if p not in hwp_paths]

    done: list[Path] = []
    errors: list[tuple[Path, Exception]] = []

    if hwp_paths:
        hwp_done, hwp_errors = convert_pipeline.hwp_batch_to_pdf(hwp_paths)
        done.extend(hwp_done)
        errors.extend(hwp_errors)

    for path in other_paths:
        try:
            done.append(convert_pipeline.convert_to_pdf(path))
        except Exception as e:  # noqa: BLE001 — 파일별로 개별 보고하기 위해 폭넓게 잡음
            errors.append((path, e))

    _report_errors(errors, "변환")
    return done[0] if done else None


def _merge_paths(paths: list[Path]) -> Path | None:
    """우클릭 'PDF Studio로 병합' — 선택된 파일들을 한 PDF로 합쳐서 연다."""
    if not paths:
        return None
    output = convert_pipeline.resolve_output_path(paths[0].parent / "병합.pdf")
    try:
        errors = convert_pipeline.merge_to_pdf(paths, output)
    except Exception as e:  # noqa: BLE001 — 전부 실패(0쪽) 등 merge_to_pdf 자체가 던지는
        # 예외까지 여기서 잡아야 한다 — 안 잡으면 QApplication.exec() 전에 죽어 창이
        # 아예 안 뜬다(자기검토로 발견·재현: fitz.Document.save()는 0쪽 문서에서
        # ValueError를 던짐, 2026-09-09).
        _report_errors([(paths[0], e)], "병합")
        return None
    _report_errors(errors, "병합")
    return output if output.exists() else None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    subcommand, rest = (args[0], args[1:]) if args else (None, [])

    open_path: Path | None = None
    if subcommand in ("convert", "merge"):
        app = QApplication(sys.argv[:1])
        paths = [Path(p) for p in rest]
        open_path = _convert_paths(paths) if subcommand == "convert" else _merge_paths(paths)
    else:
        app = QApplication(sys.argv)
        if args:  # 개발용: `python run.py <pdf경로>`로 특정 파일을 바로 열기(우클릭 메뉴는
            # 안 씀 — context_menu.py는 convert/merge 두 서브커맨드만 등록)
            open_path = Path(args[0])

    window = MainWindow()
    window.show()
    if open_path is not None and open_path.exists():
        window.open_file_at_path(open_path)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
