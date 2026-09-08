from __future__ import annotations

from pathlib import Path
from typing import Callable, Literal

from PySide6.QtGui import QUndoCommand

from ..pdf.document import PdfDocument

OnChanged = Callable[[], None]


class InsertPagesCommand(QUndoCommand):
    """PDF 전체 또는 이미지 한 장을 페이지로 index 앞에 삽입 (M3, PRD §4-6 F5).

    redo 때마다 source_path를 다시 읽으므로, 삽입 후 원본 파일이 옮겨지거나 지워지면
    redo가 실패할 수 있다 — 같은 세션 안에서의 삽입/undo/redo만 지원 범위로 본다."""

    def __init__(
        self,
        document: PdfDocument,
        index: int,
        source_path: Path,
        kind: Literal["pdf", "image"],
        on_changed: OnChanged,
        text: str = "페이지 삽입",
    ):
        super().__init__(text)
        self._document = document
        self._index = index
        self._source_path = source_path
        self._kind = kind
        self._on_changed = on_changed
        self._inserted_count = 0

    @property
    def inserted_count(self) -> int:
        """이 삽입으로 늘어난 페이지 수 — redo 이후에만 의미 있다(여러 파일을 연속
        드롭했을 때 다음 파일의 삽입 위치를 커서처럼 밀어주는 데 씀)."""
        return self._inserted_count

    def redo(self) -> None:
        if self._kind == "pdf":
            self._inserted_count = self._document.insert_pdf(self._index, self._source_path)
        else:
            self._document.insert_image(self._index, self._source_path)
            self._inserted_count = 1
        self._on_changed()

    def undo(self) -> None:
        for _ in range(self._inserted_count):
            self._document.delete_page(self._index)
        self._on_changed()


class DeletePageCommand(QUndoCommand):
    """단일 페이지 삭제. undo는 삭제 시 보관한 페이지 바이트를 그대로 되꽂는다."""

    def __init__(self, document: PdfDocument, index: int, on_changed: OnChanged, text: str = "페이지 삭제"):
        super().__init__(text)
        self._document = document
        self._index = index
        self._on_changed = on_changed
        self._page_data: bytes | None = None

    def redo(self) -> None:
        self._page_data = self._document.delete_page(self._index)
        self._on_changed()

    def undo(self) -> None:
        assert self._page_data is not None, "redo 없이 undo가 호출됨"
        self._document.insert_page_bytes(self._index, self._page_data)
        self._on_changed()


class RotatePageCommand(QUndoCommand):
    """페이지 회전(90도 단위). undo는 회전 전 값을 그대로 복원(90도씩 반대로 돌리는 게 아니라
    저장해 둔 절대값으로 복원 — 부동소수 없는 정수 연산이라 누적 오차 걱정은 없지만, 180도
    회전처럼 delta가 90의 배수가 아닌 값이어도 항상 정확히 되돌아오게 하는 쪽이 더 단순하다)."""

    def __init__(
        self, document: PdfDocument, index: int, delta: int, on_changed: OnChanged, text: str = "페이지 회전"
    ):
        super().__init__(text)
        self._document = document
        self._index = index
        self._delta = delta
        self._on_changed = on_changed
        self._previous_rotation = 0

    def redo(self) -> None:
        self._previous_rotation = self._document.rotate_page(self._index, self._delta)
        self._on_changed()

    def undo(self) -> None:
        self._document.set_page_rotation(self._index, self._previous_rotation)
        self._on_changed()


class MovePageCommand(QUndoCommand):
    """페이지 순서변경(리스트 드래그). from_index/to_index는 list.insert 규약(최종 위치 기준)."""

    def __init__(
        self,
        document: PdfDocument,
        from_index: int,
        to_index: int,
        on_changed: OnChanged,
        text: str = "페이지 순서변경",
    ):
        super().__init__(text)
        self._document = document
        self._from_index = from_index
        self._to_index = to_index
        self._on_changed = on_changed

    def redo(self) -> None:
        self._document.move_page(self._from_index, self._to_index)
        self._on_changed()

    def undo(self) -> None:
        self._document.move_page(self._to_index, self._from_index)
        self._on_changed()
