from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QStatusBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..commands import Command, CommandRegistry
from .command_palette import CommandPalette
from .mode_widgets import CORAL, AnnotateModeWidget, ComposeModeWidget, ReadModeWidget

DEFAULT_KEYBINDINGS_PATH = (
    Path(__file__).resolve().parent.parent / "resources" / "default_keybindings.json"
)

RAIL_BUTTON_STYLE = f"""
QToolButton {{ border: none; padding: 12px 4px; }}
QToolButton:checked {{ border-left: 3px solid {CORAL}; background: rgba(218, 119, 86, 0.12); }}
"""


class _IncrementDemoCounter(QUndoCommand):
    """M0 완료 기준(팔레트에서 더미 명령 실행) + undo 스택 연결을 함께 보이는 최소 예."""

    def __init__(self, window: "MainWindow"):
        super().__init__("데모 카운터 증가")
        self._window = window

    def redo(self) -> None:
        self._window.demo_counter += 1
        self._window._refresh_status()

    def undo(self) -> None:
        self._window.demo_counter -= 1
        self._window._refresh_status()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PDF Studio")
        self.resize(1100, 720)

        self.demo_counter = 0
        self.undo_stack = QUndoStack(self)
        self.registry = CommandRegistry(self.undo_stack)

        self._register_core_commands()
        self._load_keybindings()

        self._build_ui()
        self.registry.bind_shortcuts(self)
        self._refresh_status()

    # ---- 커맨드 등록 ----

    def _register_core_commands(self) -> None:
        self.registry.register(
            Command(
                id="app.palette.open",
                title="명령 팔레트 열기",
                callback=self._open_palette,
                category="app",
            )
        )
        self.registry.register(
            Command(
                id="file.open",
                title="PDF 열기",
                callback=self._open_file,
                category="file",
            )
        )
        self.registry.register(
            Command(
                id="view.zoom.in",
                title="확대",
                callback=lambda: self.read_view.viewer.zoom_in(),
                category="view",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="view.zoom.out",
                title="축소",
                callback=lambda: self.read_view.viewer.zoom_out(),
                category="view",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="view.zoom.reset",
                title="줌 100%",
                callback=lambda: self.read_view.viewer.zoom_reset(),
                category="view",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="view.zoom.fit_width",
                title="너비에 맞춤",
                callback=lambda: self.read_view.viewer.fit_width(),
                category="view",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="page.next",
                title="다음 페이지",
                callback=lambda: self.read_view.viewer.next_page(),
                category="page",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="page.previous",
                title="이전 페이지",
                callback=lambda: self.read_view.viewer.previous_page(),
                category="page",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="search.open",
                title="문서 검색",
                callback=lambda: self.read_view.open_search(),
                category="search",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="search.next",
                title="다음 검색 결과",
                callback=lambda: self.read_view.viewer.next_match(),
                category="search",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="search.previous",
                title="이전 검색 결과",
                callback=lambda: self.read_view.viewer.previous_match(),
                category="search",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="search.close",
                title="검색 닫기",
                callback=lambda: self.read_view.close_search(),
                category="search",
            )
        )
        # 페이지 구성 모드(M3) — 콜백은 undoable=True로 등록하지 않는다: 삽입은 파일
        # 대화상자를 여는데 사용자가 취소할 수 있고, execute()의 undoable=True 경로는
        # "콜백이 항상 QUndoCommand를 반환한다"를 전제하기 때문이다(취소=None을 프로그래머
        # 실수와 구분할 수 없음). 그래서 compose_view가 직접 undo_stack에 push한다 —
        # registry.execute()가 대신 push해줄 필요가 없을 뿐, undo는 그대로 된다.
        self.registry.register(
            Command(
                id="page.insert.above",
                title="이 페이지 위에 삽입",
                callback=lambda: self.compose_view.insert_above(),
                category="page",
                is_enabled=lambda: self.compose_view.has_context_target(),
            )
        )
        self.registry.register(
            Command(
                id="page.insert.below",
                title="이 페이지 아래에 삽입",
                callback=lambda: self.compose_view.insert_below(),
                category="page",
                is_enabled=lambda: self.compose_view.has_context_target(),
            )
        )
        self.registry.register(
            Command(
                id="page.rotate.cw",
                title="90° 시계방향 회전",
                callback=lambda: self.compose_view.rotate_context(90),
                category="page",
                is_enabled=lambda: self.compose_view.has_context_target(),
            )
        )
        self.registry.register(
            Command(
                id="page.rotate.ccw",
                title="90° 반시계방향 회전",
                callback=lambda: self.compose_view.rotate_context(-90),
                category="page",
                is_enabled=lambda: self.compose_view.has_context_target(),
            )
        )
        self.registry.register(
            Command(
                id="page.rotate.180",
                title="180° 회전",
                callback=lambda: self.compose_view.rotate_context(180),
                category="page",
                is_enabled=lambda: self.compose_view.has_context_target(),
            )
        )
        self.registry.register(
            Command(
                id="page.delete",
                title="삭제",
                callback=lambda: self.compose_view.delete_context(),
                category="page",
                is_enabled=lambda: self.compose_view.has_context_target(),
            )
        )
        self.registry.register(
            Command(
                id="app.mode.read",
                title="읽기 모드로 전환",
                callback=lambda: self._switch_mode(0),
                category="app",
            )
        )
        self.registry.register(
            Command(
                id="app.mode.annotate",
                title="주석 모드로 전환",
                callback=lambda: self._switch_mode(1),
                category="app",
            )
        )
        self.registry.register(
            Command(
                id="app.mode.compose",
                title="페이지 구성 모드로 전환",
                callback=lambda: self._switch_mode(2),
                category="app",
            )
        )
        self.registry.register(
            Command(
                id="edit.undo",
                title="실행 취소",
                callback=self.undo_stack.undo,
                category="edit",
                is_enabled=lambda: self.undo_stack.canUndo(),
            )
        )
        self.registry.register(
            Command(
                id="edit.redo",
                title="다시 실행",
                callback=self.undo_stack.redo,
                category="edit",
                is_enabled=lambda: self.undo_stack.canRedo(),
            )
        )
        self.registry.register(
            Command(
                id="demo.counter.increment",
                title="데모 카운터 증가 (M0 확인용)",
                callback=lambda: _IncrementDemoCounter(self),
                category="demo",
                undoable=True,
            )
        )

    def _load_keybindings(self) -> None:
        if not DEFAULT_KEYBINDINGS_PATH.exists():
            return
        conflicts = self.registry.load_keybindings(DEFAULT_KEYBINDINGS_PATH)
        if conflicts:
            raise RuntimeError(f"기본 단축키 파일에 충돌이 있음: {conflicts}")

    # ---- UI 구성 ----

    def _build_ui(self) -> None:
        central = QWidget(self)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_mode_rail())

        self.stack = QStackedWidget(central)
        self.read_view = ReadModeWidget()
        self.read_view.viewer.zoom_changed.connect(lambda _z: self._refresh_status())
        self.read_view.viewer.page_changed.connect(lambda _p: self._refresh_status())
        self.read_view.viewer.document_opened.connect(lambda _c: self._refresh_status())
        self.stack.addWidget(self.read_view)
        self.stack.addWidget(AnnotateModeWidget())
        self.compose_view = ComposeModeWidget(self.registry, self.undo_stack, self.read_view.viewer)
        self.compose_view.action_failed.connect(lambda msg: self.statusBar().showMessage(msg, 4000))
        self.stack.addWidget(self.compose_view)
        root.addWidget(self.stack, 1)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar(self))

    def _build_mode_rail(self) -> QWidget:
        rail = QWidget(self)
        rail.setFixedWidth(62)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        mode_command_ids = ["app.mode.read", "app.mode.annotate", "app.mode.compose"]

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        for index, (label, command_id) in enumerate(zip(["읽기", "주석", "구성"], mode_command_ids)):
            button = QToolButton(rail)
            button.setText(label)
            button.setCheckable(True)
            button.setStyleSheet(RAIL_BUTTON_STYLE)
            # 툴바도 레지스트리만 거친다 — 위젯에 동작을 직접 박지 않는다(아키텍처 원칙, CLAUDE.md).
            button.clicked.connect(lambda _checked, cid=command_id: self.registry.execute(cid))
            self._mode_group.addButton(button, index)
            layout.addWidget(button)
        self._mode_group.button(0).setChecked(True)
        return rail

    # ---- 동작 ----

    def _open_palette(self) -> None:
        CommandPalette(self.registry, self).exec()

    def _switch_mode(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        button = self._mode_group.button(index)
        if button is not None:
            button.setChecked(True)

    def _open_file(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "PDF 열기", "", "PDF (*.pdf)")
        if not path:
            return
        self._switch_mode(0)
        self.read_view.open_document(Path(path))

    def _has_document(self) -> bool:
        return self.read_view.viewer.page_count > 0

    def _refresh_status(self) -> None:
        viewer = self.read_view.viewer
        if viewer.page_count > 0:
            doc_status = (
                f"{viewer.current_page + 1}/{viewer.page_count}쪽  "
                f"줌 {round(viewer.zoom * 100)}%  |  "
            )
        else:
            doc_status = ""
        self.statusBar().showMessage(
            f"{doc_status}데모 카운터: {self.demo_counter}  (undo 스택 크기: {self.undo_stack.count()})"
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        self.read_view.viewer.close_document()
        super().closeEvent(event)
