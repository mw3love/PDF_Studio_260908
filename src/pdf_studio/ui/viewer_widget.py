from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
)

from ..pdf.document import RENDER_SCALE_FACTOR, PdfDocument, PdfOpenError
from ..view_state import ViewState, ViewStateStore
from .layout import PageLayout, compute_page_layout, current_page_index, visible_page_range
from .theme import get_active_theme

PAGE_SPACING = 8.0  # pt 단위(zoom=1 기준)
VISIBLE_BUFFER_PAGES = 1  # 뷰포트 위아래로 미리 렌더해 둘 페이지 수

MIN_ZOOM = 0.25
MAX_ZOOM = 4.0
ZOOM_STEP = 1.25
FIT_WIDTH_MARGIN_PT = 16.0

SEARCH_HIGHLIGHT_COLOR = QColor(255, 235, 59, 110)
SEARCH_CURRENT_COLOR = QColor(255, 111, 0, 170)
SEARCH_MARGIN_PT = 40.0  # 현재 결과로 스크롤할 때 뷰포트 가장자리에 남길 여백

# 주석 오버레이 스타일(채우기, 테두리) — kind는 PdfDocument.ANNOTATION_TYPE_TO_KIND의 값,
# None은 이 앱이 만들지 않은 타입(다른 뷰어의 기존 주석)에 쓰는 대체 스타일.
ANNOTATION_OVERLAY_STYLE: dict[str | None, tuple[QColor | None, QColor | None]] = {
    "highlight": (QColor(255, 235, 77, 110), None),
    "underline": (None, QColor(38, 102, 242)),
    "strikeout": (None, QColor(230, 51, 51)),
    "shape": (None, QColor(217, 120, 87)),
    "freetext": (QColor(255, 255, 255, 200), QColor(140, 140, 140)),
    "ink": (None, QColor(20, 20, 20)),
    "note": (QColor(255, 214, 89, 200), QColor(184, 138, 0)),
    "arrow": (None, QColor(20, 20, 20)),
    None: (QColor(190, 190, 190, 90), QColor(140, 140, 140)),
}

# 캔버스 위에서 새 주석을 그리는 동안 보여주는 임시 미리보기 스타일 — 크롬 강조색을
# 여기서만 예외적으로 씀(확정된 주석 색과 헷갈리지 않게 "지금 그리는 중" 신호로만 쓰기
# 때문). 테마가 바뀌면 강조색도 바뀌어야 하므로 상수가 아니라 호출 시점에 활성 테마를
# 읽는 함수로 둔다(라운드6, theme.py).
def _draw_preview_pen() -> QPen:
    return QPen(QColor(get_active_theme().accent), 1, Qt.PenStyle.DashLine)


def _draw_preview_brush() -> QBrush:
    color = QColor(get_active_theme().accent)
    color.setAlpha(60)
    return QBrush(color)


MIN_DRAG_SIZE_PT = 3.0  # 이보다 작은 드래그는 실수 클릭으로 보고 버린다
SELECT_CLICK_TOLERANCE_PX = 4  # "선택" 도구 — 이보다 적게 움직이면 팬이 아니라 클릭으로 판정(뷰 좌표 px)
HIT_TEST_MARGIN_PT = 4.0  # 캔버스 클릭으로 주석을 찾을 때 얇은 도형(밑줄·화살표 등)에 주는 여유


def _arrow_path(head: QPointF, tail: QPointF) -> QPainterPath:
    """head(화살촉 고정점) → tail(꼬리) 선 + head 쪽 화살촉(열린 V자)을 그리는 경로.
    fitz의 PDF_ANNOT_LE_OPEN_ARROW와 같은 모양(§4-7 상호작용 재검토, 화살표 신규)."""
    path = QPainterPath(tail)
    path.lineTo(head)
    dx, dy = head.x() - tail.x(), head.y() - tail.y()
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return path
    angle = math.atan2(dy, dx)
    head_len = 10.0
    head_angle = math.radians(25)
    for sign in (-1, 1):
        wing_angle = angle + math.pi - sign * head_angle
        wx = head.x() + head_len * math.cos(wing_angle)
        wy = head.y() + head_len * math.sin(wing_angle)
        path.moveTo(head)
        path.lineTo(wx, wy)
    return path


