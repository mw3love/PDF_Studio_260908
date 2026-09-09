from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap, QUndoStack
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QSlider,
    QSpinBox,
    QSplitter,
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
from .page_list_widget import PageListWidget
from .search_bar import SearchBar
from .viewer_widget import PdfViewerWidget

CORAL = "#da7756"  # 1차 추정치 — 실제 화면 확인 후 최종 확정 (PRD §3-1, design-system 로그 참조)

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
    # 표시 라벨만 "펜"/"사각형"으로 바꿈(사용자 피드백, 2026-09-09) — kind="ink"/"shape"
    # 내부 식별자는 PDF 표준 주석 타입 이름(Ink/Square)과 그대로 맞춰 안 건드림.
    ("ink", "펜", "annotate.tool.ink"),
    ("shape", "사각형", "annotate.tool.shape"),
    ("freetext", "텍스트 상자", "annotate.tool.freetext"),
    ("note", "메모", "annotate.tool.note"),
    ("stamp", "스탬프", "annotate.tool.stamp"),
]


class AnnotateModeWidget(QWidget):
    """주석 모드 — 좌측 사이드 패널(PRD §3-1 뼈대 재검토 라운드4, 2026-09-09, §4-7 F6, M4).

    ⚠ 2026-09-09 재검토 이전엔 이 위젯이 [도구줄+캔버스]를 통째로 담아 뷰어를
    reparent해 왔으나, 뼈대 재검토(레일 클릭 = 캔버스를 안 바꾸고 패널만 연다)로
    캔버스가 항상 ReadModeWidget 쪽에 고정되도록 바뀌면서 이 위젯은 순수 사이드
    패널(도구 그리드 + 색 스트립 + 스탬프 옵션 + 주석 목록)만 담당한다 — 뷰어를
    빌려오지 않고 참조(self._viewer)만 들고 있다가 도구 선택 시 `set_draw_tool()`을
    호출한다. MainWindow가 이 패널의 표시 여부를 토글하고(`set_active`), 캔버스
    자체는 언제나 ReadModeWidget이 들고 있다 — PdfDocument 인스턴스 공유는
    M3(ComposeModeWidget)와 같은 원칙."""

    action_failed = Signal(str)  # 스탬프를 안 고르고 찍으려 함 등 — MainWindow가 상태바로 보여줌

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

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        tools_header = QLabel("주석 도구", self)
        tools_header.setStyleSheet("font-weight: 600; color: #666f7d; font-size: 11px;")
        layout.addWidget(tools_header)
        layout.addWidget(self._build_tool_grid())
        layout.addWidget(self._build_color_strip())
        layout.addWidget(self._build_stamp_options())

        list_header = QLabel("주석 목록", self)
        list_header.setStyleSheet("font-weight: 600; color: #666f7d; font-size: 11px; margin-top: 8px;")
        layout.addWidget(list_header)

        self.panel = QListWidget(self)
        self.panel.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.panel.customContextMenuRequested.connect(self._on_panel_context_menu)
        self.panel.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self.panel, 1)

        viewer.document_opened.connect(lambda _c: self._refresh_list())
        viewer.document_changed.connect(lambda _c: self._refresh_list())
        viewer.annotation_gesture_completed.connect(self._on_gesture_completed)

        self._refresh_stamp_menu()

    def _build_tool_grid(self) -> QWidget:
        """도구 2열 그리드(PRD §3-1 뼈대 재검토 라운드4 확정 프리뷰의 `.tools` 레이아웃 —
        전엔 캔버스 위 가로 툴바였던 것을 패널 안 그리드로 옮김)."""
        grid_host = QWidget(self)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 4, 0, 4)
        grid.setSpacing(4)

        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        self._tool_buttons: dict[str | None, QToolButton] = {}
        for i, (tool_id, label, command_id) in enumerate(ANNOTATE_TOOLS):
            button = QToolButton(grid_host)
            button.setText(label)
            button.setCheckable(True)
            button.setMinimumHeight(30)
            # 위젯이 동작을 직접 박지 않고 레지스트리만 거친다 — mode rail과 같은 원칙.
            button.clicked.connect(lambda _checked, cid=command_id: self._registry.execute(cid))
            self._tool_group.addButton(button)
            self._tool_buttons[tool_id] = button
            grid.addWidget(button, i // 2, i % 2)
        self._tool_buttons[None].setChecked(True)
        return grid_host

    def _build_color_strip(self) -> QWidget:
        """밑줄·취소선·도형·잉크·스탬프가 공유하는 색 선택줄(M5) — 해당 도구가 선택된
        동안만 보인다(set_tool()이 토글). 새로 만들 다음 주석이 이 색을 쓴다 —
        기존 주석의 색은 바꾸지 않는다(생성 시점에 개별로 저장, document.py 참조)."""
        self._color_strip = QWidget(self)
        bar_layout = QHBoxLayout(self._color_strip)
        bar_layout.setContentsMargins(6, 0, 6, 6)
        bar_layout.setSpacing(4)

        self._color_group = QButtonGroup(self)
        self._color_group.setExclusive(True)
        for label, rgb in COLOR_SWATCHES:
            button = QToolButton(self._color_strip)
            button.setText(label)
            button.setCheckable(True)
            if rgb is not None:
                qc = QColor.fromRgbF(*rgb)
                button.setStyleSheet(f"QToolButton:checked {{ border: 2px solid {qc.name()}; }}")
            button.clicked.connect(lambda _checked, c=rgb: self._set_current_color(c))
            self._color_group.addButton(button)
            bar_layout.addWidget(button)
        bar_layout.addStretch(1)
        self._color_group.buttons()[0].setChecked(True)
        self._color_strip.hide()
        return self._color_strip

    def _build_stamp_options(self) -> QWidget:
        """스탬프 도구 전용 — 보관함 팝오버(+ 등록) · 회전 · 투명도 · 너비. 스탬프 도구가
        선택된 동안만 보인다(색은 위 공통 색 스트립과 같은 자리에서 같이 나온다)."""
        self._stamp_options = QWidget(self)
        bar_layout = QHBoxLayout(self._stamp_options)
        bar_layout.setContentsMargins(6, 0, 6, 6)
        bar_layout.setSpacing(6)

        self._stamp_button = QToolButton(self._stamp_options)
        self._stamp_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._stamp_menu = QMenu(self._stamp_button)
        self._stamp_button.setMenu(self._stamp_menu)
        bar_layout.addWidget(self._stamp_button)

        bar_layout.addWidget(QLabel("회전", self._stamp_options))
        self._rotation_button = QToolButton(self._stamp_options)
        self._rotation_button.setText("0°")
        self._rotation_button.clicked.connect(self._cycle_stamp_rotation)
        bar_layout.addWidget(self._rotation_button)

        bar_layout.addWidget(QLabel("투명도", self._stamp_options))
        self._opacity_slider = QSlider(Qt.Orientation.Horizontal, self._stamp_options)
        self._opacity_slider.setRange(10, 100)
        self._opacity_slider.setValue(100)
        self._opacity_slider.setFixedWidth(80)
        self._opacity_slider.valueChanged.connect(self._on_opacity_changed)
        bar_layout.addWidget(self._opacity_slider)

        bar_layout.addWidget(QLabel("너비(pt)", self._stamp_options))
        self._width_spin = QSpinBox(self._stamp_options)
        self._width_spin.setRange(20, 400)
        self._width_spin.setValue(int(self._stamp_width_pt))
        self._width_spin.valueChanged.connect(self._on_width_changed)
        bar_layout.addWidget(self._width_spin)

        bar_layout.addStretch(1)
        self._stamp_options.hide()
        return self._stamp_options

    # ---- 모드 전환(MainWindow가 호출) ----

    def set_active(self, active: bool) -> None:
        """주석 패널이 열리고/닫힐 때 MainWindow가 호출(뼈대 재검토 라운드4 — 캔버스는
        더 이상 안 옮긴다, ReadModeWidget이 항상 들고 있음). 열릴 때만 현재 선택된
        도구를 뷰어에 다시 걸고, 닫힐 때는 반드시 해제한다 — 안 그러면 도구가 켜진
        채(NoDrag) 다른 모드로 넘어가 팬이 안 먹는 상태가 된다(M4 이전 결정 그대로)."""
        if active:
            self._refresh_list()
            self._viewer.set_draw_tool(self._active_tool())
        else:
            self._viewer.set_draw_tool(None)

    def _active_tool(self) -> str | None:
        for tool_id, button in self._tool_buttons.items():
            if button.isChecked():
                return tool_id
        return None

    # ---- 도구 선택 ----

    def set_tool(self, tool: str | None) -> None:
        self._viewer.set_draw_tool(tool)
        button = self._tool_buttons.get(tool)
        if button is not None:
            button.setChecked(True)
        self._color_strip.setVisible(tool in COLOR_ADJUSTABLE_KINDS)
        self._stamp_options.setVisible(tool == "stamp")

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
            entry.color,
        )
        self._undo_stack.push(command)

    def _on_gesture_completed(self, kind: str, page_index: int, geometry: object) -> None:
        """캔버스 드래그/클릭 제스처가 끝났을 때(PdfViewerWidget.annotation_gesture_completed).
        freetext·메모는 내용을 먼저 물어본다 — 취소하면 아무것도 만들지 않는다. 스탬프는
        geometry가 클릭 위치(QPointF)뿐이라 여기서 배치 rect·최종 이미지를 완성한다."""
        document = self._viewer.document
        if document is None:
            return
        if kind == "stamp":
            self._place_stamp(document, page_index, geometry)  # type: ignore[arg-type]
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
        color = self._current_color if kind in COLOR_ADJUSTABLE_KINDS else None
        command = AddAnnotationCommand(
            document, page_index, kind, geometry, content, self._on_mutation, color
        )
        self._undo_stack.push(command)
        # PRD §4-7 미세규칙 — 새로 만든 주석 자동 선택.
        self._select_in_list(page_index, command.annotation_id)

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
