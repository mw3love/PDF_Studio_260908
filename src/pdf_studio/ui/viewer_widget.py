from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView

from ..pdf.document import RENDER_SCALE_FACTOR, PdfDocument, PdfOpenError
from ..view_state import ViewState, ViewStateStore
from .layout import PageLayout, compute_page_layout, current_page_index, visible_page_range

PAGE_SPACING = 8.0  # pt 단위(zoom=1 기준)
VISIBLE_BUFFER_PAGES = 1  # 뷰포트 위아래로 미리 렌더해 둘 페이지 수

MIN_ZOOM = 0.25
MAX_ZOOM = 4.0
ZOOM_STEP = 1.25
FIT_WIDTH_MARGIN_PT = 16.0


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


class PdfViewerWidget(QGraphicsView):
    """읽기 모드의 실제 문서 뷰 — 연속 스크롤 + 뷰포트 근처만 렌더(가상화), 줌은 view 변환.

    기본 도구는 항상 손(팬) — PRD N7. 줌은 QGraphicsView.scale()로 처리하므로 페이지
    아이템은 재래스터화 없이 그대로 확대/축소된다(PdfDocument.render()는 페이지당 최초
    1회, 캐시가 없어질 때만 다시 호출됨).
    """

    zoom_changed = Signal(float)
    page_changed = Signal(int)
    document_opened = Signal(int)  # page_count
    open_failed = Signal(str)  # 에러 메시지

    def __init__(self, parent=None, view_state_store: ViewStateStore | None = None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        self._view_state_store = view_state_store or ViewStateStore()
        self._document: PdfDocument | None = None
        self._slots: list[_PageSlot] = []
        self._layouts: list[PageLayout] = []
        self._zoom = 1.0
        self._current_page = 0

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

        self.document_opened.emit(document.page_count)

    def close_document(self) -> None:
        if self._document is None:
            return
        self._save_state()
        self._document.close()
        self._document = None
        self._scene.clear()
        self._slots = []
        self._layouts = []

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
