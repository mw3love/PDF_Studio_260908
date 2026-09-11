from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..app_settings import AppSettingsStore
from ..commands import Command, CommandRegistry
from . import icons as icon_assets
from .command_palette import CommandPalette
from .mode_widgets import AnnotateModeWidget, ComposeModeWidget, ReadModeWidget
from .theme import (
    THEME_ORDER,
    THEMES,
    build_stylesheet,
    get_active_theme,
    rail_button_style,
    set_active_theme,
)

AUTOSAVE_INTERVAL_MS = 5 * 60 * 1000  # PRD §5 N3 — 기본 5분 간격

DEFAULT_KEYBINDINGS_PATH = (
    Path(__file__).resolve().parent.parent / "resources" / "default_keybindings.json"
)


class _GlobalSearchEntry(QLineEdit):
    """우상단 "상시 입력창"(2026-09-10 요청) — 예전엔 클릭하면 팔레트가 뜨는 버튼이었는데,
    메뉴바 코너 위젯이라 theme.py의 QToolBar 대상 QSS를 안 타 다크 테마에서 대비가
    떨어졌다(버튼 글자색이 기본 팔레트 색 그대로 남는 문제). QLineEdit으로 바꾸고
    `#globalSearchInput`으로 직접 스타일을 입혀 세 테마 모두에서 대비를 보장한다.

    실측 버그(2026-09-10) — 처음엔 focusInEvent에서 모달을 열게 했더니 `MainWindow()`
    생성만으로(자동 초기 포커스가 이 위젯에 떨어지며) 팔레트가 즉시 열려 앱이 그 자리에서
    멈췄다(자동화 스모크 테스트가 멎어서 발견 — 실사용에서도 창 활성화 등으로 같은 일이
    벌어질 위험이 있었다). **진짜 마우스 클릭에만 반응**하도록 `mousePressEvent`로 바꿔
    포커스 자동 이동으로는 절대 안 열리게 했다."""

    def __init__(self, on_activate, parent: QWidget | None = None):
        super().__init__(parent)
        self._on_activate = on_activate
        self.setObjectName("globalSearchInput")  # 색은 theme.build_stylesheet가 입힌다
        self.setPlaceholderText("명령·파일 검색 (Ctrl+K)")

    def mousePressEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        self._on_activate()
        self.clear()
        self.clearFocus()


