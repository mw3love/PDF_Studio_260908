from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QAbstractItemView, QListWidget, QWidget


class PageListWidget(QListWidget):
    """페이지 구성 모드의 좌측 세로 리스트(PRD §3-3) — 내부 순서변경과 탐색기 파일
    드래그를 모두 받는다.

    Qt의 `InternalMove` 기본 드롭 처리는 모델 인덱스를 자기가 알아서 옮겨버려서, "몇 번
    페이지를 몇 번 위치로 옮겼나"를 신뢰성 있게 되짚기 어렵다(`rowsMoved` 시그널의
    destinationRow가 이동 방향에 따라 다르게 해석되는 Qt의 유명한 함정). 그래서 dropEvent를
    통째로 오버라이드해 위치만 우리가 직접 계산하고, 실제 데이터 변경(undo 포함)은 신호로
    올려보내 ComposeModeWidget이 PdfDocument.move_page를 통해 하게 한다 — 위젯은 "어디에
    놨는지"만 알고 "그래서 문서를 어떻게 바꿀지"는 모른다."""

    reorder_requested = Signal(int, int)  # (from_index, to_index) — list.insert 규약(최종 위치)
    files_dropped = Signal(int, list)  # (index, [Path, ...]) — index는 list.insert 규약

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDropIndicatorShown(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.source() is self or event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        super().dragMoveEvent(event)
        if not event.isAccepted() and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        pos = event.position().toPoint()
        insertion_index = self._resolve_drop_index(pos)
        print(f"[DEBUG page_list] dropEvent 진입 pos={pos} insertion_index={insertion_index} "
              f"source_is_self={event.source() is self} currentRow={self.currentRow()}")  # TEMP

        if event.source() is self:
            from_index = self.currentRow()
            if from_index < 0:
                print("[DEBUG page_list] currentRow<0 이라 무시")  # TEMP
                event.ignore()
                return
            to_index = insertion_index - 1 if insertion_index > from_index else insertion_index
            # ⚠ acceptProposedAction()이 아니라 반드시 IgnoreAction으로 accept한다 — 실마우스
            # 드래그에서만 재현되던 버그의 원인(2026-09-09 진단, 정황증거: 코드 추적으로 확인,
            # 실제 드래그로 재현은 못 함 — 다음 실제 드래그 결과로 반증할 것).
            #
            # 이 dropEvent는 super().dropEvent()를 호출하지 않고 통째로 오버라이드한다(클래스
            # docstring 참조). 그런데 Qt의 QAbstractItemView.startDrag()는 drag->exec()가
            # Qt.MoveAction으로 끝나면 "내부 이동 모드인데 기본 dropEvent가 모델을 못 옮겼다"고
            # 판단해 스스로 원본 행을 지우는 정리 루틴(clearOrRemove, 현재 셀렉션 기준
            # removeRows)을 추가로 돌린다 — 그 "현재 셀렉션"은 우리가 acceptProposedAction()
            # 이후 emit한 reorder_requested가 동기 호출 체인(→ MovePageCommand.redo() →
            # reload_after_mutation() → ComposeModeWidget._rebuild_page_list())을 타고
            # setCurrentRow()로 이미 새로 갱신해 둔, 방금 옮긴 페이지의 새 위치다. 즉 우리가
            # 이미 올바르게 다시 그려놓은 리스트에서 Qt가 그 행을 한 번 더 지워버려, 화면에서
            # 페이지 하나가 사라지거나 순서가 어긋나 보인다(문서 자체는 이미 올바름 — 사라지는
            # 건 이 위젯의 표시 행뿐). acceptProposedAction() 대신 dropAction을 명시적으로
            # IgnoreAction으로 두면 drag->exec()가 MoveAction을 반환하지 않아 이 정리 루틴 자체가
            # 안 돈다 — 우리가 이미 신호로 문서·리스트를 전부 갱신했으므로 Qt의 추가 개입이
            # 애초에 필요 없다.
            event.setDropAction(Qt.DropAction.IgnoreAction)
            event.accept()
            print(f"[DEBUG page_list] from_index={from_index} to_index={to_index} "
                  f"(같으면 신호 안 보냄)")  # TEMP
            if to_index != from_index:
                self.reorder_requested.emit(from_index, to_index)
            return

        if event.mimeData().hasUrls():
            paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
            if paths:
                event.acceptProposedAction()
                self.files_dropped.emit(insertion_index, paths)
                return

        event.ignore()

    def mousePressEvent(self, event) -> None:  # noqa: N802 — TEMP 진단용
        print(f"[DEBUG page_list] mousePressEvent row={self.indexAt(event.position().toPoint()).row()}")
        super().mousePressEvent(event)

    def startDrag(self, supportedActions) -> None:  # noqa: N802 — TEMP 진단용
        # count_before/after 비교가 위 dropEvent 수정의 직접 반증 수단이다 — 같으면 수정이
        # 실제로 clearOrRemove 정리 루틴을 막은 것, 다르면(after가 더 작으면) 가설이 틀렸거나
        # 다른 경로로 여전히 행이 사라지는 것.
        count_before = self.count()
        print(f"[DEBUG page_list] startDrag 호출됨 (currentRow={self.currentRow()} count_before={count_before})")
        super().startDrag(supportedActions)
        count_after = self.count()
        print(f"[DEBUG page_list] startDrag 종료 (count_after={count_after}, "
              f"{'정상' if count_after == count_before else '⚠ 행 개수 변화 — clearOrRemove 의심'})")

    def _resolve_drop_index(self, pos) -> int:
        """드롭 지점을 list.insert 규약의 위치로. 빈 영역·마지막 줄 아래는 끝에 삽입.

        Qt의 `dropIndicatorPosition()`은 살아있는 QDrag 세션 중 반복되는 dragMoveEvent가
        갱신하는 내부 상태라 실제 사용자 드래그에서는 문제없이 동작하지만, 이 값에 기대면
        "행 위쪽 절반/아래쪽 절반"이라는 원하는 동작을 자체 검증할 방법이 없다(실측 확인 —
        QDrag 없이 합성 이벤트로는 그 상태가 갱신 안 됨). 그래서 그 값을 아예 안 쓰고
        indexAt()이 찾아준 행의 실제 화면 사각형(visualRect)과 y좌표를 직접 비교한다 —
        결과가 같은 의미(절반 위=그 행 앞, 절반 아래=다음 행 앞)이면서 오프스크린에서도
        검증 가능하다."""
        index_at = self.indexAt(pos)
        row = index_at.row()
        if row == -1:
            return self.count()
        rect = self.visualRect(index_at)
        if pos.y() >= rect.center().y():
            return row + 1
        return row
