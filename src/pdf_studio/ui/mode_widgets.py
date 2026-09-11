from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QUndoStack
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..commands import CommandRegistry
from ..commands.annotation_commands import AddAnnotationCommand, DeleteAnnotationCommand
from ..commands.page_commands import DeletePageCommand, InsertPagesCommand, MovePageCommand, RotatePageCommand
from ..pdf import PdfOpenError, classify_insertable
from ..pdf.document import ANNOTATION_KIND_LABELS, COLOR_ADJUSTABLE_KINDS, AnnotationEntry
from ..pdf.stamp_pipeline import SignatureNotFoundError, compose_stamp, extract_signature_png, tint_png
from ..stamp_library import StampAsset, StampLibrary
from . import icons as icon_assets
from .page_list_widget import PageListWidget
from .search_bar import SearchBar
from .theme import Theme, get_active_theme
from .viewer_widget import HIT_TEST_MARGIN_PT, PdfViewerWidget

# 공통 색 스트립(M5 CLAUDE.md 결정) — 밑줄·취소선·도형·잉크·스탬프(잉크 치환)가 공유한다.
# None(기본)은 "그 kind의 원래 기본색을 쓴다"는 뜻 — 스탬프에선 "추출된 원색(보통 검정)
# 그대로"와 같다. 값은 fitz 관례(0~1 RGB).
COLOR_SWATCHES: list[tuple[str, tuple[float, float, float] | None]] = [
    ("기본", None),
    ("검정", (0.05, 0.05, 0.05)),
    ("파랑", (0.15, 0.4, 0.95)),
    ("빨강", (0.85, 0.2, 0.2)),
    ("초록", (0.2, 0.55, 0.3)),
]

DEFAULT_STAMP_WIDTH_PT = 120.0  # 처음 스탬프를 찍을 때 쓰는 기본 너비 — 이후엔 직접 바꾼 값을 기억한다