class _PanelSplitter(QSplitter):
    """패널·캔버스 경계에 항상 있는 접기 손잡이(§3-1 라운드11, 베이크오프 B1 — 사용자가
    B2(패널 헤더 안 아이콘)에 더해 "B1처럼 경계에도 버튼을" 요청해 둘 다 구현하게 됨).

    QSplitter의 핸들을 `.hide()`로 지우면(패널 위젯을 hide()했을 때의 기본 동작) 이
    손잡이 버튼도 같이 사라져 "닫힌 상태에서 다시 여는" 용도를 못 한다 — 그래서 패널을
    닫을 때도 위젯 자체는 계속 보이는 상태로 두고 `setSizes([0, ...])`로 폭만 0으로
    줄인다(MainWindow._set_panel_collapsed 참조). 이 방식이라야 핸들이 항상 남는다."""

    toggle_requested = Signal()

    def createHandle(self):  # noqa: N802 — Qt 오버라이드 이름 규약
        handle = super().createHandle()
        button = QToolButton(handle)
        button.setObjectName("panelCollapseHandle")  # 색은 theme.build_stylesheet가 입힌다(라운드11)
        # 실측 피드백 1차(2026-09-11) — 처음엔 14×26px에 유니코드 글자("❮")만 놓아
        # "중간 버튼은 크기도 작고 잘 안 보임"이라는 지적을 받아 20×48px + icons.py
        # 듀오톤(chevron_left/right)로 키웠다. 2차 피드백 — 이번엔 "너무 두껍다,
        # 절반너비 정도가 적당" — 너비만 절반(20→10px)으로 줄이고 높이는 유지.
        button.setFixedSize(10, 48)
        button.setIconSize(QSize(8, 8))
        button.setIcon(self._collapse_handle_icon(False))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolTip("패널 접기/펼치기")
        button.clicked.connect(self.toggle_requested.emit)
        layout = QVBoxLayout(handle)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch()
        layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()
        self._handle_button = button
        return handle

    @staticmethod
    def _collapse_handle_icon(collapsed: bool):
        theme = get_active_theme()
        return icon_assets.get_icon(
            "chevron_right" if collapsed else "chevron_left",
            ink_off=theme.accent_ink,
            ink_on=theme.accent_ink,
            accent=theme.accent,
            panel=theme.panel,
        )

    def set_collapsed_arrow(self, collapsed: bool) -> None:
        button = getattr(self, "_handle_button", None)
        if button is not None:
            button.setProperty("_collapsed", collapsed)
            button.setIcon(self._collapse_handle_icon(collapsed))

    def refresh_theme(self) -> None:
        """테마가 바뀔 때(MainWindow._apply_theme) 핸들 아이콘 색도 다시 그린다."""
        button = getattr(self, "_handle_button", None)
        if button is not None:
            collapsed = bool(button.property("_collapsed"))
            button.setIcon(self._collapse_handle_icon(collapsed))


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
        self._last_panel_mode = 1  # 스플리터 손잡이(B1)로 다시 열 때 되돌아갈 모드(라운드11)
        self._last_panel_width = 260  # 패널을 접었다 펼 때 되돌릴 폭(라운드11)
        self.undo_stack = QUndoStack(self)
        self.registry = CommandRegistry(self.undo_stack)

        # 테마(라운드6, design-system/projects/pdf-studio.md) — 저장된 선택을 UI를 짓기
        # "전"에 활성화해야 한다. 레일 버튼(_build_mode_rail)과 뷰어(PdfViewerWidget.__init__)
        # 둘 다 생성 시점에 get_active_theme()을 읽어 자기 색을 정하기 때문.
        self._settings_store = AppSettingsStore()
        set_active_theme(self._settings_store.load_theme())
        self._rail_buttons: list[tuple[QToolButton, str]] = []  # (버튼, 아이콘 키) — 테마 전환용
        self._toolbar_icon_actions: list[tuple[QAction, str]] = []  # 메인 툴바 4버튼 — 테마 전환용

        self._register_core_commands()
        self._load_keybindings()

        self._build_ui()
        self.registry.bind_shortcuts(self)
        self._refresh_status()
        # QApplication 전역 스타일시트·상태바 버튼 라벨은 위젯이 다 지어진 뒤에 맞춘다
        # (persist=False — 방금 로드한 값을 그대로 다시 쓰는 것뿐이라 디스크 쓰기는 불필요).
        self._apply_theme(get_active_theme().id, persist=False)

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
                id="view.compact_toolbar",
                title="도구 아이콘 촘촘하게",
                callback=lambda: self.annotate_view.toggle_compact_icons(),
                category="view",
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
            ("freeform_highlight", "자유영역 하이라이트 도구", "annotate.tool.freeform_highlight"),
            ("underline", "밑줄 도구", "annotate.tool.underline"),
            ("strikeout", "취소선 도구", "annotate.tool.strikeout"),
            ("ink", "잉크 도구", "annotate.tool.ink"),
            ("shape", "도형 도구", "annotate.tool.shape"),
            ("arrow", "화살표 도구", "annotate.tool.arrow"),
            ("freetext", "텍스트 상자 도구", "annotate.tool.freetext"),
            # "메모 도구" 커맨드는 §4-7 상호작용 재검토로 삭제(사용자 확정 — 새로 만드는
            # 경로 자체를 없앰). note kind는 document.py에서 읽기·목록·삭제만 하위호환.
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
        # 라운드11(베이크오프 B1) — 패널·캔버스 경계에 항상 있는 접기 손잡이가 필요해
        # 평범한 QSplitter 대신 _PanelSplitter를 쓴다.
        self._splitter = _PanelSplitter(Qt.Orientation.Horizontal, central)
        # 기본 핸들 폭(플랫폼 기본값 ~4~9px)이 접기 버튼보다 좁아 버튼이 그 폭에 맞춰
        # 잘려 보이는 문제를 실측으로 발견 — 버튼(10px, 2차 피드백으로 폭 절반 축소)이
        # 다 들어갈 만큼만 넓힌다.
        self._splitter.setHandleWidth(10)
        self._splitter.toggle_requested.connect(self._on_splitter_handle_clicked)

        self.side_panel_stack = QStackedWidget(self._splitter)
        self.side_panel_stack.setObjectName("sidePanel")  # 색은 theme.build_stylesheet가 입힌다
        self._splitter.addWidget(self.side_panel_stack)

        self.read_view = ReadModeWidget()
        self.read_view.viewer.zoom_changed.connect(lambda _z: self._refresh_status())
        self.read_view.viewer.page_changed.connect(lambda _p: self._refresh_status())
        self.read_view.viewer.document_opened.connect(lambda _c: self._refresh_status())
        self.read_view.viewer.save_failed.connect(lambda msg: self.statusBar().showMessage(msg, 5000))
        self._splitter.addWidget(self.read_view)

        self.annotate_view = AnnotateModeWidget(self.registry, self.undo_stack, self.read_view.viewer)
        self.annotate_view.action_failed.connect(lambda msg: self.statusBar().showMessage(msg, 4000))
        self.annotate_view.collapse_requested.connect(lambda: self._switch_mode(0))
        self.side_panel_stack.addWidget(self.annotate_view)  # index 0
        self.compose_view = ComposeModeWidget(self.registry, self.undo_stack, self.read_view.viewer)
        self.compose_view.action_failed.connect(lambda msg: self.statusBar().showMessage(msg, 4000))
        self.compose_view.collapse_requested.connect(lambda: self._switch_mode(0))
        self.side_panel_stack.addWidget(self.compose_view)  # index 1
        # 예전엔 여기서 side_panel_stack.hide()로 시작 상태(읽기)를 만들었는데, 라운드11의
        # 스플리터 손잡이(B1)가 "패널 위젯이 hide()되면 그 옆 핸들도 같이 사라진다"는 Qt
        # 기본 동작 때문에 접힌 상태에서 안 보이게 되는 문제가 있었다 — 위젯은 계속
        # show() 상태로 두고 폭(setSizes)만 0으로 줄이는 방식(_set_panel_collapsed)으로
        # 바꿔, 아래 setSizes 호출 하나로 시작 상태를 대신한다(더 이상 .hide()를 안 씀).

        # 뼈대 재검토 라운드5(1191c716, 2026-09-09) — 도구는 이제 사이드패널이 아니라
        # 항상 보이는 메인 툴바에 있다. annotate_view가 만든(자기 레이아웃엔 안 넣은)
        # 세 위젯을 여기서 툴바로 옮겨 담는다 — 그래서 이 호출이 annotate_view 생성
        # "다음"이어야 한다(_build_toolbar를 _build_menubar처럼 앞에서 못 부르는 이유).
        self._build_toolbar()

        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([0, 1100])  # 시작 상태 = 읽기(패널 접힘, _active_mode=0)
        self._splitter.set_collapsed_arrow(True)
        root.addWidget(self._splitter, 1)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar(self))

    def _make_action(
        self, command_id: str, *, icon_text: str | None = None, icon_name: str | None = None
    ) -> QAction:
        """메뉴·툴바가 공유하는 QAction 생성 헬퍼 — 반드시 레지스트리를 거친다
        (위젯에 동작을 직접 박지 않는다는 아키텍처 원칙, CLAUDE.md). `icon_name`을 주면
        듀오톤 아이콘(라운드7, icons.py)을 입힌다 — 메뉴 항목은 관례상 아이콘 없이
        텍스트만 쓰므로 이 인자는 툴바 전용 호출에서만 넘긴다."""
        command = self.registry.get(command_id)
        action = QAction(icon_text or command.title, self)
        if icon_text:
            action.setToolTip(command.title)
        if icon_name is not None:
            theme = get_active_theme()
            action.setIcon(
                icon_assets.get_icon(
                    icon_name,
                    ink_off=theme.ink,
                    ink_on=theme.accent_ink,
                    accent=theme.accent,
                    panel=theme.panel,
                )
            )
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
        # 라운드12(2026-09-11, 사용자 피드백) — 도구줄 축소 토글은 원래 도구줄 오른쪽
        # 끝의 전용 버튼이었으나 "버튼으로 만드는건 별로임 — 메뉴에 숨기던지"로 여기로
        # 옮김(AnnotateModeWidget.toggle_compact_icons 참조).
        view_menu.addAction(self._make_action("view.compact_toolbar"))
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

        # 우상단 명령 검색(S3 아이디어, "우상단에 작게"로 위치 조정 — 라운드4) + 테마
        # 선택 칩 3개(라운드6에선 상태바 우측에 있었으나 2026-09-10 요청으로 이 옆으로
        # 이동 — 검색창과 함께 "우상단 도구 묶음"으로 통일). 코너 위젯은 한 개만
        # 꽂을 수 있어 컨테이너 하나에 둘을 담는다.
        #
        # 라운드12(2026-09-11, 사용자 스크린샷 피드백) — "테마 3개 변경하는거 조그만한
        # 칩같은걸로 3개 만들어서 빠르게 선택"을 요청받아, 순환(클릭할 때마다 다음
        # 테마로) 방식의 텍스트 버튼 하나를 원 모양 칩 3개(테마당 하나, 그 테마의
        # accent 색으로 채움)로 교체 — 어느 테마든 한 번에 바로 고를 수 있다.
        corner = QWidget(menubar)
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(4, 0, 8, 0)
        corner_layout.setSpacing(6)

        self._search_entry = _GlobalSearchEntry(self._open_palette, corner)
        self._search_entry.setFixedWidth(200)
        corner_layout.addWidget(self._search_entry)

        self._theme_chips: list[tuple[QToolButton, str]] = []
        chip_row = QWidget(corner)
        chip_layout = QHBoxLayout(chip_row)
        chip_layout.setContentsMargins(0, 0, 0, 0)
        chip_layout.setSpacing(4)
        for theme_id in THEME_ORDER:
            chip = QToolButton(chip_row)
            chip.setFixedSize(16, 16)
            chip.setToolTip(THEMES[theme_id].label)
            chip.clicked.connect(lambda _checked=False, tid=theme_id: self._apply_theme(tid))
            chip_layout.addWidget(chip)
            self._theme_chips.append((chip, theme_id))
        corner_layout.addWidget(chip_row)

        menubar.setCornerWidget(corner, Qt.Corner.TopRightCorner)

    def _build_toolbar(self) -> None:
        """파일·보기 액션 + 주석 도구(annotate_view가 만들어 둔 tool_bar/color_strip/
        stamp_options) — 뼈대 재검토 라운드5(1191c716)로 도구가 다시 메인 툴바로
        돌아왔다(전엔 사이드패널 그리드, 라운드4). 이 메서드는 annotate_view가 생성된
        "뒤"에 호출돼야 한다(_build_ui 참조)."""
        toolbar = self.addToolBar("메인 툴바")
        toolbar.setMovable(False)
        # 아이콘 스타일 = 듀오톤(라운드7, design-system/projects/pdf-studio.md 참조).
        # 실측 피드백(2026-09-10) — 캡션 텍스트가 있으니 아이콘이 작아 보임 —
        # 캡션을 없애고(아이콘 전용) 그만큼 키운다. 이름은 툴팁으로(_make_action 참조,
        # icon_text가 있으면 command.title을 툴팁으로 세팅해 둠). annotate_view.tool_bar와
        # 통일된 크기(28px)를 쓴다.
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        toolbar.setIconSize(QSize(28, 28))
        open_action = self._make_action("file.open", icon_text="열기", icon_name="file_open")
        save_action = self._make_action("file.save", icon_text="저장", icon_name="file_save")
        zoom_in_action = self._make_action("view.zoom.in", icon_text="확대", icon_name="zoom_in")
        zoom_reset_action = self._make_action("view.zoom.reset", icon_text="100% 줌", icon_name="zoom_reset")
        toolbar.addAction(open_action)
        toolbar.addAction(save_action)
        toolbar.addSeparator()
        toolbar.addAction(zoom_in_action)
        toolbar.addAction(zoom_reset_action)
        toolbar.addSeparator()
        toolbar.addWidget(self.annotate_view.tool_bar)
        self._toolbar_icon_actions = [
            (open_action, "file_open"),
            (save_action, "file_save"),
            (zoom_in_action, "zoom_in"),
            (zoom_reset_action, "zoom_reset"),
        ]

        # color_strip·stamp_options는 별도 둘째 줄에 둔다 — 첫 줄(파일·보기·도구
        # 9버튼)에 같이 넣었더니 일반적인 창 폭(<3000px)에서 QToolBar가 다 못 담을
        # 항목을 소리 없이 오버플로 팝업으로 치워버려(">>" 확장 버튼 뒤), 그 안에 들어간
        # 위젯은 setVisible(True)를 해도 (0,0)에 눌러붙은 채 화면에 안 나타나는 실측
        # 버그가 있었다(넓은 창(3500px)에서는 재현 안 됨 — 폭 부족이 원인임을 이렇게
        # 격리 확인). addToolBarBreak()로 줄을 나누면 이 줄엔 위젯 둘뿐이라 여유가 넉넉함.
        self.addToolBarBreak()
        options_toolbar = self.addToolBar("주석 옵션")
        options_toolbar.setMovable(False)
        # addWidget()의 반환값(QAction)을 반드시 붙잡아 annotate_view에 넘긴다 — 위젯
        # 자체의 setVisible()만으로 여닫으면, 나중에 창 resize 등으로 툴바가 재배치될
        # 때 QToolBarLayout이 액션의 기본 visible=True를 기준으로 위젯을 도로 보이게
        # 만들어 겹쳐 그려지는 실측 버그가 있었다(mode_widgets.py AnnotateModeWidget 주석 참조).
        color_strip_action = options_toolbar.addWidget(self.annotate_view.color_strip)
        stamp_options_action = options_toolbar.addWidget(self.annotate_view.stamp_options)
        self.annotate_view.bind_toolbar_actions(color_strip_action, stamp_options_action, options_toolbar)
        color_strip_action.setVisible(False)
        stamp_options_action.setVisible(False)
        options_toolbar.hide()  # 처음엔 둘 다 숨어 있어 이 줄 자체가 빈 줄로 보이는 것도 막는다

    def _build_mode_rail(self) -> QWidget:
        rail = QWidget(self)
        rail.setObjectName("modeRail")  # 색은 theme.build_stylesheet가 입힌다
        rail.setFixedWidth(62)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        # 뼈대 재검토 라운드5(1191c716, 2026-09-09) — "읽기" 버튼을 뺐다. 패널이
        # 하나도 안 열린 상태가 곧 읽기 모드라 별도 버튼이 필요 없다(버튼 id는
        # _switch_mode의 인덱스(0=읽기 1=주석 2=구성)와 맞춰 1·2만 등록 —
        # 0번은 전용 버튼이 없으므로 _switch_mode가 "버튼 없음"으로 처리한다).
        theme = get_active_theme()
        for label, mode_index, icon_key in [("주석목록", 1, "notes_list"), ("구성", 2, "pages")]:
            button = QToolButton(rail)
            button.setText(label)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIconSize(QSize(20, 20))
            # 실측 버그: 라벨 글자 수가 다르면(주석목록=4자, 구성=2자) 아이콘+캡션
            # 스타일에서 버튼이 각자 콘텐츠 폭으로만 sizeHint를 잡아, 레일 안에서
            # "구성" 버튼만 한쪽(왼쪽)으로 쏠려 보였다(사용자 스크린샷으로 발견) —
            # 레일 폭(62)에 맞춰 최소 폭을 강제해 두 버튼이 항상 같은 폭을 채우게 한다.
            button.setMinimumWidth(62)
            # rail_button_style의 :checked는 배경만 옅게 물들 뿐 글자색은 그대로 ink라
            # (메인 툴바의 꽉 찬 강조색 배경과 다름) 아이콘도 on/off 둘 다 ink로 둔다.
            button.setIcon(
                icon_assets.get_icon(
                    icon_key, ink_off=theme.ink, ink_on=theme.ink, accent=theme.accent, panel=theme.panel
                )
            )
            button.setCheckable(True)
            button.setStyleSheet(rail_button_style(theme))
            # 마우스 클릭만 "이미 열린 패널을 다시 누르면 닫는다"는 토글 제스처를 갖는다
            # (라운드4 확정) — 팔레트·단축키(app.mode.*)는 항상 그 모드로 그냥 전환한다.
            button.clicked.connect(lambda _checked, i=mode_index: self._on_rail_button_clicked(i))
            self._mode_group.addButton(button, mode_index)
            self._rail_buttons.append((button, icon_key))  # 테마 전환 시 스타일·아이콘을 다시 입히려고 붙잡아 둠
            layout.addWidget(button)
        return rail

    # ---- 동작 ----

    def _open_palette(self) -> None:
        CommandPalette(self.registry, self).exec()

    def _apply_theme(self, theme_id: str, *, persist: bool = True) -> None:
        """테마 3종(라운드6) 전환 — QApplication 전역 스타일시트(크롬)·레일 버튼(개별
        setStyleSheet라 전역 시트로는 안 닿음)·캔버스 배경(QSS로 안 닿는 이유는
        viewer_widget.py 참조) 세 곳을 함께 맞춘다."""
        theme = set_active_theme(theme_id)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_stylesheet(theme))
        style = rail_button_style(theme)
        for button, icon_key in self._rail_buttons:
            button.setStyleSheet(style)
            button.setIcon(
                icon_assets.get_icon(
                    icon_key, ink_off=theme.ink, ink_on=theme.ink, accent=theme.accent, panel=theme.panel
                )
            )
        for action, icon_name in self._toolbar_icon_actions:
            action.setIcon(
                icon_assets.get_icon(
                    icon_name,
                    ink_off=theme.ink,
                    ink_on=theme.accent_ink,
                    accent=theme.accent,
                    panel=theme.panel,
                )
            )
        self.annotate_view.refresh_icons(theme)
        self.compose_view.refresh_icons(theme)
        self._splitter.refresh_theme()
        self.read_view.viewer.apply_canvas_theme(theme.panel)
        for chip, chip_theme_id in self._theme_chips:
            chip_theme = THEMES[chip_theme_id]
            ring = theme.ink if chip_theme_id == theme_id else "transparent"
            chip.setStyleSheet(
                f"QToolButton {{ background: {chip_theme.accent}; border-radius: 8px; "
                f"border: 2px solid {ring}; }}"
            )
            chip.setToolTip(f"{chip_theme.label}{' (현재 테마)' if chip_theme_id == theme_id else ''}")
        if persist:
            self._settings_store.save_theme(theme.id)

    def _on_rail_button_clicked(self, index: int) -> None:
        if index != 0 and self._active_mode == index:
            # 이미 열려 있는 패널 버튼을 다시 누르면 패널을 닫고 읽기로 복귀(라운드4 확정).
            self._switch_mode(0)
            return
        self._switch_mode(index)

    def _on_splitter_handle_clicked(self) -> None:
        """패널·캔버스 경계의 접기 손잡이(라운드11 베이크오프 B1) — 지금 패널이 열려
        있으면 닫고, 닫혀 있으면 마지막으로 열려 있던 패널(주석목록/구성)을 그대로
        되돌린다. 레일 버튼을 다시 찾아 누를 필요 없이 이 손잡이 하나로 왕복 가능."""
        if self._active_mode == 0:
            self._switch_mode(self._last_panel_mode)
        else:
            self._switch_mode(0)

    def _set_panel_collapsed(self, collapsed: bool) -> None:
        """패널을 접거나 편다 — `side_panel_stack.hide()`가 아니라 스플리터 폭을
        0으로/복원하는 방식을 쓴다(라운드11). 위젯을 hide()하면 그 옆 스플리터 핸들도
        Qt 기본 동작으로 같이 사라져, 핸들에 박아 둔 접기 손잡이(B1)가 패널이 닫힌
        동안 사라지는 문제가 있었다 — 위젯은 항상 show() 상태로 두고 폭만 조절한다."""
        sizes = self._splitter.sizes()
        total = sum(sizes) or 1
        currently_collapsed = sizes[0] <= 1
        if collapsed == currently_collapsed:
            self._splitter.set_collapsed_arrow(collapsed)
            return
        if collapsed:
            if sizes[0] > 1:
                self._last_panel_width = sizes[0]
            self._splitter.setSizes([0, total])
        else:
            width = min(self._last_panel_width, max(total - 200, 120))
            self._splitter.setSizes([width, total - width])
        self._splitter.set_collapsed_arrow(collapsed)

    def _switch_mode(self, index: int) -> None:
        # 캔버스(read_view)는 세 모드 어디서든 안 바뀐다(라운드4) — 여기서 하는 일은
        # 사이드 패널(side_panel_stack)의 내용을 고르고 여닫는 것뿐이다. 도구 선택은
        # 더 이상 이 메서드가 관여하지 않는다(라운드5 — 도구는 늘 보이는 메인 툴바
        # 소관, annotate_view.set_active()는 삭제됨).
        self._active_mode = index
        if index == 1:  # 주석
            self.side_panel_stack.setCurrentWidget(self.annotate_view)
            self._last_panel_mode = 1
            self._set_panel_collapsed(False)
        elif index == 2:  # 구성
            self.side_panel_stack.setCurrentWidget(self.compose_view)
            self._last_panel_mode = 2
            self._set_panel_collapsed(False)
        else:  # 읽기 — 전용 레일 버튼이 없다(라운드5).
            self._set_panel_collapsed(True)
        button = self._mode_group.button(index)
        if button is not None:
            button.setChecked(True)
        else:
            # index 0(읽기)엔 버튼이 없다 — QButtonGroup은 "아무것도 안 고름"을 자동으로
            # 표현 못 하므로(exclusive 그룹은 이전 체크가 남는다) 직접 전부 해제한다.
            for other in self._mode_group.buttons():
                other.setChecked(False)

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