class _PageSlot:
    """페이지 하나의 화면 아이템 묶음(배경 + 픽스맵) + 레이아웃 좌표."""

    def __init__(self, layout: PageLayout, scene: QGraphicsScene, x_offset: float):
        self.layout = layout
        self.background = QGraphicsRectItem(0, 0, layout.width, layout.height)
        self.background.setBrush(QBrush(QColor("#ffffff")))
        self.background.setPen(QPen(QColor("#c8c8c8")))
        self.background.setPos(x_offset, layout.top)
        scene.addItem(self.background)

        self.pixmap_item = QGraphicsPixmapItem(self.background)
        self.pixmap_item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.pixmap_item.setScale(1.0 / RENDER_SCALE_FACTOR)

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self.pixmap_item.setPixmap(pixmap or QPixmap())


class _InlineTextItem(QGraphicsTextItem):
    """텍스트상자(freetext) 클릭-즉시 인라인 편집용(§4-7 상호작용 재검토 — "메모"는
    툴바에서 뺐지만 "문서 위에 바로 쓰는 텍스트"는 필요하다는 사용자 확정). 클릭한
    자리에 자동확장 편집 상자로 뜨고, 포커스를 잃으면 커밋·Escape면 취소한다.

    QGraphicsItem은 QObject가 아니라 시그널을 못 내므로 콜백 함수로 대신한다."""

    def __init__(self, parent, commit_cb, cancel_cb):
        super().__init__(parent)
        self._commit_cb = commit_cb
        self._cancel_cb = cancel_cb
        self._done = False

    def focusOutEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        super().focusOutEvent(event)
        self._finish()

    def keyPressEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        if event.key() == Qt.Key.Key_Escape:
            if not self._done:
                self._done = True
                self._cancel_cb()
            return
        super().keyPressEvent(event)

    def _finish(self) -> None:
        if self._done:
            return
        self._done = True
        self._commit_cb(self.toPlainText())


