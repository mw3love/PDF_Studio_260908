from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QMainWindow,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..commands import Command, CommandRegistry
from .command_palette import CommandPalette
from .mode_widgets import CORAL, AnnotateModeWidget, ComposeModeWidget, ReadModeWidget

AUTOSAVE_INTERVAL_MS = 5 * 60 * 1000  # PRD §5 N3 — 기본 5분 간격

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
        self._active_mode = 0  # 0=읽기(패널 없음) 1=주석 2=구성 — 라운드4 레일 토글 상태
        self.undo_stack = QUndoStack(self)
        self.registry = CommandRegistry(self.undo_stack)

        self._register_core_commands()
        self._load_keybindings()

        self._build_ui()
        self.registry.bind_shortcuts(self)
        self._refresh_status()

        # N3(PRD §5) — 5분마다 조용히 저장. is_dirty가 False면 아무 것도 안 하므로
        # 문서를 안 연 상태·이미 저장된 상태에서는 부작용이 없다.
        self._autosave_timer = QTimer(self)
        self._autosave_timer.timeout.connect(self._autosave_tick)
        self._autosave_timer.start(AUTOSAVE_INTERVAL_MS)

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
                id="file.save",
                title="저장",
                callback=self._save_file,
                category="file",
                is_enabled=self._has_document,
            )
        )
        self.registry.register(
            Command(
                id="file.save_as",
                title="다른 이름으로 저장",
                callback=self._save_file_as,
                category="file",
                is_enabled=self._has_document,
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
        # 주석 모드(M4) — 도구 선택도 실행형이 아니라(취소·QUndoCommand 불필요) 콜백이
        # 항상 None을 돌려주는 undoable=False 커맨드다. page.insert.*와 같은 이유.
        for tool_id, title, command_id in [
            (None, "선택 도구", "annotate.tool.select"),
            ("highlight", "하이라이트 도구", "annotate.tool.highlight"),
            ("underline", "밑줄 도구", "annotate.tool.underline"),
            ("strikeout", "취소선 도구", "annotate.tool.strikeout"),
            ("ink", "잉크 도구", "annotate.tool.ink"),
            ("shape", "도형 도구", "annotate.tool.shape"),
            ("freetext", "텍스트 상자 도구", "annotate.tool.freetext"),
            ("note", "메모 도구", "annotate.tool.note"),
            ("stamp", "스탬프 도구", "annotate.tool.stamp"),
        ]:
            self.registry.register(
                Command(
                    id=command_id,
                    title=title,
                    callback=lambda tid=tool_id: self.annotate_view.set_tool(tid),
                    category="annotate",
                    is_enabled=self._has_document,
                )
            )
        self.registry.register(
            Command(
                id="annotate.delete",
                title="선택한 주석 삭제",
                callback=lambda: self.annotate_view.delete_selected(),
                category="annotate",
                is_enabled=lambda: self.annotate_view.has_selected_annotation(),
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
        self._build_menubar()
        self._build_toolbar()

        central = QWidget(self)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_mode_rail())

        # 뼈대 재검토 라운드4(PRD §3-1·§3-3, 2026-09-09, 사용자 확인 후 §3-3의 "확대
        # 미리보기" 캔버스를 폐기하고 서랍 방식으로 통일) — 레일 클릭은 캔버스를 안
        # 바꾸고 사이드 패널만 연다. 세 모드 전부 캔버스는 read_view(뷰어) 하나로
        # 고정 — 주석·구성은 side_panel_stack의 내용만 바뀐다. 리스트 폭은 §3-3이
        # 명시한 대로 QSplitter로 가변.
        self._splitter = QSplitter(Qt.Orientation.Horizontal, central)

        self.side_panel_stack = QStackedWidget(self._splitter)
        self._splitter.addWidget(self.side_panel_stack)

        self.read_view = ReadModeWidget()
        self.read_view.viewer.zoom_changed.connect(lambda _z: self._refresh_status())
        self.read_view.viewer.page_changed.connect(lambda _p: self._refresh_status())
        self.read_view.viewer.document_opened.connect(lambda _c: self._refresh_status())
        self.read_view.viewer.save_failed.connect(lambda msg: self.statusBar().showMessage(msg, 5000))
        self._splitter.addWidget(self.read_view)

        self.annotate_view = AnnotateModeWidget(self.registry, self.undo_stack, self.read_view.viewer)
        self.annotate_view.action_failed.connect(lambda msg: self.statusBar().showMessage(msg, 4000))
        self.side_panel_stack.addWidget(self.annotate_view)  # index 0
        self.compose_view = ComposeModeWidget(self.registry, self.undo_stack, self.read_view.viewer)
        self.compose_view.action_failed.connect(lambda msg: self.statusBar().showMessage(msg, 4000))
        self.side_panel_stack.addWidget(self.compose_view)  # index 1
        self.side_panel_stack.hide()

        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([260, 840])
        root.addWidget(self._splitter, 1)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar(self))

    def _make_action(self, command_id: str, *, icon_text: str | None = None) -> QAction:
        """메뉴·툴바가 공유하는 QAction 생성 헬퍼 — 반드시 레지스트리를 거친다
        (위젯에 동작을 직접 박지 않는다는 아키텍처 원칙, CLAUDE.md)."""
        command = self.registry.get(command_id)
        action = QAction(icon_text or command.title, self)
        if icon_text:
            action.setToolTip(command.title)
        action.triggered.connect(lambda _checked=False, cid=command_id: self.registry.execute(cid))
        return action

    def _build_menubar(self) -> None:
        """S1(뼈대 재검토 라운드4) 채택 — 메뉴바를 되살린다. 커맨드 레지스트리에 없는
        항목(편집 메뉴 일부·도구·도움말)은 아직 자리만 잡아둔 자리표시자(disabled)다."""
        menubar = self.menuBar()

        file_menu = menubar.addMenu("파일(&F)")
        file_menu.addAction(self._make_action("file.open"))
        file_menu.addAction(self._make_action("file.save"))
        file_menu.addAction(self._make_action("file.save_as"))

        edit_menu = menubar.addMenu("편집(&E)")
        edit_menu.addAction(self._make_action("edit.undo"))
        edit_menu.addAction(self._make_action("edit.redo"))

        view_menu = menubar.addMenu("보기(&V)")
        view_menu.addAction(self._make_action("view.zoom.in"))
        view_menu.addAction(self._make_action("view.zoom.out"))
        view_menu.addAction(self._make_action("view.zoom.reset"))
        view_menu.addAction(self._make_action("view.zoom.fit_width"))
        view_menu.addSeparator()
        view_menu.addAction(self._make_action("search.open"))

        annotate_menu = menubar.addMenu("주석(&A)")
        annotate_menu.addAction(self._make_action("app.mode.annotate"))

        page_menu = menubar.addMenu("페이지(&P)")
        page_menu.addAction(self._make_action("app.mode.compose"))

        tools_menu = menubar.addMenu("도구(&T)")
        tools_menu.setEnabled(False)  # 자리표시자 — 변환·병합은 아직 우클릭 진입만 있음(M7)

        help_menu = menubar.addMenu("도움말(&H)")
        help_menu.setEnabled(False)  # 자리표시자

        # 우상단 명령 검색(S3 아이디어, "우상단에 작게"로 위치 조정 — 라운드4)
        search_button = QToolButton(menubar)
        search_button.setText("🔎 명령·파일 검색  Ctrl+K")
        search_button.setAutoRaise(True)
        search_button.clicked.connect(self._open_palette)
        menubar.setCornerWidget(search_button, Qt.Corner.TopRightCorner)

    def _build_toolbar(self) -> None:
        toolbar = self.addToolBar("메인 툴바")
        toolbar.setMovable(False)
        toolbar.addAction(self._make_action("file.open", icon_text="📂 열기"))
        toolbar.addAction(self._make_action("file.save", icon_text="💾 저장"))
        toolbar.addSeparator()
        toolbar.addAction(self._make_action("view.zoom.in", icon_text="🔍 확대"))
        toolbar.addAction(self._make_action("view.zoom.reset", icon_text="100% 줌"))

    def _build_mode_rail(self) -> QWidget:
        rail = QWidget(self)
        rail.setFixedWidth(62)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        for index, label in enumerate(["읽기", "주석", "구성"]):
            button = QToolButton(rail)
            button.setText(label)
            button.setCheckable(True)
            button.setStyleSheet(RAIL_BUTTON_STYLE)
            # 마우스 클릭만 "이미 열린 패널을 다시 누르면 닫는다"는 토글 제스처를 갖는다
            # (라운드4 확정) — 팔레트·단축키(app.mode.*)는 항상 그 모드로 그냥 전환한다.
            button.clicked.connect(lambda _checked, i=index: self._on_rail_button_clicked(i))
            self._mode_group.addButton(button, index)
            layout.addWidget(button)
        self._mode_group.button(0).setChecked(True)
        return rail

    # ---- 동작 ----

    def _open_palette(self) -> None:
        CommandPalette(self.registry, self).exec()

    def _on_rail_button_clicked(self, index: int) -> None:
        if index != 0 and self._active_mode == index:
            # 이미 열려 있는 패널 버튼을 다시 누르면 패널을 닫고 읽기로 복귀(라운드4 확정).
            self._switch_mode(0)
            return
        self._switch_mode(index)

    def _switch_mode(self, index: int) -> None:
        # 캔버스(read_view)는 세 모드 어디서든 안 바뀐다(라운드4) — 여기서 하는 일은
        # 사이드 패널(side_panel_stack)의 내용을 고르고 여닫는 것뿐이다.
        self._active_mode = index
        if index == 1:  # 주석
            self.side_panel_stack.setCurrentWidget(self.annotate_view)
            self.side_panel_stack.show()
            self.annotate_view.set_active(True)
        elif index == 2:  # 구성
            self.side_panel_stack.setCurrentWidget(self.compose_view)
            self.side_panel_stack.show()
            self.annotate_view.set_active(False)
        else:  # 읽기
            self.side_panel_stack.hide()
            self.annotate_view.set_active(False)
        button = self._mode_group.button(index)
        if button is not None:
            button.setChecked(True)

    def _open_file(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "PDF 열기", "", "PDF (*.pdf)")
        if not path:
            return
        self.open_file_at_path(Path(path))

    def open_file_at_path(self, path: Path) -> None:
        """경로를 알고 있는 PDF를 직접 연다(파일 대화상자 없이) — M7: 우클릭 변환·병합
        결과를 실행 시점에 바로 여는 데 쓰인다(`main.py`)."""
        self._switch_mode(0)
        self.read_view.open_document(path)

    def _save_file(self) -> None:
        if self.read_view.viewer.save_document():
            self.statusBar().showMessage("저장됨", 3000)

    def _save_file_as(self) -> None:
        path, _filter = QFileDialog.getSaveFileName(self, "다른 이름으로 저장", "", "PDF (*.pdf)")
        if not path:
            return
        if self.read_view.viewer.save_document_as(Path(path)):
            self.statusBar().showMessage(f"{Path(path).name}(으)로 저장됨", 3000)

    def _autosave_tick(self) -> None:
        document = self.read_view.viewer.document
        if document is None or not document.is_dirty:
            return
        if self.read_view.viewer.save_document():
            self.statusBar().showMessage(f"자동 저장됨 {datetime.now():%H:%M}", 3000)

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