class ReadModeWidget(QWidget):
    """읽기 모드 — 크롬 최소, 페이지가 화면 대부분(PRD §3-1). 실제 렌더 뷰(M1)를 그대로 채운다."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAcceptDrops(True)  # 탐색기에서 PDF를 끌어다 놓으면 열림(2026-09-10 요청)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.viewer = PdfViewerWidget(self)

        self._empty_label = QLabel("Ctrl+O로 PDF 열기", self)
        self._empty_label.setObjectName("emptyStateLabel")  # 색은 theme.build_stylesheet가 입힌다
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

    def open_search(self) -> None:
        self.search_bar.show()
        self.search_bar.focus_input()

    def close_search(self) -> None:
        self.viewer.clear_search()
        self.search_bar.clear_input()
        self.search_bar.hide()

    def _on_search_requested(self, query: str) -> None:
        self.viewer.search(query)

    # ---- 탐색기 파일 드래그 (2026-09-10 요청, page_list_widget.py와 같은 표준 D&D API) ----

    def dragEnterEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        if any(Path(url.toLocalFile()).suffix.lower() == ".pdf" for url in urls):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.suffix.lower() == ".pdf":
                self.open_document(path)
                event.acceptProposedAction()
                return


ANNOTATE_TOOLS: list[tuple[str | None, str, str]] = [
    # (draw_tool_id|None(팬/선택), 버튼 라벨, command_id)
    # 순서 = 라운드6(design-system/projects/pdf-studio.md) 확정 — 실사용 빈도 반영:
    # 하이라이트·자유영역·사각형(빨강 네모 용도)을 먼저, 나머지는 뒤로(2026-09-10).
    (None, "선택", "annotate.tool.select"),
    ("highlight", "하이라이트", "annotate.tool.highlight"),
    # 자유영역 = 텍스트 스냅 없이 드래그한 사각형 그대로(_on_gesture_completed 참조) —
    # "텍스트·이미지 구분 없이 쓴다"는 사용자 확인(2026-09-10)에 맞춘 별도 도구.
    ("freeform_highlight", "자유영역", "annotate.tool.freeform_highlight"),
    ("shape", "사각형", "annotate.tool.shape"),
    # 화살표(신규, §4-7 상호작용 재검토) — 사각형 바로 다음(사용자 확정, 실사용 빈도 축).
    ("arrow", "화살표", "annotate.tool.arrow"),
    ("underline", "밑줄", "annotate.tool.underline"),
    ("strikeout", "취소선", "annotate.tool.strikeout"),
    # 표시 라벨만 "펜"으로 바꿈(사용자 피드백, 2026-09-09) — kind="ink" 내부 식별자는
    # PDF 표준 주석 타입 이름(Ink)과 그대로 맞춰 안 건드림.
    ("ink", "펜", "annotate.tool.ink"),
    ("freetext", "텍스트 상자", "annotate.tool.freetext"),
    # "메모"(팝업 아이콘형) 버튼은 여기서 삭제(§4-7 상호작용 재검토, 사용자 확정 —
    # "일단 필요없음"). kind="note"는 하위호환으로만 유지: 기존 문서에 이미 있는 note
    # 주석은 document.py의 list_annotations()/iter_all_annotation_rects()가 계속
    # 읽고·그리고, 목록 패널·Del 삭제도 그대로 된다 — 이 툴바에서 새로 만드는 UI만 없앤다.
    ("stamp", "스탬프", "annotate.tool.stamp"),
]


def _icon_key(tool_id: str | None) -> str:
    """ANNOTATE_TOOLS의 tool_id를 icons.py의 아이콘 이름으로 — "선택"(팬/선택 도구)만
    tool_id가 None이라 별도 키("select")로 매핑하고, 나머지는 tool_id 그대로가 곧
    icons._ICON_BODIES의 키다."""
    return tool_id if tool_id is not None else "select"


def _tool_icon(tool_id: str | None, theme: Theme) -> QIcon:
    return icon_assets.get_icon(
        _icon_key(tool_id),
        ink_off=theme.ink,
        ink_on=theme.accent_ink,
        accent=theme.accent,
        panel=theme.panel,
    )


def _compact_icon(compact: bool, theme: Theme) -> QIcon:
    """도구줄 축소 토글(라운드11 A3) 아이콘 — 지금 축소 상태면 "펼치기" 아이콘을,
    아니면 "축소하기" 아이콘을 보여준다(다음에 누르면 될 동작을 그린다)."""
    return icon_assets.get_icon(
        "toolbar_expand" if compact else "toolbar_compact",
        ink_off=theme.ink,
        ink_on=theme.accent_ink,
        accent=theme.accent,
        panel=theme.panel,
    )


def _panel_header_collapse_icon(theme: Theme) -> QIcon:
    return icon_assets.get_icon(
        "chevron_left", ink_off=theme.ink_muted, ink_on=theme.ink_muted, accent=theme.accent, panel=theme.panel
    )


def _build_panel_header(title: str, on_collapse, parent: QWidget) -> tuple[QWidget, QToolButton]:
    """사이드 패널 헤더 한 줄(제목 + 접기 아이콘) — §3-1 라운드11 베이크오프 B2.
    AnnotateModeWidget·ComposeModeWidget이 공유하는 헤더 모양이라 여기 하나로 뺀다.

    아이콘은 유니코드 글자("❮") 대신 icons.py 듀오톤(`chevron_left`)을 쓴다 — 도구줄
    축소 토글과 같은 실측 피드백(2026-09-11, 폰트 글자가 가늘어 잘 안 보임)을 미리
    피하려는 것."""
    header = QWidget(parent)
    row = QHBoxLayout(header)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(4)
    label = QLabel(title, header)
    label.setObjectName("panelHeader")  # 색은 theme.build_stylesheet가 입힌다(라운드6)
    label.setStyleSheet("font-weight: 600; font-size: 11px;")
    row.addWidget(label)
    row.addStretch()
    collapse_button = QToolButton(header)
    collapse_button.setIcon(_panel_header_collapse_icon(get_active_theme()))
    collapse_button.setIconSize(QSize(14, 14))
    collapse_button.setToolTip("패널 접기")
    collapse_button.setAutoRaise(True)
    collapse_button.setFixedSize(22, 22)
    collapse_button.clicked.connect(on_collapse)
    row.addWidget(collapse_button)
    return header, collapse_button


class AnnotateModeWidget(QWidget):
    """주석 관련 위젯 모음 — 도구 상태·주석 생성 로직을 소유(§4-7 F6, M4).

    ⚠ 뼈대 재검토 라운드4(2026-09-09, `a0a01df3`)에서는 도구 버튼을 이 위젯의
    사이드패널 안 그리드로 옮겼었으나, 같은 날 더 나중 라운드(라운드5, `1191c716`
    아티팩트)로 다시 뒤집혔다 — 도구는 **항상 보이는 메인 툴바**(MainWindow 소유)로
    돌아가고, 이 위젯의 `panel`(QListWidget)은 이제 순수 "주석 목록"(정리·점프용)
    전용이다. 그래서 `tool_bar`/`color_strip`/`stamp_options` 세 위젯은 이 클래스가
    만들지만(도구 상태·주석 생성과 강하게 묶여 있으므로) **자기 레이아웃에 안 넣는다** —
    MainWindow가 생성 직후 자기 툴바에 `addWidget()`으로 옮겨 담는다. 도구 선택은
    더 이상 "패널이 열려 있는지"와 무관하다(캔버스가 세 모드 전부 공유 고정이므로
    — MainWindow의 `_switch_mode` 참조) — 그래서 이전에 있던 `set_active()`(패널
    여닫을 때 도구를 걸고/떼던 메서드)는 삭제했다."""

    action_failed = Signal(str)  # 스탬프를 안 고르고 찍으려 함 등 — MainWindow가 상태바로 보여줌
    # 패널 헤더 안 접기 아이콘(§3-1 라운드11 베이크오프 B2) — 레일 버튼 재클릭과 동일한
    # "닫기" 동작을 패널 안에서 바로 하게 해준다. MainWindow가 이 신호를
    # `_switch_mode(0)`에 연결한다.
    collapse_requested = Signal()

    NORMAL_ICON_SIZE = 28
    COMPACT_ICON_SIZE = 18  # 도구줄 축소 토글(라운드11 베이크오프 A3)이 전환하는 크기

    def __init__(
        self,
        registry: CommandRegistry,
        undo_stack: QUndoStack,
        viewer: PdfViewerWidget,
        parent: QWidget | None = None,
        stamp_library: StampLibrary | None = None,
    ):
        super().__init__(parent)
        self._registry = registry
        self._undo_stack = undo_stack
        self._viewer = viewer
        self._stamp_library = stamp_library or StampLibrary()

        # 스탬프 배치 설정 — PRD §4-4 "마지막 배치 크기 기억"(세션 내 한정, 앱 재시작까지
        # 영구 보존할 필요는 없다고 판단). 색은 COLOR_SWATCHES와 같은 공통 상태(_current_color)를
        # 그대로 쓴다(M5 CLAUDE.md 결정 — "같은 경로").
        self._current_color: tuple[float, float, float] | None = None
        self._selected_asset: StampAsset | None = None
        self._stamp_width_pt = DEFAULT_STAMP_WIDTH_PT
        self._stamp_rotation = 0
        self._stamp_opacity = 1.0

        # 도구 바·색 스트립·스탬프 옵션 — 클래스 docstring 참조: 이 위젯의 레이아웃에
        # 안 넣는다. MainWindow가 생성 직후 자기 툴바로 옮겨 담는다.
        self.tool_bar = self._build_tool_bar()
        self.color_strip = self._build_color_strip()
        self.stamp_options = self._build_stamp_options()
        # MainWindow가 toolbar.addWidget()의 반환값(QAction)을 여기 채워 넣는다
        # (bind_toolbar_actions 참조) — QToolBar에 위젯을 얹은 뒤엔 위젯 자체의
        # setVisible()이 아니라 이 QAction의 setVisible()로 여닫아야 한다(실측 버그:
        # widget.hide()만으로는 나중에 창 resize 등으로 툴바가 재배치될 때
        # QToolBarLayout이 액션의 기본 visible=True를 기준으로 위젯을 도로 보이게
        # 만들어, (0,0)에 다른 버튼과 겹쳐 그려지는 상태가 됐다). 바인딩 전(=이
        # 위젯이 툴바 밖에서 단독으로 쓰이는 경우)엔 위젯 자체 setVisible로 폴백한다.
        self._color_strip_action: QAction | None = None
        self._stamp_options_action: QAction | None = None
        self._options_row: QWidget | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        header, self._header_collapse_button = _build_panel_header(
            "주석 목록", self.collapse_requested.emit, self
        )
        layout.addWidget(header)

        self.panel = QListWidget(self)
        self.panel.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.panel.customContextMenuRequested.connect(self._on_panel_context_menu)
        self.panel.itemClicked.connect(self._on_item_clicked)
        # 목록 선택 상태가 바뀔 때마다(목록 클릭이든 캔버스 클릭이든) 캔버스의 선택 표시를
        # 한 경로로 맞춘다(§4-7 재검토 — 클릭=선택, Del=삭제).
        self.panel.currentItemChanged.connect(self._on_panel_selection_changed)
        layout.addWidget(self.panel, 1)

        viewer.document_opened.connect(lambda _c: self._refresh_list())
        viewer.document_changed.connect(lambda _c: self._refresh_list())
        viewer.annotation_gesture_completed.connect(self._on_gesture_completed)
        viewer.annotation_clicked.connect(self._on_canvas_clicked)

        self._refresh_stamp_menu()

    def _build_tool_bar(self) -> QWidget:
        """주석 도구 가로줄 — 뼈대 재검토 라운드5(1191c716, 2026-09-09)로 사이드패널
        그리드에서 되돌아온 형태. 이 위젯 자체가 어디 화면에 붙는지는 모른다(클래스
        docstring 참조) — MainWindow가 자기 툴바에 얹는다. 항상 보이므로 패널을 안
        열어도 도구를 바로 쓸 수 있다."""
        bar = QWidget(self)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(0, 0, 0, 0)
        bar_layout.setSpacing(2)

        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        self._tool_buttons: dict[str | None, QToolButton] = {}
        theme = get_active_theme()
        for tool_id, label, command_id in ANNOTATE_TOOLS:
            button = QToolButton(bar)
            button.setText(label)
            # 실측 피드백(2026-09-10) — 캡션 텍스트가 있으니 아이콘이 작게 느껴짐.
            # 캡션을 없애고(아이콘 전용) 그만큼 아이콘을 확 키운다 — 이름은 툴팁으로.
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setToolTip(label)
            button.setIconSize(QSize(self.NORMAL_ICON_SIZE, self.NORMAL_ICON_SIZE))
            button.setIcon(_tool_icon(tool_id, theme))
            button.setCheckable(True)
            # 위젯이 동작을 직접 박지 않고 레지스트리만 거친다 — mode rail과 같은 원칙.
            button.clicked.connect(lambda _checked, cid=command_id: self._registry.execute(cid))
            self._tool_group.addButton(button)
            self._tool_buttons[tool_id] = button
            bar_layout.addWidget(button)
        self._tool_buttons[None].setChecked(True)

        # 도구 줄 축소 토글(§3-1 라운드11 베이크오프 A3, 사용자 확정) — 아무 도구도 안
        # 숨기고 아이콘 크기만 줄여 더 좁은 자리에 10개를 그대로 담는다. XChange의
        # 리본 축소 버튼처럼 도구 줄 오른쪽 끝에 항상 있는 아이콘 하나로 토글.
        #
        # 실측 피드백(2026-09-11) — 처음엔 유니코드 글자("⤢")만 놓고 아이콘 크기
        # 지정을 안 해서, 옆의 28px 듀오톤 아이콘들 사이에서 유독 작고 흐리게
        # 보였다("우상단은 잘 안 보임"). 다른 도구 버튼과 완전히 같은 방식
        # (icons.py 듀오톤 + setIconSize)으로 바꿔 시인성을 맞췄다.
        bar_layout.addStretch()
        self._compact_button = QToolButton(bar)
        self._compact_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self._compact_button.setIconSize(QSize(self.NORMAL_ICON_SIZE, self.NORMAL_ICON_SIZE))
        self._compact_button.setIcon(_compact_icon(False, theme))
        self._compact_button.setToolTip("도구 아이콘 촘촘하게")
        self._compact_button.setCheckable(True)
        self._compact_button.clicked.connect(self._toggle_compact_icons)
        bar_layout.addWidget(self._compact_button)
        return bar

    def _toggle_compact_icons(self, checked: bool) -> None:
        size = self.COMPACT_ICON_SIZE if checked else self.NORMAL_ICON_SIZE
        for button in self._tool_buttons.values():
            button.setIconSize(QSize(size, size))
        self._compact_button.setIcon(_compact_icon(checked, get_active_theme()))

    def refresh_icons(self, theme: Theme) -> None:
        """테마가 바뀔 때(MainWindow._apply_theme) 도구 아이콘을 새 색으로 다시 그린다 —
        QIcon은 QSS의 color 변경을 따라가지 않는 정적 픽스맵이라(icons.py 모듈 docstring
        참조) 테마 전환마다 이 메서드를 호출해 다시 만들어야 한다."""
        for tool_id, button in self._tool_buttons.items():
            button.setIcon(_tool_icon(tool_id, theme))
        self._compact_button.setIcon(_compact_icon(self._compact_button.isChecked(), theme))
        self._header_collapse_button.setIcon(_panel_header_collapse_icon(theme))

    def _build_color_strip(self) -> QWidget:
        """밑줄·취소선·도형·잉크·스탬프가 공유하는 색 선택줄(M5) — 해당 도구가 선택된
        동안만 보인다(set_tool()이 토글). 새로 만들 다음 주석이 이 색을 쓴다 —
        기존 주석의 색은 바꾸지 않는다(생성 시점에 개별로 저장, document.py 참조)."""
        strip = QWidget(self)
        bar_layout = QHBoxLayout(strip)
        bar_layout.setContentsMargins(6, 0, 6, 0)
        bar_layout.setSpacing(4)

        self._color_group = QButtonGroup(self)
        self._color_group.setExclusive(True)
        for label, rgb in COLOR_SWATCHES:
            button = QToolButton(strip)
            button.setText(label)
            button.setCheckable(True)
            if rgb is not None:
                qc = QColor.fromRgbF(*rgb)
                button.setStyleSheet(f"QToolButton:checked {{ border: 2px solid {qc.name()}; }}")
            button.clicked.connect(lambda _checked, c=rgb: self._set_current_color(c))
            self._color_group.addButton(button)
            bar_layout.addWidget(button)
        self._color_group.buttons()[0].setChecked(True)
        # ⚠ 여기서 strip.hide()를 부르지 않는다 — QToolBar에 addWidget()하기 "전"에
        # 숨겨진 위젯은 QToolBarLayout이 배치 계산에서 완전히 빼놓고, 나중에 show()해도
        # (0,0)에 눌러붙은 채 다른 버튼과 겹쳐 그려지는 실측 버그를 만든다(1500px
        # 폭에서도 재현, 최소 재현 스니펫으로 원인 격리 확인). MainWindow가 이 위젯을
        # 툴바에 addWidget()으로 넣은 "다음"에 숨기는 걸 책임진다(초기 도구=선택이라
        # 처음엔 숨어야 하므로 그 로직은 어딘가에 있어야 한다 — 그 자리를 여기서
        # MainWindow._build_toolbar()로 옮겼다).
        return strip

    def _build_stamp_options(self) -> QWidget:
        """스탬프 도구 전용 — 보관함 팝오버(+ 등록) · 회전 · 투명도 · 너비. 스탬프 도구가
        선택된 동안만 보인다(색은 위 공통 색 스트립과 같은 자리에서 같이 나온다)."""
        options = QWidget(self)
        bar_layout = QHBoxLayout(options)
        bar_layout.setContentsMargins(6, 0, 6, 0)
        bar_layout.setSpacing(6)

        self._stamp_button = QToolButton(options)
        self._stamp_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._stamp_menu = QMenu(self._stamp_button)
        self._stamp_button.setMenu(self._stamp_menu)
        bar_layout.addWidget(self._stamp_button)

        bar_layout.addWidget(QLabel("회전", options))
        self._rotation_button = QToolButton(options)
        self._rotation_button.setText("0°")
        self._rotation_button.clicked.connect(self._cycle_stamp_rotation)
        bar_layout.addWidget(self._rotation_button)

        bar_layout.addWidget(QLabel("투명도", options))
        self._opacity_slider = QSlider(Qt.Orientation.Horizontal, options)
        self._opacity_slider.setRange(10, 100)
        self._opacity_slider.setValue(100)
        self._opacity_slider.setFixedWidth(80)
        self._opacity_slider.valueChanged.connect(self._on_opacity_changed)
        bar_layout.addWidget(self._opacity_slider)

        bar_layout.addWidget(QLabel("너비(pt)", options))
        self._width_spin = QSpinBox(options)
        self._width_spin.setRange(20, 400)
        self._width_spin.setValue(int(self._stamp_width_pt))
        self._width_spin.valueChanged.connect(self._on_width_changed)
        bar_layout.addWidget(self._width_spin)

        # ⚠ 여기서도 options.hide()를 부르지 않는다 — 위 _build_color_strip과 같은 이유
        # (MainWindow._build_toolbar()가 addWidget() 다음에 숨긴다).
        return options

    # ---- MainWindow가 호출 ----

    def bind_toolbar_actions(
        self, color_strip_action: QAction, stamp_options_action: QAction, options_row: QWidget | None = None
    ) -> None:
        """`toolbar.addWidget(self.color_strip)`/`addWidget(self.stamp_options)`의
        반환값을 MainWindow가 여기로 넘긴다 — 클래스 docstring·`__init__` 주석 참조.
        `options_row`(둘을 담은 둘째 줄 QToolBar)를 같이 넘기면, 색 스트립·스탬프
        옵션이 둘 다 안 보일 때 그 줄 자체(빈 줄)도 접는다."""
        self._color_strip_action = color_strip_action
        self._stamp_options_action = stamp_options_action
        self._options_row = options_row

    # ---- 도구 선택 ----

    def set_tool(self, tool: str | None) -> None:
        self._viewer.set_draw_tool(tool)
        button = self._tool_buttons.get(tool)
        if button is not None:
            button.setChecked(True)
        show_color = tool in COLOR_ADJUSTABLE_KINDS
        show_stamp = tool == "stamp"
        if self._color_strip_action is not None:
            self._color_strip_action.setVisible(show_color)
        else:
            self.color_strip.setVisible(show_color)
        if self._stamp_options_action is not None:
            self._stamp_options_action.setVisible(show_stamp)
        else:
            self.stamp_options.setVisible(show_stamp)
        if self._options_row is not None:
            self._options_row.setVisible(show_color or show_stamp)

    def _set_current_color(self, color: tuple[float, float, float] | None) -> None:
        self._current_color = color

    def _cycle_stamp_rotation(self) -> None:
        self._stamp_rotation = (self._stamp_rotation + 90) % 360
        self._rotation_button.setText(f"{self._stamp_rotation}°")

    def _on_opacity_changed(self, value: int) -> None:
        self._stamp_opacity = value / 100.0

    def _on_width_changed(self, value: int) -> None:
        self._stamp_width_pt = float(value)

    # ---- 스탬프 보관함 (M5, PRD §4-4 F3) ----

    def _refresh_stamp_menu(self) -> None:
        self._stamp_menu.clear()
        assets = self._stamp_library.list_assets()
        if not assets:
            empty = self._stamp_menu.addAction("등록된 스탬프 없음")
            empty.setEnabled(False)
        for asset in assets:
            action = self._stamp_menu.addAction(asset.name)
            action.triggered.connect(lambda _checked=False, a=asset: self._select_stamp_asset(a))
        self._stamp_menu.addSeparator()
        self._stamp_menu.addAction("+ 새 스탬프 등록…").triggered.connect(self._register_new_stamp)
        self._update_stamp_button_label()

    def _select_stamp_asset(self, asset: StampAsset) -> None:
        self._selected_asset = asset
        self._update_stamp_button_label()

    def _update_stamp_button_label(self) -> None:
        self._stamp_button.setText(self._selected_asset.name if self._selected_asset else "보관함 ▾")

    def _register_new_stamp(self) -> None:
        """사진 한 장을 받아 추출 파이프라인(Pillow+numpy, PRD §4-4)을 돌리고 보관함에
        등록한다. 입력이 손으로 그린 사인이 아니라(예: 이미 투명한 깨끗한 직인 PNG) 이 처리를
        거쳐도 결과는 동등하다 — 어차피 배치 시점에 색을 다시 입히므로(tint_png) 원본
        잉크 색은 의미가 없어진다(검정이든 빨강이든 알파만 쓴다)."""
        path, _filter = QFileDialog.getOpenFileName(
            self, "스탬프로 등록할 사진/이미지", "", "이미지 (*.png *.jpg *.jpeg *.bmp *.tif *.tiff)"
        )
        if not path:
            return
        try:
            png_bytes = extract_signature_png(Path(path).read_bytes())
        except SignatureNotFoundError as exc:
            self.action_failed.emit(str(exc))
            return
        except Exception as exc:  # Pillow가 못 여는 파일 등
            self.action_failed.emit(f"이미지를 처리할 수 없음: {exc}")
            return
        name, ok = QInputDialog.getText(self, "스탬프 이름", "이름(목록에 표시됨):")
        if not ok or not name:
            return
        asset = self._stamp_library.add(name, png_bytes)
        self._refresh_stamp_menu()
        self._select_stamp_asset(asset)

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

    def _on_canvas_clicked(self, page_index: int, point: QPointF) -> None:
        """"선택" 도구로 캔버스를 클릭했을 때(PdfViewerWidget.annotation_clicked, §4-7
        재검토 — 클릭=선택, Del=삭제). 겹치는 주석이 있으면 목록 패널의 현재 항목으로
        만든다(=선택) — 캔버스 표시는 currentItemChanged 핸들러가 따라간다. 빈 곳을
        클릭하면 선택을 해제한다."""
        document = self._viewer.document
        if document is None:
            return
        annotation_id = self._hit_test_annotation(document, page_index, point)
        if annotation_id is None:
            self.panel.setCurrentItem(None)
            return
        self._select_in_list(page_index, annotation_id)

    def _hit_test_annotation(self, document, page_index: int, point: QPointF) -> str | None:
        """point(페이지-로컬 pt)와 겹치는 주석 중 마지막(=가장 나중에 추가돼 화면
        최상단으로 간주) 것의 annotation_id. 밑줄·취소선·펜·화살표는 원래 rect가 선처럼
        얇아 클릭이 잘 안 맞으므로 HIT_TEST_MARGIN_PT만큼 여유를 준다."""
        margin = HIT_TEST_MARGIN_PT
        candidates = [
            entry
            for entry in document.list_annotations()
            if entry.page_index == page_index
            and entry.rect.adjusted(-margin, -margin, margin, margin).contains(point)
        ]
        if not candidates:
            return None
        return candidates[-1].annotation_id

    def _on_panel_selection_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            self._viewer.set_selection_indicator(None, None)
            return
        entry: AnnotationEntry = current.data(Qt.ItemDataRole.UserRole)
        self._viewer.set_selection_indicator(entry.page_index, entry.rect)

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
        # 텍스트상자 인라인 편집 중엔 Del 키가 편집 중인 글자가 아니라 이전에 목록에서
        # 선택돼 있던 다른 주석을 지우면 안 되므로 이 기간엔 삭제 커맨드를 잠근다.
        if self._viewer.is_editing_text():
            return False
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
            entry.color,
        )
        self._undo_stack.push(command)

    def _on_gesture_completed(self, kind: str, page_index: int, geometry: object) -> None:
        """캔버스 드래그/클릭 제스처가 끝났을 때(PdfViewerWidget.annotation_gesture_completed).
        스탬프는 geometry가 클릭 위치(QPointF)뿐이라 여기서 배치 rect·최종 이미지를
        완성한다. freetext는 geometry가 클릭 위치(QPointF)이고, 인라인 편집(캔버스 위
        자동확장 입력 상자, §4-7 재검토)이 끝난 뒤에야 실제 주석이 만들어지므로 별도
        경로(_begin_inline_freetext)로 넘긴다 — 이 메서드에서 바로 AddAnnotationCommand를
        만들지 않는다. "메모"(팝업형)는 §4-7 재검토로 툴바에서 빠져 이 분기에 없다(kind는
        하위호환으로만 남음, document.py 참조).

        `kind`는 눌린 도구 버튼의 id이지 항상 PDF 주석 종류와 같지는 않다 — "하이라이트"·
        "밑줄"·"취소선"은 드래그한 사각형을 실제 글자 경계에 스냅하고(document.words_in_rect,
        라운드6·§4-7 재검토), "자유영역"은 별도 도구 버튼이지만 실제로는 스냅 없는
        highlight 주석 하나로 저장된다(document.py의 ANNOTATION_TYPE_TO_KIND에
        "freeform_highlight"라는 kind가 따로 없다 — 텍스트·이미지 구분 없이 쓰는 도구라
        문서 위에서는 평범한 하이라이트와 구분할 이유가 없다는 판단, 목록·색·undo 전부
        기존 하이라이트 경로를 그대로 탄다)."""
        document = self._viewer.document
        if document is None:
            return
        if kind == "stamp":
            self._place_stamp(document, page_index, geometry)  # type: ignore[arg-type]
            return
        if kind == "freetext":
            self._begin_inline_freetext(document, page_index, geometry)  # type: ignore[arg-type]
            return
        annotation_kind = kind
        if kind in ("highlight", "underline", "strikeout"):
            snapped = document.words_in_rect(page_index, geometry)  # type: ignore[arg-type]
            if snapped is not None:
                geometry = snapped
        elif kind == "freeform_highlight":
            annotation_kind = "highlight"  # 스냅 없이 드래그한 사각형 그대로 저장
        color = self._current_color if annotation_kind in COLOR_ADJUSTABLE_KINDS else None
        self._push_annotation(document, page_index, annotation_kind, geometry, "", color)

    def _push_annotation(
        self,
        document,
        page_index: int,
        annotation_kind: str,
        geometry: object,
        content: str,
        color: tuple[float, float, float] | None,
    ) -> None:
        command = AddAnnotationCommand(
            document, page_index, annotation_kind, geometry, content, self._on_mutation, color
        )
        self._undo_stack.push(command)
        # PRD §4-7 미세규칙 — 새로 만든 주석 자동 선택.
        self._select_in_list(page_index, command.annotation_id)

    def _begin_inline_freetext(self, document, page_index: int, point: QPointF) -> None:
        """§4-7 재검토 — "텍스트 상자"를 QInputDialog 모달 대신 캔버스 위 인라인 편집으로
        바꿈(사용자 확정). 편집이 끝나야 실제 주석이 생기므로 여기선 뷰어에 편집 상자만
        띄우고, 커밋 콜백에서 실제로 AddAnnotationCommand를 만든다. 빈 텍스트로 편집을
        마치면(포커스 아웃) 기존 QInputDialog 취소와 같게 아무 것도 만들지 않는다."""

        def on_commit(text: str, rect: QRectF) -> None:
            if not text.strip():
                return
            self._push_annotation(document, page_index, "freetext", rect, text, None)

        def on_cancel() -> None:
            return

        self._viewer.begin_inline_freetext(page_index, point, on_commit, on_cancel)

    def _place_stamp(self, document, page_index: int, click_point: QPointF) -> None:
        if self._selected_asset is None:
            self.action_failed.emit("먼저 보관함에서 스탬프를 고를 것")
            return
        source_png = self._stamp_library.read_png(self._selected_asset)
        rgb255 = (
            tuple(round(channel * 255) for channel in self._current_color)
            if self._current_color is not None
            else None
        )
        tinted = tint_png(source_png, rgb255)
        final_png = compose_stamp(tinted, opacity=self._stamp_opacity, rotation=self._stamp_rotation)

        px_width, px_height = Image.open(io.BytesIO(final_png)).size
        aspect = px_height / px_width if px_width else 1.0
        width_pt = self._stamp_width_pt
        height_pt = width_pt * aspect
        rect = QRectF(
            click_point.x() - width_pt / 2.0,
            click_point.y() - height_pt / 2.0,
            width_pt,
            height_pt,
        )

        command = AddAnnotationCommand(
            document, page_index, "stamp", (rect, final_png), "", self._on_mutation
        )
        self._undo_stack.push(command)
        self._select_in_list(page_index, command.annotation_id)

    def _on_mutation(self) -> None:
        self._viewer.render_annotations()
        self._refresh_list()


class ComposeModeWidget(QWidget):
    """페이지 구성 모드 — 좌측 세로 리스트(폭 가변)만 담당하는 사이드 패널.

    PRD §3-3 골격(2026-09-08 베이크오프) + 뼈대 재검토 라운드4(2026-09-09, 사용자
    확인 후 서랍 방식으로 통일) — ⚠ §3-3이 원래 정했던 "메인 캔버스 확대 미리보기"
    (별도 QLabel 캔버스)는 라운드4로 폐기됐다. 캔버스는 AnnotateModeWidget과 같은
    원칙으로 항상 ReadModeWidget이 들고 있고, 이 위젯은 리스트만 그린다 — 행을
    클릭(포커스)하면 그 페이지로 공유 뷰어를 스크롤 이동시킨다(`viewer.go_to_page`,
    검색 결과 점프와 같은 경로).

    ReadModeWidget이 연 문서와 같은 PdfDocument 인스턴스를 공유한다(viewer 참조로
    접근) — 페이지 삽입/삭제/회전/순서변경은 그 인스턴스를 그 자리에서 바꾸는
    편집이라(디스크 저장은 M3 범위 밖, PRD §9), 두 모드가 같은 문서를 보려면 새로
    열지 않고 이 인스턴스를 그대로 공유해야 한다.

    썸네일은 뷰어(M1)와 같은 PdfDocument.render() 캐시를 그대로 쓴다 — PRD §9 M1 설계
    결정에 "M3 썸네일 캐시가 같은 LRUCache를 공유할 수 있다(강제 아님)"고 이미 적어뒀고,
    ensure_cache_capacity()가 "한 배치에 필요한 만큼 캐시를 키운다"는 걸 M1에서 이미
    검증해뒀으므로(같은-배치 자기축출 버그 수정) 여기서 새 캐시를 또 만들 이유가 없다.
    """

    THUMBNAIL_MAX_HEIGHT = 1200  # 아이콘 박스 높이 상한 — 가로만 폭에 맞춰 줄고 세로는 비율대로

    action_failed = Signal(str)  # 삽입 실패(암호/손상 PDF 등)·삭제 가드 등 — MainWindow가 상태바로 보여줌
    collapse_requested = Signal()  # 패널 헤더 안 접기 아이콘(§3-1 라운드11 베이크오프 B2)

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
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        header, self._header_collapse_button = _build_panel_header(
            "구성", self.collapse_requested.emit, self
        )
        layout.addWidget(header)

        self.page_list = PageListWidget(self)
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
        layout.addWidget(self.page_list)

        viewer.document_opened.connect(self._on_document_changed)
        viewer.document_changed.connect(self._on_document_changed)

    def refresh_icons(self, theme: Theme) -> None:
        """테마가 바뀔 때(MainWindow._apply_theme) 헤더 접기 아이콘을 새 색으로 다시
        그린다 — AnnotateModeWidget.refresh_icons()와 같은 이유(icons.py 모듈 docstring)."""
        self._header_collapse_button.setIcon(_panel_header_collapse_icon(theme))

    # ---- 목록 갱신 ----

    def _on_document_changed(self, _page_count: int) -> None:
        self._rebuild_page_list()

    def _rebuild_page_list(self) -> None:
        document = self._viewer.document
        self.page_list.blockSignals(True)
        self.page_list.clear()
        self.page_list.blockSignals(False)

        if document is None or document.page_count == 0:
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

    def _on_current_row_changed(self, row: int) -> None:
        # 행 클릭(포커스) = 공유 캔버스를 그 페이지로 스크롤 이동(라운드4 — 별도
        # 확대 미리보기 캔버스 대신, 검색 결과 점프와 같은 경로를 재사용).
        self._focused_index = max(row, 0)
        if row >= 0:
            self._viewer.go_to_page(row)

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        """리스트 폭이 가변(§3-3)이므로 폭에 비례해 썸네일 크기를 다시 잡는다 — 이전엔
        내부 QSplitter의 splitterMoved가 이 역할을 했지만, 미리보기 캔버스가 없어진
        지금은 이 패널 자체의 폭(리스트가 곧 이 위젯 전체 너비)이 그 신호를 대신한다."""
        super().resizeEvent(event)
        list_width = self.page_list.viewport().width()
        if list_width > 0:
            self.page_list.setIconSize(QSize(max(40, list_width - 16), self.THUMBNAIL_MAX_HEIGHT))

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