class PdfViewerWidget(QGraphicsView):
    """읽기 모드의 실제 문서 뷰 — 연속 스크롤 + 뷰포트 근처만 렌더(가상화), 줌은 view 변환.

    기본 도구는 항상 손(팬) — PRD N7. 줌은 QGraphicsView.scale()로 처리하므로 페이지
    아이템은 재래스터화 없이 그대로 확대/축소된다(PdfDocument.render()는 페이지당 최초
    1회, 캐시가 없어질 때만 다시 호출됨).
    """

    zoom_changed = Signal(float)
    page_changed = Signal(int)
    document_opened = Signal(int)  # page_count
    document_changed = Signal(int)  # page_count — 같은 문서가 구조 변경(M3 삽입/삭제/이동/회전)된 뒤
    open_failed = Signal(str)  # 에러 메시지
    search_changed = Signal(int, int)  # (현재 결과 번호(1-based, 없으면 0), 전체 결과 수)
    save_failed = Signal(str)  # 에러 메시지(M4)
    # 주석 도구(M4)로 그리기 제스처가 끝났을 때: (kind, page_index, geometry).
    # geometry 타입은 kind에 따라 다르다 — PdfDocument.add_annotation() 문서 참조.
    annotation_gesture_completed = Signal(str, int, object)
    # "선택" 도구(draw_tool=None)로 캔버스를 (드래그 아니고) 클릭했을 때: (page_index,
    # local_pos) — §4-7 상호작용 재검토(클릭=선택, Del=삭제)의 캔버스 쪽 진입점.
    # AnnotateModeWidget이 이 지점과 겹치는 주석을 찾아 목록 패널 선택 상태로 반영한다.
    annotation_clicked = Signal(int, QPointF)

    def __init__(self, parent=None, view_state_store: ViewStateStore | None = None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        # 캔버스 배경(페이지 사이 여백)은 QSS가 아니라 setBackgroundBrush로 직접 칠한다 —
        # QGraphicsView의 viewport는 전역 스타일시트의 QWidget 계열 선택자를 항상 따르지
        # 않아(theme.build_stylesheet가 QWidget을 통째로 건드리지 않는 이유이기도 함),
        # 테마 전환 시 MainWindow가 apply_canvas_theme()을 직접 불러 갱신한다.
        self.apply_canvas_theme(get_active_theme().panel)

        self._view_state_store = view_state_store or ViewStateStore()
        self._document: PdfDocument | None = None
        self._slots: list[_PageSlot] = []
        self._layouts: list[PageLayout] = []
        self._zoom = 1.0
        self._current_page = 0

        self._search_results: list[tuple[int, QRectF | None]] = []
        self._highlight_items: list[QGraphicsRectItem | None] = []
        self._current_match_index = -1

        self._annotation_items: list[QGraphicsRectItem | QGraphicsPathItem | QGraphicsTextItem] = []
        self._draw_tool: str | None = None
        self._drag_page_index: int | None = None
        self._drag_start: QPointF | None = None
        self._drag_preview_item: QGraphicsRectItem | QGraphicsPathItem | None = None
        self._ink_points: list[QPointF] = []
        # "선택" 도구(draw_tool=None) 클릭 판정용 — 드래그(팬)와 구분해야 하므로 press
        # 시점의 뷰 좌표를 기억해뒀다가 release에서 이동 거리를 잰다.
        self._select_press_pos = None
        self._selection_item: QGraphicsRectItem | None = None
        self._inline_edit_item: _InlineTextItem | None = None

        self.verticalScrollBar().valueChanged.connect(self._update_visible_pages)
        self.horizontalScrollBar().valueChanged.connect(self._update_visible_pages)

    # ---- 문서 열기/닫기 ----

    def open_document(self, path: Path) -> None:
        self.close_document()
        try:
            document = PdfDocument(Path(path))
        except PdfOpenError as exc:
            self.open_failed.emit(str(exc))
            return
        document.set_evict_callback(self._on_page_evicted)
        self._document = document

        sizes = [document.page_size_pt(i) for i in range(document.page_count)]
        self._layouts, total_height, max_width = compute_page_layout(sizes, PAGE_SPACING)

        self._scene.clear()
        self._slots = []
        self._selection_item = None  # scene.clear()가 이전 선택 표시 아이템도 지웠다
        for layout in self._layouts:
            x_offset = (max_width - layout.width) / 2.0
            self._slots.append(_PageSlot(layout, self._scene, x_offset))
        self._scene.setSceneRect(0, 0, max_width, max(total_height, 1.0))

        saved = self._view_state_store.load(document.path)
        self.set_zoom(saved.zoom if saved else 1.0)
        if saved and 0 <= saved.page_index < document.page_count:
            self.go_to_page(saved.page_index)
        else:
            self._update_visible_pages()

        self.render_annotations()
        self.document_opened.emit(document.page_count)

    @property
    def document(self) -> PdfDocument | None:
        """M3 페이지 구성 모드가 같은 문서 인스턴스(메모리상 편집 상태 포함)를 공유해 읽는 자리."""
        return self._document

    def reload_after_mutation(self) -> None:
        """구조 변경(삽입/삭제/순서변경/회전) 후 레이아웃을 문서 현재 상태로 다시 계산한다.

        open_document와 달리 파일을 다시 읽지 않는다 — PdfDocument는 이미 메모리에서
        변경된 상태이고(아직 디스크에 저장 안 됨), 여기서 하는 일은 그 상태를 화면
        레이아웃(_layouts/_slots)에 반영하는 것뿐이다. 검색 결과의 페이지 인덱스는
        구조 변경으로 더 이상 유효하지 않으므로 항상 닫는다."""
        if self._document is None:
            return
        self.clear_search()
        self.clear_annotation_overlays()
        sizes = [self._document.page_size_pt(i) for i in range(self._document.page_count)]
        self._layouts, total_height, max_width = compute_page_layout(sizes, PAGE_SPACING)

        self._scene.clear()
        self._slots = []
        self._selection_item = None  # scene.clear()가 이전 선택 표시 아이템도 지웠다
        for layout in self._layouts:
            x_offset = (max_width - layout.width) / 2.0
            self._slots.append(_PageSlot(layout, self._scene, x_offset))
        self._scene.setSceneRect(0, 0, max_width, max(total_height, 1.0))

        self._current_page = max(0, min(self._current_page, self._document.page_count - 1))
        self.go_to_page(self._current_page)
        self.render_annotations()
        self.document_changed.emit(self._document.page_count)

    def close_document(self) -> None:
        if self._document is None:
            return
        self.clear_search()
        self.clear_annotation_overlays()
        self._save_state()
        self._document.close()
        self._document = None
        self._scene.clear()
        self._slots = []
        self._layouts = []
        self._selection_item = None  # scene.clear()가 이전 선택 표시 아이템도 지웠다

    def _save_state(self) -> None:
        if self._document is None:
            return
        state = ViewState(zoom=self._zoom, page_index=self._current_page)
        self._view_state_store.save(self._document.path, state)

    # ---- 줌 ----

    def set_zoom(self, factor: float) -> None:
        factor = max(MIN_ZOOM, min(MAX_ZOOM, factor))
        self._zoom = factor
        self.resetTransform()
        self.scale(factor, factor)
        self.zoom_changed.emit(self._zoom)
        self._update_visible_pages()

    def apply_canvas_theme(self, panel_hex: str) -> None:
        """캔버스 배경(페이지 사이 여백)을 테마의 panel 색으로 칠한다 — PDF 페이지(용지)
        자체는 `_PageSlot.background`가 항상 흰색으로 그리므로(document.py 무관, M2 결정)
        이 메서드가 건드리는 건 그 바깥 여백뿐이다."""
        self.setBackgroundBrush(QBrush(QColor(panel_hex)))

    def zoom_in(self) -> None:
        self.set_zoom(self._zoom * ZOOM_STEP)

    def zoom_out(self) -> None:
        self.set_zoom(self._zoom / ZOOM_STEP)

    def zoom_reset(self) -> None:
        self.set_zoom(1.0)

    def fit_width(self) -> None:
        if not self._layouts:
            return
        max_width = max(layout.width for layout in self._layouts)
        viewport_width = self.viewport().width() - FIT_WIDTH_MARGIN_PT
        if max_width <= 0 or viewport_width <= 0:
            return
        self.set_zoom(viewport_width / max_width)

    # ---- 페이지 이동 ----

    def go_to_page(self, index: int) -> None:
        if not self._layouts:
            return
        index = max(0, min(index, len(self._layouts) - 1))
        target = self._layouts[index]
        self.verticalScrollBar().setValue(int(target.top * self._zoom))
        self._update_visible_pages()

    def next_page(self) -> None:
        self.go_to_page(self._current_page + 1)

    def previous_page(self) -> None:
        self.go_to_page(self._current_page - 1)

    @property
    def current_page(self) -> int:
        return self._current_page

    @property
    def zoom(self) -> float:
        return self._zoom

    @property
    def page_count(self) -> int:
        return self._document.page_count if self._document else 0

    # ---- 검색 (PRD §4-5 F4 — 텍스트 PDF는 정확한 bbox, 스캔본은 M6a OCR 페이지 단위 매치) ----

    def search(self, query: str) -> int:
        """문서 전체에서 query를 찾아 하이라이트하고 첫 결과로 이동. 결과 수를 반환.

        하이라이트는 페이지 배경(_PageSlot.background)의 자식 아이템이라 해당 페이지가
        아직 래스터화(렌더)되지 않았어도 그릴 수 있다 — 실제 픽스맵은 첫 결과로 스크롤할
        때 기존 가상화 경로(_update_visible_pages)를 그대로 타고 렌더된다.

        M6a부터 결과의 bbox가 None일 수 있다(스캔본 OCR 매치 — §4-5 "M6a: 하이라이트
        없음") — 그런 결과는 하이라이트 아이템을 만들지 않고 리스트에 None을 채워
        인덱스를 맞춘다(_select_match가 그 자리를 건너뛴다)."""
        self.clear_search()
        if self._document is None or not query:
            return 0
        self._search_results = self._document.search_document(query)
        for page_index, rect in self._search_results:
            if rect is None:
                self._highlight_items.append(None)
                continue
            item = QGraphicsRectItem(rect, self._slots[page_index].background)
            item.setBrush(QBrush(SEARCH_HIGHLIGHT_COLOR))
            item.setPen(QPen(Qt.PenStyle.NoPen))
            item.setZValue(1.0)
            self._highlight_items.append(item)
        if self._search_results:
            self._select_match(0)
        return len(self._search_results)

    def clear_search(self) -> None:
        """검색 상태 초기화 — 쿼리가 비거나 결과가 0건인 경우도 포함해 항상
        search_changed(0, 0)을 발화한다. self-review에서 발견: search()가 빈 쿼리로
        조기 반환할 때 이 신호가 안 나가 SearchBar 상태 라벨이 이전 검색 결과 수
        (예: "1/4")로 남아 있는 채 next/prev가 조용히 아무 것도 안 하는 상태가 됐었다."""
        for item in self._highlight_items:
            if item is not None and item.scene() is not None:
                self._scene.removeItem(item)
        self._highlight_items = []
        self._search_results = []
        self._current_match_index = -1
        self.search_changed.emit(0, 0)

    def next_match(self) -> None:
        if self._search_results:
            self._select_match(self._current_match_index + 1)

    def previous_match(self) -> None:
        if self._search_results:
            self._select_match(self._current_match_index - 1)

    def _select_match(self, index: int) -> None:
        index = index % len(self._search_results)
        if 0 <= self._current_match_index < len(self._highlight_items):
            previous_item = self._highlight_items[self._current_match_index]
            if previous_item is not None:
                previous_item.setBrush(QBrush(SEARCH_HIGHLIGHT_COLOR))
        self._current_match_index = index
        item = self._highlight_items[index]
        if item is not None:
            item.setBrush(QBrush(SEARCH_CURRENT_COLOR))

        page_index, rect = self._search_results[index]
        if rect is not None:
            self.reveal_rect(page_index, rect)
        else:
            self.go_to_page(page_index)  # M6a OCR 매치 — bbox가 없어 페이지 단위로만 이동
        self.search_changed.emit(index + 1, len(self._search_results))

    def reveal_rect(self, page_index: int, rect: QRectF) -> None:
        """page_index의 페이지-로컬 pt rect가 보이게 스크롤한다 — 주석 목록 패널의
        점프(M4)와 검색 결과 이동(M2)이 공유하는 좌표 변환."""
        if not (0 <= page_index < len(self._slots)):
            return
        origin = self._slots[page_index].background.pos()
        scene_rect = rect.translated(origin.x(), origin.y())
        self.ensureVisible(scene_rect, SEARCH_MARGIN_PT, SEARCH_MARGIN_PT)

    # ---- 저장 (M4, PRD §9 완료 기준: "저장·재열람 일치") ----

    def save_document(self) -> bool:
        if self._document is None:
            return False
        try:
            self._document.save()
        except Exception as exc:  # 디스크 가득/권한 등 — 사용자에게 그대로 보여줄 메시지
            self.save_failed.emit(f"저장 실패: {exc}")
            return False
        return True

    def save_document_as(self, path: Path) -> bool:
        if self._document is None:
            return False
        try:
            self._document.save_as(Path(path))
        except Exception as exc:
            self.save_failed.emit(f"다른 이름으로 저장 실패: {exc}")
            return False
        # save_as는 내부적으로 fitz 문서를 새로 열어 렌더 캐시를 비운다 — 화면에 그 상태를
        # 반영해야 한다(M3 reload_after_mutation과 같은 이유, 뷰 위치·줌은 그대로 유지).
        self.reload_after_mutation()
        return True

    # ---- 주석 (M4, PRD §4-7 F6) ----
    #
    # 오버레이는 검색 하이라이트(위)와 같은 자리(_PageSlot.background의 자식)에 그린다 —
    # 페이지가 아직 래스터화되지 않았어도 그릴 수 있고, 픽스맵 스케일과 무관하다(M2 설계
    # 결정 그대로 재사용). PdfDocument.render()가 annots=False로 래스터화하므로(M4) 픽스맵
    # 쪽에는 주석이 안 구워져 있어 이중 렌더 걱정 없이 이 오버레이가 유일한 표시 경로다.

    def render_annotations(self) -> None:
        """document.iter_all_annotation_rects()를 화면에 그대로 그린다 — 이 앱이 만든 것
        (list_annotations()의 7종)뿐 아니라 인식 못 하는 타입도 회색으로나마 그려서,
        "이미 있던 주석이 열자마자 안 보임" 회귀를 막는다(document.py 설계 메모 참조).
        잉크는 사각형이 아니라 실제 스트로크 경로로 그린다 — 그렇지 않으면 손글씨가
        모두 네모 테두리로 뭉개진다."""
        self.clear_annotation_overlays()
        if self._document is None:
            return
        for page_index, rect, kind, strokes, color, content in self._document.iter_all_annotation_rects():
            if not (0 <= page_index < len(self._slots)):
                continue
            fill, stroke = ANNOTATION_OVERLAY_STYLE.get(kind, ANNOTATION_OVERLAY_STYLE[None])
            if color is not None:
                # 이 주석이 실제로 저장한 색(M5 공통 색 스트립) — 고정 스타일보다 우선한다,
                # 안 그러면 "파란 밑줄을 골랐는데 화면엔 항상 같은 색으로 보임" 불일치가 난다.
                stroke = QColor.fromRgbF(color[0], color[1], color[2])
            background = self._slots[page_index].background
            item: QGraphicsRectItem | QGraphicsPathItem
            if kind == "arrow" and strokes:
                (hx, hy), (tx, ty) = strokes[0]
                path = _arrow_path(QPointF(hx, hy), QPointF(tx, ty))
                item = QGraphicsPathItem(path, background)
                item.setPen(QPen(stroke, 2) if stroke is not None else QPen(Qt.PenStyle.NoPen))
            elif strokes:
                path = QPainterPath()
                for stroke_points in strokes:
                    if not stroke_points:
                        continue
                    path.moveTo(*stroke_points[0])
                    for x, y in stroke_points[1:]:
                        path.lineTo(x, y)
                item = QGraphicsPathItem(path, background)
                item.setPen(QPen(stroke, 2) if stroke is not None else QPen(Qt.PenStyle.NoPen))
            else:
                item = QGraphicsRectItem(rect, background)
                item.setBrush(QBrush(fill) if fill is not None else QBrush(Qt.BrushStyle.NoBrush))
                item.setPen(QPen(stroke, 2) if stroke is not None else QPen(Qt.PenStyle.NoPen))
            item.setZValue(0.5)  # 검색 하이라이트(1.0)보다는 아래, 픽스맵보다는 위
            self._annotation_items.append(item)
            if kind == "freetext" and content:
                # §4-7 재검토(인라인 편집)로 추가 — 이전엔 박스만 그리고 실제 글자는
                # 캔버스에 전혀 안 보였다(문서 참조: iter_all_annotation_rects의 content).
                text_item = QGraphicsTextItem(content, background)
                text_item.setDefaultTextColor(QColor(30, 30, 30))
                text_item.setFont(QFont("", 12))
                text_item.setPos(rect.topLeft())
                text_item.setTextWidth(max(rect.width(), 10.0))
                text_item.setZValue(0.6)
                self._annotation_items.append(text_item)

    def clear_annotation_overlays(self) -> None:
        for item in self._annotation_items:
            if item.scene() is not None:
                self._scene.removeItem(item)
        self._annotation_items = []

    def is_editing_text(self) -> bool:
        """텍스트상자 인라인 편집이 진행 중인가 — Del 단축키가 QGraphicsTextItem 안에서
        글자를 지우는 대신 엉뚱한 주석을 삭제하지 않도록 AnnotateModeWidget.
        has_selected_annotation()이 이걸로 삭제 커맨드를 잠근다(전역 QShortcut은 위젯
        포커스 체인과 무관하게 발화하므로 Qt 기본 메커니즘만으론 못 막는다)."""
        return self._inline_edit_item is not None

    def set_selection_indicator(self, page_index: int | None, rect: QRectF | None) -> None:
        """"선택" 도구로 고른 주석 표시(§4-7 상호작용 재검토 — 클릭=선택, Del=삭제).
        AnnotateModeWidget이 목록 패널의 currentItemChanged에 맞춰 호출한다 — 캔버스
        클릭·목록 클릭 어느 쪽으로 선택해도 이 하나의 경로로 표시가 갱신된다."""
        if self._selection_item is not None and self._selection_item.scene() is not None:
            self._scene.removeItem(self._selection_item)
        self._selection_item = None
        if page_index is None or rect is None or not (0 <= page_index < len(self._slots)):
            return
        background = self._slots[page_index].background
        margin = 3.0
        item = QGraphicsRectItem(rect.adjusted(-margin, -margin, margin, margin), background)
        item.setPen(QPen(QColor(get_active_theme().accent), 2, Qt.PenStyle.DashLine))
        item.setBrush(QBrush(Qt.BrushStyle.NoBrush))
        item.setZValue(1.5)  # 검색 하이라이트(1.0)·주석 오버레이(0.5)보다 위 — 항상 보여야 함
        self._selection_item = item

    def begin_inline_freetext(self, page_index: int, point: QPointF, on_commit, on_cancel) -> None:
        """텍스트상자(freetext) 클릭-즉시 인라인 편집 시작(§4-7 재검토) — point(페이지-
        로컬 pt)에 자동확장 편집 상자를 띄운다. 포커스를 잃으면 on_commit(text, rect)를,
        Escape면 on_cancel()을 부른다 — rect는 편집 종료 시점 실제 텍스트 크기로 만든
        QRectF(페이지-로컬 pt, point가 좌상단)로, 호출자가 그대로 PDF 주석 생성에 쓴다."""
        if not (0 <= page_index < len(self._slots)):
            return
        background = self._slots[page_index].background

        def _finish(text: str, cancelled: bool) -> None:
            item = self._inline_edit_item
            self._inline_edit_item = None
            width = max(item.boundingRect().width(), 10.0) if item is not None else 10.0
            height = max(item.boundingRect().height(), 10.0) if item is not None else 10.0
            if item is not None and item.scene() is not None:
                self._scene.removeItem(item)
            if cancelled:
                on_cancel()
            else:
                on_commit(text, QRectF(point.x(), point.y(), width, height))

        item = _InlineTextItem(
            background, lambda text: _finish(text, False), lambda: _finish("", True)
        )
        item.setDefaultTextColor(QColor(30, 30, 30))
        item.setFont(QFont("", 12))
        item.setPos(point)
        item.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction)
        self._inline_edit_item = item
        item.setFocus(Qt.FocusReason.MouseFocusReason)

    def set_draw_tool(self, tool: str | None) -> None:
        """None = 선택/팬(기본, PRD N7). 그 외에는 캔버스 드래그를 팬 대신 해당 주석
        그리기 제스처로 가로챈다 — 그래서 드로잉 중엔 ScrollHandDrag를 꺼야 한다."""
        self._draw_tool = tool
        self._cancel_drag()
        self.setDragMode(
            QGraphicsView.DragMode.NoDrag if tool else QGraphicsView.DragMode.ScrollHandDrag
        )

    def _page_at_scene_pos(self, scene_pos: QPointF) -> tuple[int, QPointF] | None:
        for index, slot in enumerate(self._slots):
            rect = slot.background.sceneBoundingRect()
            if rect.contains(scene_pos):
                origin = slot.background.pos()
                return index, QPointF(scene_pos.x() - origin.x(), scene_pos.y() - origin.y())
        return None

    def _cancel_drag(self) -> None:
        if self._drag_preview_item is not None and self._drag_preview_item.scene() is not None:
            self._scene.removeItem(self._drag_preview_item)
        self._drag_preview_item = None
        self._drag_page_index = None
        self._drag_start = None
        self._ink_points = []

    def mousePressEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        if self._draw_tool is None:
            # "선택" 도구 — 팬(ScrollHandDrag)은 Qt 기본 처리에 맡기고, release에서
            # 이동거리가 작으면 클릭으로 보고 annotation_clicked를 낸다(§4-7 재검토).
            self._select_press_pos = event.pos()
            super().mousePressEvent(event)
            return
        if self._document is None:
            super().mousePressEvent(event)
            return
        hit = self._page_at_scene_pos(self.mapToScene(event.pos()))
        if hit is None:
            return
        page_index, local_pos = hit
        if self._draw_tool in ("note", "stamp", "freetext"):
            # 드래그 없이 클릭 한 번으로 배치 — note/stamp는 PRD §4-4 F3 "클릭 후 페이지에
            # 배치"(크기는 AnnotateModeWidget이 기억해 둔 마지막 배치 크기), freetext는
            # §4-7 재검토로 클릭한 자리에 자동확장 인라인 편집 상자가 뜬다(사용자 확정 —
            # 드래그로 박스 크기를 먼저 정하지 않음). geometry는 셋 다 클릭 지점(QPointF) —
            # AnnotateModeWidget._on_gesture_completed가 freetext는 begin_inline_freetext로
            # 분기한다.
            self.annotation_gesture_completed.emit(self._draw_tool, page_index, local_pos)
            return
        self._drag_page_index = page_index
        self._drag_start = local_pos
        background = self._slots[page_index].background
        if self._draw_tool == "ink":
            self._ink_points = [local_pos]
            path_item = QGraphicsPathItem(background)
            path_item.setPen(_draw_preview_pen())
            self._drag_preview_item = path_item
        elif self._draw_tool == "arrow":
            # 머리(화살촉)는 클릭 지점에 고정 — 드래그로 꼬리(길이)만 정한다(§4-7 재검토).
            path_item = QGraphicsPathItem(background)
            path_item.setPen(_draw_preview_pen())
            self._drag_preview_item = path_item
        else:
            rect_item = QGraphicsRectItem(QRectF(local_pos, local_pos), background)
            rect_item.setPen(_draw_preview_pen())
            rect_item.setBrush(_draw_preview_brush())
            self._drag_preview_item = rect_item

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        if self._drag_page_index is None:
            super().mouseMoveEvent(event)
            return
        background = self._slots[self._drag_page_index].background
        origin = background.pos()
        scene_pos = self.mapToScene(event.pos())
        local_pos = QPointF(scene_pos.x() - origin.x(), scene_pos.y() - origin.y())
        if self._draw_tool == "ink":
            self._ink_points.append(local_pos)
            path = QPainterPath(self._ink_points[0])
            for point in self._ink_points[1:]:
                path.lineTo(point)
            self._drag_preview_item.setPath(path)
        elif self._draw_tool == "arrow":
            self._drag_preview_item.setPath(_arrow_path(self._drag_start, local_pos))
        else:
            self._drag_preview_item.setRect(QRectF(self._drag_start, local_pos).normalized())

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        if self._draw_tool is None:
            super().mouseReleaseEvent(event)
            press_pos = self._select_press_pos
            self._select_press_pos = None
            if press_pos is not None and (event.pos() - press_pos).manhattanLength() <= SELECT_CLICK_TOLERANCE_PX:
                hit = self._page_at_scene_pos(self.mapToScene(event.pos()))
                if hit is not None:
                    page_index, local_pos = hit
                    self.annotation_clicked.emit(page_index, local_pos)
            return
        if self._drag_page_index is None:
            super().mouseReleaseEvent(event)
            return
        page_index = self._drag_page_index
        tool = self._draw_tool
        if self._draw_tool == "ink":
            points = list(self._ink_points)
            self._cancel_drag()
            if len(points) >= 2:
                self.annotation_gesture_completed.emit("ink", page_index, [points])
        elif self._draw_tool == "arrow":
            head = self._drag_start
            background = self._slots[page_index].background
            origin = background.pos()
            scene_pos = self.mapToScene(event.pos())
            tail = QPointF(scene_pos.x() - origin.x(), scene_pos.y() - origin.y())
            self._cancel_drag()
            length = (tail - head).manhattanLength()
            if length >= MIN_DRAG_SIZE_PT:
                self.annotation_gesture_completed.emit("arrow", page_index, (head, tail))
        else:
            background = self._slots[page_index].background
            origin = background.pos()
            scene_pos = self.mapToScene(event.pos())
            local_pos = QPointF(scene_pos.x() - origin.x(), scene_pos.y() - origin.y())
            rect = QRectF(self._drag_start, local_pos).normalized()
            self._cancel_drag()
            if rect.width() >= MIN_DRAG_SIZE_PT and rect.height() >= MIN_DRAG_SIZE_PT:
                self.annotation_gesture_completed.emit(tool, page_index, rect)

    # ---- 가상화: 뷰포트 근처만 렌더 ----

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        super().resizeEvent(event)
        self._update_visible_pages()

    def _update_visible_pages(self) -> None:
        if self._document is None or not self._layouts:
            return
        # mapToScene은 현재 뷰 변환(줌)을 이미 반영해 순수 scene(pt, zoom=1 기준) 좌표를
        # 돌려준다 — 여기서 다시 zoom으로 나누면 이중 보정이 되어 페이지 판정이 어긋난다
        # (실측: go_to_page(42) 후 current_page가 24로 나오는 버그를 이렇게 잡음).
        visible_rect: QRectF = self.mapToScene(self.viewport().rect()).boundingRect()
        visible_top = visible_rect.top()
        visible_bottom = visible_rect.bottom()

        first, last = visible_page_range(
            self._layouts, visible_top, visible_bottom, VISIBLE_BUFFER_PAGES
        )
        # 캐시 상한(기본 24)보다 한 배치에 동시에 필요한 페이지 수가 많으면(작은 페이지
        # PDF를 큰 화면에서 저배율로 볼 때) 이 루프 안에서 방금 렌더한 페이지가 같은
        # 루프의 나중 렌더에 LRU로 밀려 빈 화면이 된다 — self-review에서 발견. 배치 전체가
        # 들어갈 만큼만 상한을 키워 같은-배치 자기축출을 막는다.
        needed = last - first + 1
        self._document.ensure_cache_capacity(needed)
        for index in range(first, last + 1):
            pixmap = self._document.render(index)
            self._slots[index].set_pixmap(pixmap)

        new_page = current_page_index(self._layouts, visible_top)
        if new_page != self._current_page:
            self._current_page = new_page
            self.page_changed.emit(new_page)

    def _on_page_evicted(self, index: int, _pixmap: QPixmap) -> None:
        if 0 <= index < len(self._slots):
            self._slots[index].set_pixmap(None)

    # ---- 줌 단축 조작(Ctrl+휠) ----

    def wheelEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta > 0:
                self.zoom_in()
            elif delta < 0:
                self.zoom_out()
            event.accept()
            return
        super().wheelEvent(event)
