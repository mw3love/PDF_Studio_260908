from __future__ import annotations

from pathlib import Path

import fitz
from PySide6.QtCore import QRectF, QSizeF
from PySide6.QtGui import QImage, QPixmap

from .render_cache import LRUCache

# 페이지는 이 배율(72dpi 기준 2배 = 144dpi)로 한 번만 래스터화하고, 줌은 QGraphicsItem
# 변환(setScale)으로 처리한다 — 줌마다 재래스터화하면 캐시가 있어도 60fps가 안 나온다
# (PRD §5 N6). 200% 안팎까지는 이 고정 해상도로 충분히 선명하고, 그 이상은 Qt의
# SmoothTransformation이 보간한다.
RENDER_SCALE_FACTOR = 2.0

# 페이지 렌더 캐시 상한(개수). 100쪽 문서를 무제한 캐시하면 메모리 상한이 없어지므로
# "설계 전제"(PRD)에 맞춰 처음부터 상한을 둔다. 구체 수치는 추정치 — 화면에 동시에
# 보이는 페이지 수(보통 2~3장) 대비 여유 있게 잡음.
DEFAULT_CACHE_SIZE = 24


class PdfOpenError(Exception):
    """손상·PDF 아님·암호 보호 등으로 열 수 없을 때 — fitz의 다양한 예외를 감싸 호출자가
    한 타입으로 잡을 수 있게 한다(self-review에서 발견: 이전엔 무가드로 전파돼 이전 문서를
    닫은 뒤 실패하면 뷰어가 빈 화면인 채로 멈췄음)."""


class PdfDocument:
    """fitz 문서 래퍼. 페이지 크기 조회와 캐시된 픽스맵 렌더를 제공한다."""

    def __init__(self, path: Path, cache_size: int = DEFAULT_CACHE_SIZE):
        self.path = Path(path)
        try:
            self._doc = fitz.open(str(self.path))
        except Exception as exc:  # fitz는 손상 파일에 RuntimeError 등 다양한 예외를 던짐
            raise PdfOpenError(f"PDF를 열 수 없음: {self.path.name} ({exc})") from exc
        if self._doc.needs_pass:
            self._doc.close()
            raise PdfOpenError(f"암호로 보호된 PDF는 아직 지원하지 않음: {self.path.name}")
        self._cache: LRUCache[int, QPixmap] = LRUCache(max_size=cache_size)

    @property
    def page_count(self) -> int:
        return self._doc.page_count

    def page_size_pt(self, index: int) -> QSizeF:
        rect = self._doc[index].rect
        return QSizeF(rect.width, rect.height)

    def render(self, index: int) -> QPixmap:
        """고정 배율(RENDER_SCALE_FACTOR)로 렌더링한 픽스맵. 캐시 hit면 즉시 반환."""
        cached = self._cache.get(index)
        if cached is not None:
            return cached

        page = self._doc[index]
        matrix = fitz.Matrix(RENDER_SCALE_FACTOR, RENDER_SCALE_FACTOR)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        image_format = QImage.Format.Format_RGB888
        image = QImage(pix.samples, pix.width, pix.height, pix.stride, image_format).copy()
        pixmap = QPixmap.fromImage(image)
        self._cache.put(index, pixmap)
        return pixmap

    def cached(self, index: int) -> QPixmap | None:
        return self._cache.get(index)

    def search_page(self, index: int, query: str) -> list[QRectF]:
        """페이지 한 쪽에서 문구가 있는 위치의 bbox 목록(pt, page_size_pt와 같은 좌표계).

        PRD §4-5 F4 — 텍스트 PDF 전용(난이도 낮음, search_for가 bbox까지 반환). 스캔본
        OCR 검색(M6)은 별도 범위."""
        if not query:
            return []
        rects = self._doc[index].search_for(query)
        return [QRectF(r.x0, r.y0, r.width, r.height) for r in rects]

    def search_document(self, query: str) -> list[tuple[int, QRectF]]:
        """문서 전체에서 검색 — (페이지 인덱스, bbox) 목록, 페이지 순 그대로.

        PRD §4-5 "검색 범위: 현재 문서 전체" — 다중 문서로의 확장은 범위 밖."""
        results: list[tuple[int, QRectF]] = []
        if not query:
            return results
        for index in range(self.page_count):
            results.extend((index, rect) for rect in self.search_page(index, query))
        return results

    def set_evict_callback(self, callback) -> None:
        self._cache.set_on_evict(callback)

    def ensure_cache_capacity(self, min_size: int) -> None:
        """상한을 필요한 만큼만 키운다(줄이지 않음).

        self-review에서 발견: 동시 가시 페이지 수가 캐시 상한(기본 24)을 넘으면
        한 번의 _update_visible_pages() 루프 안에서 방금 렌더한 페이지가 같은 루프의
        나중 렌더에 밀려 빈 화면이 되는 버그가 있었다(작은 페이지 PDF를 큰 화면에서
        저배율로 볼 때 재현). 매 프레임 무제한 확장이 아니라 "지금 필요한 만큼만" 키우므로
        일반 문서(A4 등)는 기본값 그대로 유지된다.
        """
        self._cache.ensure_capacity(min_size)

    def close(self) -> None:
        self._doc.close()
