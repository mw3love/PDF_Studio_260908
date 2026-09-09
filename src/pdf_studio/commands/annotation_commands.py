from __future__ import annotations

from typing import Callable

from PySide6.QtGui import QUndoCommand

from ..pdf.document import ANNOTATION_KIND_LABELS, PdfDocument

OnChanged = Callable[[], None]


class AddAnnotationCommand(QUndoCommand):
    """새 주석 하나를 만든다(M4, PRD §4-7 F6). geometry 타입은 kind에 달렸다 —
    PdfDocument.add_annotation() 문서 참조. redo마다 다시 만들므로 annotation_id도 매번
    새로 발급된다(M3 InsertPagesCommand가 redo마다 source_path를 다시 읽는 것과 같은 패턴)."""

    def __init__(
        self,
        document: PdfDocument,
        page_index: int,
        kind: str,
        geometry: object,
        content: str,
        on_changed: OnChanged,
        color: tuple[float, float, float] | None = None,
    ):
        super().__init__(f"{ANNOTATION_KIND_LABELS.get(kind, kind)} 추가")
        self._document = document
        self._page_index = page_index
        self._kind = kind
        self._geometry = geometry
        self._content = content
        self._color = color
        self._on_changed = on_changed
        self._annotation_id: str | None = None

    @property
    def page_index(self) -> int:
        return self._page_index

    @property
    def annotation_id(self) -> str | None:
        """redo 이후에만 의미 있다 — 방금 만든 주석을 자동 선택하는 데 씀(PRD §4-7 미세규칙)."""
        return self._annotation_id

    def redo(self) -> None:
        self._annotation_id = self._document.add_annotation(
            self._page_index, self._kind, self._geometry, self._content, self._color
        )
        self._on_changed()

    def undo(self) -> None:
        assert self._annotation_id is not None, "redo 없이 undo가 호출됨"
        self._document.delete_annotation(self._page_index, self._annotation_id)
        self._annotation_id = None
        self._on_changed()


class DeleteAnnotationCommand(QUndoCommand):
    """주석 목록 패널에서 삭제. undo는 삭제 당시 읽어둔 geometry/content로 다시 만든다
    (바이트 단위 복원은 아니다 — 페이지 삭제(DeletePageCommand)와 달리 fitz에 단일 주석을
    바이트로 내보내는 손쉬운 경로가 없어서다. 위치·모양·색·내용이 모두 같은 새 주석이
    생기므로 사용자가 보기엔 완전한 복원과 구별되지 않는다)."""

    def __init__(
        self,
        document: PdfDocument,
        page_index: int,
        annotation_id: str,
        kind: str,
        geometry: object,
        content: str,
        on_changed: OnChanged,
        color: tuple[float, float, float] | None = None,
    ):
        super().__init__(f"{ANNOTATION_KIND_LABELS.get(kind, kind)} 삭제")
        self._document = document
        self._page_index = page_index
        self._annotation_id = annotation_id
        self._kind = kind
        self._geometry = geometry
        self._content = content
        self._color = color
        self._on_changed = on_changed

    def redo(self) -> None:
        self._document.delete_annotation(self._page_index, self._annotation_id)
        self._on_changed()

    def undo(self) -> None:
        self._annotation_id = self._document.add_annotation(
            self._page_index, self._kind, self._geometry, self._content, self._color
        )
        self._on_changed()
