from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap, QUndoStack
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..commands import CommandRegistry
from ..commands.annotation_commands import AddAnnotationCommand, DeleteAnnotationCommand
from ..commands.page_commands import DeletePageCommand, InsertPagesCommand, MovePageCommand, RotatePageCommand
from ..pdf import PdfOpenError, classify_insertable
from ..pdf.document import ANNOTATION_KIND_LABELS, AnnotationEntry
from .page_list_widget import PageListWidget
from .search_bar import SearchBar
from .viewer_widget import PdfViewerWidget

CORAL = "#da7756"  # 1차 추정치 — 실제 화면 확인 후 최종 확정 (PRD §3-1, design-system 로그 참조)


class ReadModeWidget(QWidget):
    """읽기 모드 — 크롬 최소, 페이지가 화면 대부분(PRD §3-1). 실제 렌더 뷰(M1)를 그대로 채운다."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.viewer = PdfViewerWidget(self)

        self._empty_label = QLabel("Ctrl+O로 PDF 열기", self)
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.search_bar = SearchBar(self)
        self.search_bar.hide()
        self.search_bar.search_requested.connect(self._on_search_requested)
        self.search_bar.next_requested.connect(self.viewer.next_match)
        self.search_bar.previous_requested.connect(self.viewer.previous_match)
        self.search_bar.closed.connect(self.close_search)
        self.viewer.search_changed.connect(self.search_bar.set_match_status)

        layout.addWidget(self.search_bar)
        layout.addWidget(self._empty_label)
        layout.addWidget(self.viewer)
        self.viewer.hide()
        self.viewer.document_opened.connect(self._on_document_opened)
        self.viewer.document_changed.connect(self._on_document_opened)
        self.viewer.open_failed.connect(self._on_open_failed)

    def _on_document_opened(self, _page_count: int) -> None:
        self._empty_label.setText("Ctrl+O로 PDF 열기")
        self._empty_label.hide()
        self.viewer.show()
        self.close_search()

    def _on_open_failed(self, message: str) -> None:
        self._empty_label.setText(f"{message}\n\nCtrl+O로 다시 열기")
        self._empty_label.show()
        self.viewer.hide()
        self.close_search()

    def open_document(self, path: Path) -> None:
        self.viewer.open_document(path)

    def reclaim_viewer(self) -> None:
        """주석 모드(M4)가 캔버스로 빌려 갔던 뷰어를 되찾는다 — addWidget은 이미 다른
        레이아웃에 속한 위젯도 재부모지정해 옮겨 준다(Qt 표준 동작), 순서는 원래대로
        맨 뒤(검색바·빈 상태 라벨 다음)."""
        self.layout().addWidget(self.viewer)

    def open_search(self) -> None:
        self.search_bar.show()
        self.search_bar.focus_input()

    def close_search(self) -> None:
        self.viewer.clear_search()
        self.search_bar.clear_input()
        self.search_bar.hide()

    def _on_search_requested(self, query: str) -> None:
        self.viewer.search(query)


ANNOTATE_TOOLS: list[tuple[str | None, str, str]] = [
    # (draw_tool_id|None(팬/선택), 버튼 라벨, command_id)
    (None, "선택", "annotate.tool.select"),
    ("highlight", "하이라이트", "annotate.tool.highlight"),
    ("underline", "밑줄", "annotate.tool.underline"),
    ("strikeout", "취소선", "annotate.tool.strikeout"),
    ("ink", "잉크", "annotate.tool.ink"),
    ("shape", "도형", "annotate.tool.shape"),
    ("freetext", "텍스트 상자", "annotate.tool.freetext"),
    ("note", "메모", "annotate.tool.note"),
]


class AnnotateModeWidget(QWidget):
    """주석 모드 — 좌측 주석 목록 패널 + 캔버스(PRD §3-1, §4-7 F6, M4).

    캔버스는 별도 뷰어를 새로 만들지 않고 읽기 모드가 쓰는 PdfViewerWidget 인스턴스를
    그대로 빌려 쓴다(MainWindow._switch_mode가 모드 전환 시 이 위젯의 canvas_host로
    reparent) — 문서 인스턴스뿐 아니라 스크롤·줌 상태까지 읽기 모드와 완전히 같아야
    "읽으면서 마크업"이 자연스럽기 때문(M1의 팬·줌·가상화 코드를 그대로 재사용하는
    이유이기도 하다). PdfDocument 인스턴스 공유는 M3(ComposeModeWidget)와 같은 원칙."""

    def __init__(
        self,
        registry: CommandRegistry,
        undo_stack: QUndoStack,
        viewer: PdfViewerWidget,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._registry = registry
        self._undo_stack = undo_stack
        self._viewer = viewer

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)

        self.panel = QListWidget(splitter)
        self.panel.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.panel.customContextMenuRequested.connect(self._on_panel_context_menu)
        self.panel.itemClicked.connect(self._on_item_clicked)
        splitter.addWidget(self.panel)

        self.canvas_host = QWidget(splitter)
        self._canvas_layout = QVBoxLayout(self.canvas_host)
        self._canvas_layout.setContentsMargins(0, 0, 0, 0)
        self._canvas_layout.setSpacing(0)
        self._canvas_layout.addWidget(self._build_toolbar())
        splitter.addWidget(self.canvas_host)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([260, 700])
        layout.addWidget(splitter)

        viewer.document_opened.connect(lambda _c: self._refresh_list())
        viewer.document_changed.connect(lambda _c: self._refresh_list())
        viewer.annotation_gesture_completed.connect(self._on_gesture_completed)

    def _build_toolbar(self) -> QWidget:
        bar = QWidget(self)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(6, 6, 6, 6)
        bar_layout.setSpacing(4)

        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        self._tool_buttons: dict[str | None, QToolButton] = {}
        for tool_id, label, command_id in ANNOTATE_TOOLS:
            button = QToolButton(bar)
            button.setText(label)
            button.setCheckable(True)
            # 위젯이 동작을 직접 박지 않고 레지스트리만 거친다 — mode rail과 같은 원칙.
            button.clicked.connect(lambda _checked, cid=command_id: self._registry.execute(cid))
            self._tool_group.addButton(button)
            self._tool_buttons[tool_id] = button
            bar_layout.addWidget(button)
        bar_layout.addStretch(1)
        self._tool_buttons[None].setChecked(True)
        return bar

    # ---- 모드 전환(MainWindow가 호출) ----

    def attach_viewer(self) -> None:
        """뷰어를 이 모드의 캔버스로 끌어온다(재부모지정, PdfViewerWidget은 하나뿐)."""
        self._canvas_layout.addWidget(self._viewer)
        self._refresh_list()

    # ---- 도구 선택 ----

    def set_tool(self, tool: str | None) -> None:
        self._viewer.set_draw_tool(tool)
        button = self._tool_buttons.get(tool)
        if button is not None:
            button.setChecked(True)

    # ---- 목록 패널 ----

    def _refresh_list(self) -> None:
        self.panel.clear()
        document = self._viewer.document
        if document is None:
            return
        for entry in document.list_annotations():
            label = f"{entry.page_index + 1}쪽 · {ANNOTATION_KIND_LABELS.get(entry.kind, entry.kind)}"
            if entry.content:
                first_line = entry.content.splitlines()[0][:24]
                label += f" · {first_line}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self.panel.addItem(item)

    def _select_in_list(self, page_index: int, annotation_id: str | None) -> None:
        if annotation_id is None:
            return
        for row in range(self.panel.count()):
            item = self.panel.item(row)
            entry: AnnotationEntry = item.data(Qt.ItemDataRole.UserRole)
            if entry.page_index == page_index and entry.annotation_id == annotation_id:
                self.panel.setCurrentItem(item)
                return

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        entry: AnnotationEntry = item.data(Qt.ItemDataRole.UserRole)
        self._viewer.reveal_rect(entry.page_index, entry.rect)

    def _on_panel_context_menu(self, pos) -> None:
        item = self.panel.itemAt(pos)
        if item is None:
            return
        self.panel.setCurrentItem(item)
        menu = QMenu(self)
        command = self._registry.get("annotate.delete")
        action = menu.addAction(command.title)
        action.triggered.connect(lambda _checked=False: self._registry.execute("annotate.delete"))
        menu.exec(self.panel.viewport().mapToGlobal(pos))

    # ---- 커맨드 콜백이 호출하는 실제 동작 ----

    def has_selected_annotation(self) -> bool:
        return self.panel.currentItem() is not None

    def delete_selected(self) -> None:
        item = self.panel.currentItem()
        document = self._viewer.document
        if item is None or document is None:
            return
        entry: AnnotationEntry = item.data(Qt.ItemDataRole.UserRole)
        command = DeleteAnnotationCommand(
            document,
            entry.page_index,
            entry.annotation_id,
            entry.kind,
            entry.geometry,
            entry.content,
            self._on_mutation,
        )
        self._undo_stack.push(command)

    def _on_gesture_completed(self, kind: str, page_index: int, geometry: object) -> None:
        """캔버스 드래그/클릭 제스처가 끝났을 때(PdfViewerWidget.annotation_gesture_completed).
        freetext·메모는 내용을 먼저 물어본다 — 취소하면 아무것도 만들지 않는다."""
        document = self._viewer.document
        if document is None:
            return
        content = ""
        if kind == "freetext":
            text, ok = QInputDialog.getMultiLineText(self, "텍스트 상자", "내용:")
            if not ok:
                return
            content = text
        elif kind == "note":
            text, ok = QInputDialog.getMultiLineText(self, "메모", "내용:")
            if not ok:
                return
            content = text
        command = AddAnnotationCommand(document, page_index, kind, geometry, content, self._on_mutation)
        self._undo_stack.push(command)
        # PRD §4-7 미세규칙 — 새로 만든 주석 자동 선택.
        self._select_in_list(page_index, command.annotation_id)

    def _on_mutation(self) -> None:
        self._viewer.render_annotations()
        self._refresh_list()


class ComposeModeWidget(QWidget):
    """페이지 구성 모드 — 좌측 세로 리스트(폭 가변) + 메인 캔버스 확대 미리보기.

    PRD §3-3 확정 골격(2026-09-08 베이크오프). ReadModeWidget이 연 문서와 같은
    PdfDocument 인스턴스를 공유한다(viewer 참조로 접근) — 페이지 삽입/삭제/회전/순서변경은
    그 인스턴스를 그 자리에서 바꾸는 편집이라(디스크 저장은 M3 범위 밖, PRD §9), 두 모드가
    같은 문서를 보려면 새로 열지 않고 이 인스턴스를 그대로 공유해야 한다.

    썸네일은 뷰어(M1)와 같은 PdfDocument.render() 캐시를 그대로 쓴다 — PRD §9 M1 설계
    결정에 "M3 썸네일 캐시가 같은 LRUCache를 공유할 수 있다(강제 아님)"고 이미 적어뒀고,
    ensure_cache_capacity()가 "한 배치에 필요한 만큼 캐시를 키운다"는 걸 M1에서 이미
    검증해뒀으므로(같은-배치 자기축출 버그 수정) 여기서 새 캐시를 또 만들 이유가 없다.
    """

    THUMBNAIL_MAX_HEIGHT = 1200  # 아이콘 박스 높이 상한 — 가로만 폭에 맞춰 줄고 세로는 비율대로

    action_failed = Signal(str)  # 삽입 실패(암호/손상 PDF 등)·삭제 가드 등 — MainWindow가 상태바로 보여줌

    def __init__(
        self,
        registry: CommandRegistry,
        undo_stack: QUndoStack,
        viewer: PdfViewerWidget,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._registry = registry
        self._undo_stack = undo_stack
        self._viewer = viewer
        self._context_index: int | None = None
        self._focused_index = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)

        self.page_list = PageListWidget(self._splitter)
        self.page_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.page_list.setFlow(QListWidget.Flow.TopToBottom)
        self.page_list.setWrapping(False)
        self.page_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.page_list.setMovement(QListWidget.Movement.Static)
        self.page_list.setSpacing(6)
        self.page_list.setIconSize(QSize(190, self.THUMBNAIL_MAX_HEIGHT))
        self.page_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.page_list.customContextMenuRequested.connect(self._on_context_menu_requested)
        self.page_list.currentRowChanged.connect(self._on_current_row_changed)
        self.page_list.reorder_requested.connect(self._on_reorder_requested)
        self.page_list.files_dropped.connect(self._on_files_dropped)
        self._splitter.addWidget(self.page_list)

        self.preview = QLabel("페이지가 없음 — Ctrl+O로 PDF 열기", self._splitter)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._splitter.addWidget(self.preview)

        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([220, 600])
        self._splitter.splitterMoved.connect(self._on_splitter_moved)
        layout.addWidget(self._splitter)

        viewer.document_opened.connect(self._on_document_changed)
        viewer.document_changed.connect(self._on_document_changed)

    # ---- 목록/미리보기 갱신 ----

    def _on_document_changed(self, _page_count: int) -> None:
        self._rebuild_page_list()

    def _rebuild_page_list(self) -> None:
        document = self._viewer.document
        self.page_list.blockSignals(True)
        self.page_list.clear()
        self.page_list.blockSignals(False)

        if document is None or document.page_count == 0:
            self._refresh_preview()
            return

        # M1에서 검증된 "배치 크기만큼 캐시를 키운다" 메커니즘을 그대로 재사용 —
        # 상한(기본 24)보다 페이지 수가 많아도 이 루프 안에서 방금 렌더한 페이지가
        # 자기 자신에게 밀려 빈 아이콘이 되는 걸 막는다.
        document.ensure_cache_capacity(document.page_count)
        for index in range(document.page_count):
            pixmap = document.render(index)
            item = QListWidgetItem(f"페이지 {index + 1}")
            item.setIcon(QIcon(pixmap))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.page_list.addItem(item)

        target_row = min(self._focused_index, document.page_count - 1)
        self.page_list.setCurrentRow(target_row)
        self._refresh_preview()

    def _on_current_row_changed(self, row: int) -> None:
        self._focused_index = max(row, 0)
        self._refresh_preview()

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        list_width = self.page_list.viewport().width()
        self.page_list.setIconSize(QSize(max(40, list_width - 16), self.THUMBNAIL_MAX_HEIGHT))
        self._refresh_preview()

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        super().resizeEvent(event)
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        document = self._viewer.document
        row = self.page_list.currentRow()
        if document is None or not (0 <= row < document.page_count):
            self.preview.setText("페이지가 없음 — Ctrl+O로 PDF 열기")
            self.preview.setPixmap(QPixmap())
            return
        pixmap = document.render(row)
        self.preview.setText("")
        self.preview.setPixmap(
            pixmap.scaled(
                self.preview.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    # ---- 우클릭 메뉴 (PRD §3-3 — 행 전체가 타겟) ----

    def _on_context_menu_requested(self, pos) -> None:
        item = self.page_list.itemAt(pos)
        if item is None:
            return
        self._context_index = self.page_list.row(item)

        menu = QMenu(self)
        self._add_menu_action(menu, "page.insert.above")
        self._add_menu_action(menu, "page.insert.below")
        menu.addSeparator()
        self._add_menu_action(menu, "page.rotate.cw")
        self._add_menu_action(menu, "page.rotate.ccw")
        self._add_menu_action(menu, "page.rotate.180")
        menu.addSeparator()
        self._add_menu_action(menu, "page.delete")
        menu.exec(self.page_list.viewport().mapToGlobal(pos))

        self._context_index = None  # exec()가 막혀 있는 동안 트리거된 액션은 이미 실행됨

    def _add_menu_action(self, menu: QMenu, command_id: str) -> None:
        command = self._registry.get(command_id)
        action = menu.addAction(command.title)
        action.triggered.connect(lambda _checked=False, cid=command_id: self._registry.execute(cid))

    def has_context_target(self) -> bool:
        return self._context_index is not None

    # ---- 커맨드 콜백이 호출하는 실제 동작 ----

    def insert_above(self) -> None:
        if self._context_index is not None:
            self._insert_via_dialog(self._context_index)

    def insert_below(self) -> None:
        if self._context_index is not None:
            self._insert_via_dialog(self._context_index + 1)

    def rotate_context(self, delta: int) -> None:
        document = self._viewer.document
        if document is None or self._context_index is None:
            return
        command = RotatePageCommand(document, self._context_index, delta, self._on_mutation)
        self._undo_stack.push(command)

    def delete_context(self) -> None:
        document = self._viewer.document
        if document is None or self._context_index is None:
            return
        if document.page_count <= 1:
            self.action_failed.emit("마지막 페이지는 삭제할 수 없음")
            return
        command = DeletePageCommand(document, self._context_index, self._on_mutation)
        self._undo_stack.push(command)

    def _insert_via_dialog(self, index: int) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "삽입할 파일 선택",
            "",
            "PDF·이미지 (*.pdf *.png *.jpg *.jpeg *.bmp *.tif *.tiff)",
        )
        if not path:
            return
        self._insert_paths(index, [Path(path)])

    # ---- 드롭(내부 순서변경 / 탐색기 파일) ----

    def _on_reorder_requested(self, from_index: int, to_index: int) -> None:
        document = self._viewer.document
        if document is None:
            return
        command = MovePageCommand(document, from_index, to_index, self._on_mutation)
        self._undo_stack.push(command)

    def _on_files_dropped(self, index: int, paths: list[Path]) -> None:
        self._insert_paths(index, paths)

    def _insert_paths(self, index: int, paths: list[Path]) -> None:
        document = self._viewer.document
        if document is None:
            return
        cursor = index
        for path in paths:
            kind = classify_insertable(path)
            if kind is None:
                self.action_failed.emit(f"지원 안 하는 파일 형식: {path.name} (HWP는 M7에서 지원 예정)")
                continue
            command = InsertPagesCommand(document, cursor, path, kind, self._on_mutation, text=f"{path.name} 삽입")
            try:
                self._undo_stack.push(command)
            except PdfOpenError as exc:
                self.action_failed.emit(str(exc))
                continue
            cursor += command.inserted_count

    def _on_mutation(self) -> None:
        self._viewer.reload_after_mutation()
