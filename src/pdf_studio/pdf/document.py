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

# 이미지를 페이지로 변환할 때 가정하는 해상도. 이미지 픽셀 크기를 이 dpi로 나눠 페이지의
# pt 크기를 정한다 — 실제 원본 dpi 메타데이터는 신뢰할 수 없는 경우가 많아(스캔·스크린샷)
# 문서 페이지들과 비슷한 크기감을 주는 상수 하나로 통일한다(M3, PRD §4-6 F5).
IMAGE_PAGE_DPI = 150.0

INSERTABLE_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}


def classify_insertable(path: Path) -> str | None:
    """확장자로 삽입 가능 종류를 판정. "pdf" / "image" / None(지원 안 함, 예: .hwp — M7 범위)."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return "pdf"
    if suffix in INSERTABLE_IMAGE_SUFFIXES:
        return "image"
    return None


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

    # ---- 페이지 구성 편집 (M3, PRD §4-6 F5) ----
    #
    # 아래 메서드들은 모두 self._doc를 그 자리에서 변경한다(디스크에는 아직 안 씀 —
    # 저장 커맨드는 이 마일스톤 범위 밖, PRD §9 로드맵 M3 완료 기준은 삽입 동작 자체임).
    # 구조가 바뀌면(페이지 수·순서가 달라지면) 기존 캐시의 인덱스가 더 이상 같은 페이지를
    # 가리키지 않으므로 항상 전체 캐시를 비운다 — 이 연산들은 프레임마다 일어나지 않으므로
    # 부분 무효화 최적화는 하지 않는다.

    def insert_pdf(self, index: int, source_path: Path) -> int:
        """source_path의 모든 페이지를 index 앞에 삽입. 삽입된 페이지 수를 반환한다(undo용)."""
        try:
            src = fitz.open(str(source_path))
        except Exception as exc:
            raise PdfOpenError(f"삽입할 PDF를 열 수 없음: {source_path.name} ({exc})") from exc
        try:
            if src.needs_pass:
                raise PdfOpenError(f"암호로 보호된 PDF는 삽입할 수 없음: {source_path.name}")
            count = src.page_count
            self._doc.insert_pdf(src, start_at=index)
        finally:
            src.close()
        self._cache.clear()
        return count

    def insert_image(self, index: int, image_path: Path) -> None:
        """이미지 한 장을 새 페이지로 만들어 index 앞에 삽입한다.

        페이지 크기는 IMAGE_PAGE_DPI로 이미지 픽셀 크기를 환산해 정한다. `insert_image`에
        `stream=`으로 바이트를 직접 넘긴다 — PRD §7의 `tobytes()` assert 실패 함정은
        PdfDocument 자체를 tobytes()하는 별개 경로 얘기지만, 같은 이유로 파일 경로 문자열
        대신 바이트 스트림을 쓰는 쪽이 더 안전하다고 판단해 통일했다.
        """
        try:
            pix = fitz.Pixmap(str(image_path))
        except Exception as exc:
            raise PdfOpenError(f"이미지를 열 수 없음: {image_path.name} ({exc})") from exc
        width_pt = pix.width * 72.0 / IMAGE_PAGE_DPI
        height_pt = pix.height * 72.0 / IMAGE_PAGE_DPI

        img_doc = fitz.open()
        page = img_doc.new_page(width=width_pt, height=height_pt)
        page.insert_image(fitz.Rect(0, 0, width_pt, height_pt), stream=image_path.read_bytes())
        self._doc.insert_pdf(img_doc, start_at=index)
        img_doc.close()
        self._cache.clear()

    def delete_page(self, index: int) -> bytes:
        """index 페이지를 지우고, 되돌릴 수 있도록 그 페이지 하나짜리 PDF 바이트를 반환한다."""
        buf = fitz.open()
        buf.insert_pdf(self._doc, from_page=index, to_page=index)
        data = buf.tobytes()
        buf.close()
        self._doc.delete_page(index)
        self._cache.clear()
        return data

    def insert_page_bytes(self, index: int, data: bytes) -> None:
        """delete_page가 반환한 바이트를 index 앞에 되돌린다(undo 전용)."""
        src = fitz.open(stream=data, filetype="pdf")
        self._doc.insert_pdf(src, start_at=index)
        src.close()
        self._cache.clear()

    def move_page(self, from_index: int, to_index: int) -> None:
        """from_index 페이지를 to_index 위치로 옮긴다 — list.insert와 같은 규약
        (뺀 다음 그 자리에 넣는 최종 위치 기준). fitz의 move_page(pno, to)는 'to 위치에 있던
        페이지 앞에 넣는다'는 다른 규약이라(제거로 인덱스가 밀리는 경우 1칸 어긋남) 여기서
        보정한다 — 5쪽 문서로 모든 (from, to) 조합을 list.insert 기준과 대조해 검증함."""
        if from_index == to_index:
            return
        fitz_to = to_index if to_index < from_index else to_index + 1
        if fitz_to >= self._doc.page_count:
            fitz_to = -1
        self._doc.move_page(from_index, fitz_to)
        self._cache.clear()

    def rotate_page(self, index: int, delta: int) -> int:
        """index 페이지를 delta도(90 단위) 회전하고, 되돌리기용 이전 회전값을 반환한다."""
        page = self._doc[index]
        previous = page.rotation
        page.set_rotation((previous + delta) % 360)
        self._cache.clear()
        return previous

    def set_page_rotation(self, index: int, rotation: int) -> None:
        """rotate_page가 반환한 이전 값으로 되돌린다(undo 전용)."""
        self._doc[index].set_rotation(rotation % 360)
        self._cache.clear()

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
