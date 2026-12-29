from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

import fitz
from PySide6.QtCore import QPointF, QRectF, QSizeF
from PySide6.QtGui import QImage, QPixmap

from . import ocr_pipeline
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

# fitz 주석 타입 이름 → 이 앱이 다루는 7종 키(M4, PRD §4-7 F6). 목록 패널·undo는 이 7종만
# 대상으로 한다 — 인식 못 하는 타입(외부 PDF에 이미 있던 Popup/Widget/Link 등)은
# list_annotations()에서 제외하지만, 화면에서 사라지면 안 되므로 오버레이 렌더(뷰어 쪽)는
# 이것과 무관하게 페이지의 모든 주석을 그린다 — 이 매핑은 어디까지나 "우리가 만들고
# 지울 수 있는 것"의 판정용이다.
ANNOTATION_TYPE_TO_KIND = {
    "Highlight": "highlight",
    "Underline": "underline",
    "StrikeOut": "strikeout",
    "Ink": "ink",
    "Square": "shape",
    "FreeText": "freetext",
    "Text": "note",
    "Line": "arrow",
}

ANNOTATION_KIND_LABELS = {
    "highlight": "하이라이트",
    "underline": "밑줄",
    "strikeout": "취소선",
    "ink": "펜",
    "shape": "사각형",
    "freetext": "텍스트 상자",
    "note": "메모",
    "stamp": "스탬프",
    "arrow": "화살표",
}

# 주석 기본색(0~1 RGB, fitz 관례). 코랄(#da7756)은 크롬 강조색이라 문서 위에 그려지는
# 마크업 색으로는 안 씀 — 하이라이트/밑줄/취소선/도형은 관용적인 색을 그대로 채택.
_HIGHLIGHT_COLOR = (1.0, 0.92, 0.30)
_UNDERLINE_COLOR = (0.15, 0.4, 0.95)
_STRIKEOUT_COLOR = (0.9, 0.2, 0.2)
# 라운드8(2026-09-10) — 실사용이 "빨강 네모" 위주라는 확인에 맞춰 코랄 계열에서 빨강으로
# 교체(사용자 확정). icons.py의 SHAPE_RED(#d64545)와 같은 값 — 아이콘과 실제 결과색이
# 어긋나지 않게 맞춤.
_SHAPE_COLOR = (0.839, 0.271, 0.271)  # #d64545 — 사각형 테두리 전용
_INK_COLOR = (0.05, 0.05, 0.05)
# 화살표(신규, §4-7 상호작용 재검토 라운드10) — 펜과 같은 "선"류 도구라 기본색도 동일하게
# 검정으로 맞춤.
_ARROW_COLOR = _INK_COLOR

# 사용자가 색을 고를 수 있는 종류(M5 — CLAUDE.md "공통 색 스트립" 결정). 하이라이트는
# 관례상 노란색 고정이 자연스러워 빠졌다(바꾸고 싶다는 요구가 없었음). 각 주석은 생성
# 시점에 고른 색을 그 자신의 PDF 객체에 개별로 저장한다(fitz의 본래 동작 그대로) —
# "팔레트"는 그 선택을 위한 공통 UI일 뿐 전역 설정이 아니다.
COLOR_ADJUSTABLE_KINDS = {"underline", "strikeout", "shape", "ink", "stamp", "arrow"}
_DEFAULT_COLOR_BY_KIND = {
    "underline": _UNDERLINE_COLOR,
    "strikeout": _STRIKEOUT_COLOR,
    "shape": _SHAPE_COLOR,
    "ink": _INK_COLOR,
}

# 스탬프(M5, PRD §4-4 F3)는 fitz에 "임의 이미지를 담는 주석" API가 없어(실측 확인 —
# Annot에는 색·테두리·불투명도만 있고 이미지 삽입 수단이 없음) 두 겹으로 구현한다:
# ① 실제 그림은 페이지 콘텐츠에 통째로 굽는다(page.insert_image) — 그래야 다른 뷰어에서도
#    보이고 M3 썸네일(render())에도 그냥 나온다. ② 그 그림의 "신원"(삭제·undo 대상 식별)은
#    빈 사각형 주석(Square, 테두리·채우기·불투명도 0 + Hidden/NoView 플래그)을 같은 자리에
#    겹쳐 만들어 annotation_id(/NM)로 추적한다 — 이 /NM 추적은 M4에서 이미 "페이지가
#    바이트로 복사됐다 되돌아와도 살아남는다"고 실측 검증된 경로를 그대로 재사용하는 것
#    (AnnotationEntry 문서 참조). 이미지 자체의 xref는 페이지 복사 때 새로 매겨지므로
#    (실측 확인) 저장해두지 않고, 지울 때마다 이 사각형의 rect로 다시 찾는다
#    (_find_costamp_image_xref) — xref를 아예 신뢰하지 않으므로 이 문제가 원천적으로 없다.
_STAMP_MARKER = "\x01PDFSTUDIO_STAMP\x01"
_STAMP_IMAGE_RECT_TOLERANCE_PT = 2.0


@dataclass(frozen=True)
class AnnotationEntry:
    """주석 목록 패널·삭제 undo가 쓰는 뷰. geometry는 kind별로 다른 타입을 담는다 —
    add_annotation()에 그대로 다시 넘기면 삭제된 주석을 복원할 수 있다(undo-of-delete).

    annotation_id는 xref가 아니라 PDF `/NM`(고유 이름) 필드다 — 실측으로 확인한 이유:
    xref는 페이지가 바이트로 복사됐다가 다시 삽입될 때(M3 DeletePageCommand.undo가
    insert_pdf로 페이지를 되살릴 때) 새로 매겨지지만, `/NM`에 심어둔 값은 그 복사를
    그대로 통과한다. 주석 추가 → 그 페이지 삭제 → undo → 다시 undo(주석 추가 취소)
    시퀀스를 xref로 추적하면 두 번째 undo가 "그 페이지의 주석이 아님"으로 실패했다
    (재현·확인함) — `/NM` 기반으로 바꿔 이 크로스-마일스톤 상호작용을 근본적으로 고쳤다."""

    page_index: int
    annotation_id: str
    kind: str  # ANNOTATION_TYPE_TO_KIND의 값 중 하나, 또는 "stamp"
    content: str
    rect: QRectF  # 페이지-로컬 pt, 오버레이 그리기·점프용(모든 kind 공통)
    geometry: object  # QRectF(highlight/underline/strikeout/shape/freetext) | list[list[QPointF]](ink) | QPointF(note) | tuple[QPointF, QPointF](arrow — head, tail) | tuple[QRectF, bytes](stamp — rect, 배치된 최종 PNG 바이트)
    color: tuple[float, float, float] | None = None  # COLOR_ADJUSTABLE_KINDS만 값이 있음(M5)


def classify_insertable(path: Path) -> str | None:
    """확장자로 삽입 가능 종류를 판정. "pdf" / "image" / None(지원 안 함, 예: .hwp — M7 범위)."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return "pdf"
    if suffix in INSERTABLE_IMAGE_SUFFIXES:
        return "image"
    return None


def _qrectf_to_fitz(rect: QRectF) -> fitz.Rect:
    return fitz.Rect(rect.left(), rect.top(), rect.right(), rect.bottom())


def _find_stamp_image_info(page: "fitz.Page", anchor_rect: "fitz.Rect") -> tuple | None:
    """anchor_rect(스탬프 식별용 사각형 주석의 rect)와 같은 자리에 있는 콘텐츠 이미지의
    get_images() 항목(xref, smask_xref, ...)을 찾는다. xref는 페이지가 복사되면 새로
    매겨지므로(실측 확인) 절대 저장해두지 않고 매번 이렇게 위치로 다시 찾는다 —
    tolerance는 Square 주석 생성 시 fitz가 테두리 여백만큼 rect를 살짝 부풀리는 것
    (실측 확인)을 흡수하기 위함."""
    tol = _STAMP_IMAGE_RECT_TOLERANCE_PT
    for image_info in page.get_images():
        xref = image_info[0]
        for image_rect in page.get_image_rects(xref):
            if (
                abs(image_rect.x0 - anchor_rect.x0) <= tol
                and abs(image_rect.y0 - anchor_rect.y0) <= tol
                and abs(image_rect.x1 - anchor_rect.x1) <= tol
                and abs(image_rect.y1 - anchor_rect.y1) <= tol
            ):
                return image_info
    return None


def _extract_stamp_image_png(fitz_doc: "fitz.Document", image_info: tuple) -> bytes:
    """스탬프 이미지를 투명도(알파/소프트마스크)까지 포함한 RGBA PNG로 복원한다.

    실측으로 발견: `Document.extract_image(xref)`나 `fitz.Pixmap(doc, xref)` 둘 다 RGB
    기본 이미지만 돌려주고 소프트마스크(알파)는 별도 객체라 빠진다(undo-of-delete로
    되살리면 투명한 사인 모양이 아니라 꽉 찬 검정 사각형이 되는 버그로 발견) —
    get_images()의 두 번째 값(smask xref)으로 마스크 픽스맵을 따로 만들어
    `fitz.Pixmap(rgb, mask)`로 합쳐야 알파가 복원된다."""
    xref, smask_xref = image_info[0], image_info[1]
    rgb_pixmap = fitz.Pixmap(fitz_doc, xref)
    if smask_xref:
        mask_pixmap = fitz.Pixmap(fitz_doc, smask_xref)
        rgb_pixmap = fitz.Pixmap(rgb_pixmap, mask_pixmap)
    return rgb_pixmap.tobytes("png")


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
        self._dirty = False
        # 스캔본 페이지의 OCR 텍스트 캐시(M6a) — 이 인스턴스 생명주기 동안만 유지한다.
        # 문서 하나에서 검색을 여러 번 하면 같은 스캔본 페이지를 매번 게이트웨이에 다시
        # 물어보게 되므로(페이지당 과금) 세션 캐시로 중복 호출을 없앤다. %APPDATA%에
        # 영구 캐시하지 않는 이유: 구조 편집(M3 삽입/삭제/순서변경)으로 페이지 내용이
        # 바뀔 수 있는데 영구 캐시는 그 변경을 못 따라가 낡은 결과를 돌려줄 위험이 있다 —
        # 문서를 다시 열면(=새 PdfDocument) 캐시도 자연히 비워지는 쪽이 더 안전하다고
        # 판단(M6a 착수 시 결정, CLAUDE.md 기록).
        self._ocr_text_cache: dict[int, str] = {}
        # Tesseract 단어 bbox 세션 캐시(M6b) — 위와 같은 이유로 문서 생명주기 동안만
        # 유지하고 구조 편집 시 함께 비운다. 로컬 실행(무료, ~0.8초/쪽)이라 과금 문제는
        # 없지만, 검색을 반복할 때마다 재실행하면 매번 그 지연이 나므로 그래도 캐시한다.
        self._ocr_word_cache: dict[int, list[ocr_pipeline.TesseractWord]] = {}
        # LLM 텍스트×Tesseract bbox 정렬 결과 세션 캐시(M6c) — 위 둘을 조합한 것이라
        # 로컬 연산(difflib)이지만, 검색을 반복할 때마다 다시 정렬하지 않도록 같은 이유로
        # 캐시한다.
        self._ocr_aligned_cache: dict[int, list[ocr_pipeline.AlignedWord]] = {}
        # 이 세션에서 이미 OCR 경로를 탄 적 있는 페이지 인덱스(M6c) — 검증된 단어만
        # 심는 투명 레이어(M6c)가 page.get_text()를 즉시 non-empty로 바꿔버려
        # is_scanned_page()가 다음 호출부터 False를 주는 문제를 세션 내에서는 우회한다
        # (search_document 참조). 문서를 다시 열면(새 PdfDocument) 이 세트도 비므로
        # 정렬 실패 구간의 폴백은 세션이 바뀌면 더 이상 못 찾는다 — 알려진 한계.
        self._ocr_processed_pages: set[int] = set()

    @property
    def is_dirty(self) -> bool:
        """마지막 저장 이후 바뀐 게 있는가 — N3 자동저장이 이걸로 저장 여부를 건너뛴다."""
        return self._dirty

    @property
    def page_count(self) -> int:
        return self._doc.page_count

    def page_size_pt(self, index: int) -> QSizeF:
        rect = self._doc[index].rect
        return QSizeF(rect.width, rect.height)

    def render(self, index: int) -> QPixmap:
        """고정 배율(RENDER_SCALE_FACTOR)로 렌더링한 픽스맵. 캐시 hit면 즉시 반환.

        annots=False로 래스터화한다(M4) — 주석은 PdfViewerWidget이 별도 오버레이
        아이템으로 그린다(대화형 선택·즉시 추가/삭제 반영을 위해서는 픽스맵 재렌더보다
        그쪽이 싸다). fitz 기본값(annots=True)을 그대로 쓰면 주석을 추가한 뒤 캐시가
        비워져 재렌더될 때 픽스맵에도 같은 주석이 구워져 오버레이와 겹쳐 이중으로
        그려진다 — 원인은 fitz get_pixmap의 기본 동작이고 이 한 줄로 원천 차단한다."""
        cached = self._cache.get(index)
        if cached is not None:
            return cached

        page = self._doc[index]
        matrix = fitz.Matrix(RENDER_SCALE_FACTOR, RENDER_SCALE_FACTOR)
        pix = page.get_pixmap(matrix=matrix, alpha=False, annots=False)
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

    def search_document(self, query: str) -> list[tuple[int, QRectF | None]]:
        """문서 전체에서 검색 — (페이지 인덱스, bbox|None) 목록, 페이지 순 그대로.

        텍스트 PDF는 search_for의 정확한 bbox를 그대로 쓴다. 스캔 페이지(투명 텍스트
        레이어가 이미 있어도 이번 세션에서 그 레이어를 이 메서드로 심었다면 포함,
        `_ocr_processed_pages` 참조)는:
        - Tesseract 준비됨(M6b) → 게이트웨이 LLM 텍스트와 정렬(M6c, §4-5·§9)해 텍스트가
          검증된 단어만으로 매칭(정확한 하이라이트, 첫 호출 시 그 단어들로 투명 텍스트
          레이어를 심어 다음부터는 native search_for가 바로 잡아냄). 정렬된 구간에서
          못 찾으면 LLM 전체 텍스트로 페이지 단위 폴백(정렬 실패 구간도 페이지는 찾히게
          — bbox=None).
        - Tesseract 미설치 → M6a로 폴백(게이트웨이 텍스트, 페이지 단위 매치, bbox=None,
          하이라이트 없음).

        PRD §4-5 "검색 범위: 현재 문서 전체" — 다중 문서로의 확장은 범위 밖."""
        results: list[tuple[int, QRectF | None]] = []
        if not query:
            return results
        for index in range(self.page_count):
            page_rects = self.search_page(index, query)
            if page_rects:
                results.extend((index, rect) for rect in page_rects)
                continue
            page = self._doc[index]
            # self-review에서 실측으로 발견: 검증된 단어만 텍스트 레이어에 심으면(M6c)
            # page.get_text()가 즉시 non-empty가 돼 is_scanned_page()가 True→False로
            # 바뀐다 — 그러면 바로 다음 검색부터 "정렬 실패 구간" 페이지 단위 폴백이
            # 안 타서(스캔 아님으로 오판, 이 페이지를 건너뜀) 같은 세션 안에서도 방금
            # 만든 폴백 경로가 무효화되는 버그가 있었다. 이 세션에서 이미 OCR을 거친
            # 페이지는(_ocr_processed_pages) get_text() 상태와 무관하게 계속 스캔
            # 경로로 취급해 폴백을 유지한다.
            was_ocr_page = index in self._ocr_processed_pages or ocr_pipeline.is_scanned_page(
                page
            )
            if not was_ocr_page:
                continue
            if ocr_pipeline.is_tesseract_ready():
                aligned = self._aligned_ocr_words(index)
                self._ensure_ocr_text_layer(index, aligned)
                self._ocr_processed_pages.add(index)
                matched_words = [aw.word for aw in aligned if aw.matched]
                matches = self._match_ocr_words(matched_words, query)
                if matches:
                    results.extend((index, rect) for rect in matches)
                elif query.lower() in self._scanned_page_text(index).lower():
                    results.append((index, None))
            elif query.lower() in self._scanned_page_text(index).lower():
                # Tesseract 미설치 경로는 텍스트를 안 심으므로 get_text()가 계속 비어
                # is_scanned_page()가 앞으로도 그대로 True — _ocr_processed_pages에 넣을
                # 필요 없음(위 M6c 경로와 달리 상태가 안 바뀜).
                results.append((index, None))
        return results

    def _scanned_page_text(self, index: int) -> str:
        """스캔본 페이지(§4-5, M6a)의 OCR 텍스트를 얻는다 — 실패(키 없음·네트워크 오류
        등)하면 빈 문자열로 취급해 그 페이지는 그냥 매치 없음이 된다(검색 자체가
        게이트웨이 장애로 죽으면 안 되므로). 결과는 self._ocr_text_cache에 세션 캐시."""
        if index not in self._ocr_text_cache:
            page = self._doc[index]
            try:
                data_uri = ocr_pipeline.render_page_data_uri(page)
                text = ocr_pipeline.extract_text_via_gateway(data_uri)
            except ocr_pipeline.GatewayError:
                text = ""
            self._ocr_text_cache[index] = text
        return self._ocr_text_cache[index]

    def _scanned_page_words(self, index: int) -> list[ocr_pipeline.TesseractWord]:
        """스캔본 페이지의 Tesseract 단어 목록(M6b) — 세션 캐시. 실패(바이너리 없어짐 등
        드문 경우)하면 빈 목록으로 취급해 이 페이지는 매치 없음이 된다."""
        if index not in self._ocr_word_cache:
            try:
                self._ocr_word_cache[index] = ocr_pipeline.run_tesseract_words(self._doc[index])
            except ocr_pipeline.TesseractError:
                self._ocr_word_cache[index] = []
        return self._ocr_word_cache[index]

    def _aligned_ocr_words(self, index: int) -> list[ocr_pipeline.AlignedWord]:
        """Tesseract 단어(M6b)를 게이트웨이 LLM 텍스트(M6a)와 정렬한 결과(M6c) — 세션
        캐시. 게이트웨이가 실패해 LLM 텍스트가 비어 있으면 align_words_with_llm_text가
        자체적으로 전부 matched=True(M6b 수준 폴백)를 돌려준다."""
        if index not in self._ocr_aligned_cache:
            words = self._scanned_page_words(index)
            llm_text = self._scanned_page_text(index)
            self._ocr_aligned_cache[index] = ocr_pipeline.align_words_with_llm_text(
                words, llm_text
            )
        return self._ocr_aligned_cache[index]

    def _ensure_ocr_text_layer(
        self, index: int, aligned_words: list[ocr_pipeline.AlignedWord]
    ) -> None:
        """이 페이지에 투명 텍스트 레이어를 한 번만 심는다(M6b→M6c, PRD §4-5 "OCR은
        비파괴 — 원본 이미지 유지, 투명 텍스트 레이어만 덧씌운다"). render_mode=3(칠도
        획도 없음)이라 화면엔 아무 변화가 없음을 실측 확인(2x 렌더 픽셀 diff 0바이트) —
        대신 이후 search_page()/get_text()가 이 페이지를 일반 텍스트 페이지처럼 찾아낸다.

        M6c부터는 aligned_words 중 matched=True(LLM 텍스트와 정렬 확인된) 단어만 심는다 —
        Tesseract 원문을 그대로 심던 M6b와 달리, 텍스트 자체가 검증된 것만 영구 레이어에
        넣어 정확성을 우선한다(사용자 확인 2026-09-09). 정렬 안 된 8% 구간은 이 페이지의
        영구 레이어에는 없지만, search_document()의 페이지 단위 폴백(LLM 전체 텍스트)이
        이 세션 동안은 계속 찾아준다(`_ocr_processed_pages`로 get_text() 상태와 무관하게
        스캔 경로 유지 — self-review에서 이 레이어 삽입 직후 바로 폴백이 죽는 버그를
        실측으로 발견해 고침). 문서를 다시 열면(새 PdfDocument, 세션 캐시 없음) 이
        페이지는 이미 텍스트가 있는 일반 PDF로 보이므로 그 폴백은 더 이상 안 됨(알려진
        한계) — 정렬로 검증된 부분은 네이티브 검색으로 여전히 정확히 찾힘.

        conf가 CONF_THRESHOLD 미만인 단어는 심지 않는다 — bbox 위치 자체가 신뢰 안 되는
        이상치라 텍스트 레이어에도 넣을 이유가 없다(§4-5 conf=0 사례). 게이트웨이가 실패해
        정렬이 통째로 불가능했던 페이지는 _aligned_ocr_words가 전부 matched=True를 주므로
        (M6b 폴백) 이 조건은 실질적으로 conf 필터 하나만 적용된 M6b와 동일하게 동작한다.

        폰트 크기는 bbox 높이가 아니라 **너비**에 맞춰 역산한다(self-review에서 실측
        발견): 높이만으로 크기를 잡으면(예 height*0.8) "korea-s" 폰트의 실제 자간이
        원본 스캔 글자와 달라 렌더된 너비가 원본과 크게 어긋난다 — 실측: 9글자
        "Tesseract"가 원래 149.5pt였는데 높이 기준 크기로 심으면 문서를 저장·재오픈해
        다시 검색했을 때(이때부터는 이 삽입된 글자의 실제 폭을 `search_for`가 그대로
        보고한다) 95.0pt로 하이라이트 폭이 64%까지 쪼그라들었다. `fitz.get_text_length`로
        이 폰트에서 이 문자열이 폰트크기 1당 몇 pt인지 구해 역산하면 저장·재오픈 후에도
        가로 폭이 원본과 사실상 일치함을 확인(72.24~221.76pt, 원본과 소수점까지 일치).
        대신 세로 높이는 완벽히 맞진 않는다(폰트의 줄 높이가 원래 이미지 속 글자 높이와
        같으리란 보장이 없어서) — 단어를 가로로 놓치지 않는 게 세로로 몇 pt 여유 있는
        것보다 검색 하이라이트 품질에 더 중요하다고 판단."""
        page = self._doc[index]
        if page.get_text().strip():
            return  # 이미 텍스트 있음(원래 텍스트 PDF였거나 이전에 레이어를 심어둔 페이지)
        inserted = False
        for aligned in aligned_words:
            if not aligned.matched:
                continue
            word = aligned.word
            if word.conf < ocr_pipeline.CONF_THRESHOLD:
                continue
            unit_width = fitz.get_text_length(word.text, fontname="korea-s", fontsize=1)
            if unit_width > 0:
                fontsize = word.rect.width() / unit_width
            else:
                fontsize = word.rect.height() * 0.8
            fontsize = max(1.0, fontsize)
            point = fitz.Point(word.rect.x(), word.rect.y() + word.rect.height())
            try:
                page.insert_text(
                    point,
                    word.text,
                    fontsize=fontsize,
                    fontname="korea-s",
                    render_mode=3,
                )
                inserted = True
            except Exception:
                continue
        if inserted:
            self._dirty = True

    def _match_ocr_words(
        self, words: list[ocr_pipeline.TesseractWord], query: str
    ) -> list[QRectF]:
        """Tesseract 단어 목록에서 query(대소문자 무시)를 찾아 겹치는 단어들의 bbox를
        합친 사각형 목록을 반환한다. 여러 단어에 걸친 검색어("PDF Studio")도 단어 사이를
        공백 하나로 이어 붙인 문자열에서 찾으므로 매치된다. conf가 낮은 단어가 매치에
        걸리면 그 매치는 통째로 제외한다(bbox를 못 믿으므로 하이라이트하지 않음)."""
        if not query or not words:
            return []
        spans: list[tuple[int, int]] = []
        pieces: list[str] = []
        cursor = 0
        for word in words:
            start = cursor
            pieces.append(word.text)
            cursor += len(word.text)
            spans.append((start, cursor))
            pieces.append(" ")
            cursor += 1
        haystack = "".join(pieces).lower()
        needle = query.lower()

        results: list[QRectF] = []
        search_from = 0
        while True:
            pos = haystack.find(needle, search_from)
            if pos == -1:
                break
            end = pos + len(needle)
            overlapping = [
                i for i, (s, e) in enumerate(spans) if s < end and e > pos
            ]
            search_from = pos + 1
            if not overlapping:
                continue
            if any(words[i].conf < ocr_pipeline.CONF_THRESHOLD for i in overlapping):
                continue
            rect = words[overlapping[0]].rect
            for i in overlapping[1:]:
                rect = rect.united(words[i].rect)
            results.append(QRectF(rect))
        return results

    # ---- 페이지 구성 편집 (M3, PRD §4-6 F5) ----
    #
    # 아래 메서드들은 모두 self._doc를 그 자리에서 변경한다. 구조가 바뀌면(페이지 수·순서가
    # 달라지면) 기존 캐시의 인덱스가 더 이상 같은 페이지를 가리키지 않으므로 항상 전체
    # 캐시를 비운다 — 이 연산들은 프레임마다 일어나지 않으므로 부분 무효화 최적화는 하지
    # 않는다. 디스크 반영은 save()/save_as()(M4)가 담당 — 여기서는 메모리만 바꾼다.
    # _ocr_text_cache(M6a)·_ocr_word_cache(M6b)·_ocr_aligned_cache(M6c)도 같은 이유로
    # 함께 비운다 — 안 비우면 삽입/삭제/순서변경 뒤 인덱스 N의 캐시된 결과가 이제 다른
    # 페이지를 가리키게 된다(회전은 페이지 내용도 인덱스도 안 바꾸므로 비우지 않는다).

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
        self._dirty = True
        self._cache.clear()
        self._ocr_text_cache.clear()
        self._ocr_word_cache.clear()
        self._ocr_aligned_cache.clear()
        self._ocr_processed_pages.clear()
        return count

    def insert_image(self, index: int, image_path: Path) -> None:
        """이미지 한 장을 새 페이지로 만들어 index 앞에 삽입한다.

        페이지 크기는 IMAGE_PAGE_DPI로 이미지 픽셀 크기를 환산해 정한다. 그림은
        `convert_to_pdf()`로 만든 쪽을 얹는다 — fitz의 `insert_image(stream=...)`는 촬영
        방향(EXIF)을 무시해 세로로 찍은 휴대폰 사진이 옆으로 눕는다(2026-12-29).
        """
        try:
            pix = fitz.Pixmap(str(image_path))
            src = fitz.open(str(image_path))
            upright = fitz.open("pdf", src.convert_to_pdf())
            src.close()
        except Exception as exc:
            raise PdfOpenError(f"이미지를 열 수 없음: {image_path.name} ({exc})") from exc
        width_pt = pix.width * 72.0 / IMAGE_PAGE_DPI
        height_pt = pix.height * 72.0 / IMAGE_PAGE_DPI
        # Pixmap 크기는 촬영 방향을 반영하지 않는다 — 90도 돌려 보는 사진이면 가로세로를 바꾼다
        shown = upright[0].rect
        if (shown.width > shown.height) != (width_pt > height_pt):
            width_pt, height_pt = height_pt, width_pt

        img_doc = fitz.open()
        page = img_doc.new_page(width=width_pt, height=height_pt)
        page.show_pdf_page(page.rect, upright, 0, keep_proportion=False)
        upright.close()
        self._doc.insert_pdf(img_doc, start_at=index)
        img_doc.close()
        self._dirty = True
        self._cache.clear()
        self._ocr_text_cache.clear()
        self._ocr_word_cache.clear()
        self._ocr_aligned_cache.clear()
        self._ocr_processed_pages.clear()

    def delete_page(self, index: int) -> bytes:
        """index 페이지를 지우고, 되돌릴 수 있도록 그 페이지 하나짜리 PDF 바이트를 반환한다."""
        buf = fitz.open()
        buf.insert_pdf(self._doc, from_page=index, to_page=index)
        data = buf.tobytes()
        buf.close()
        self._doc.delete_page(index)
        self._dirty = True
        self._cache.clear()
        self._ocr_text_cache.clear()
        self._ocr_word_cache.clear()
        self._ocr_aligned_cache.clear()
        self._ocr_processed_pages.clear()
        return data

    def insert_page_bytes(self, index: int, data: bytes) -> None:
        """delete_page가 반환한 바이트를 index 앞에 되돌린다(undo 전용)."""
        src = fitz.open(stream=data, filetype="pdf")
        self._doc.insert_pdf(src, start_at=index)
        src.close()
        self._dirty = True
        self._cache.clear()
        self._ocr_text_cache.clear()
        self._ocr_word_cache.clear()
        self._ocr_aligned_cache.clear()
        self._ocr_processed_pages.clear()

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
        self._dirty = True
        self._cache.clear()
        self._ocr_text_cache.clear()
        self._ocr_word_cache.clear()
        self._ocr_aligned_cache.clear()
        self._ocr_processed_pages.clear()

    def rotate_page(self, index: int, delta: int) -> int:
        """index 페이지를 delta도(90 단위) 회전하고, 되돌리기용 이전 회전값을 반환한다."""
        page = self._doc[index]
        previous = page.rotation
        page.set_rotation((previous + delta) % 360)
        self._dirty = True
        self._cache.clear()
        return previous

    def set_page_rotation(self, index: int, rotation: int) -> None:
        """rotate_page가 반환한 이전 값으로 되돌린다(undo 전용)."""
        self._doc[index].set_rotation(rotation % 360)
        self._dirty = True
        self._cache.clear()

    # ---- 주석 (M4, PRD §4-7 F6) ----
    #
    # 픽스맵 캐시는 건드리지 않는다 — render()가 annots=False로 래스터화하므로 주석은
    # 픽스맵에 안 구워지고, PdfViewerWidget이 오버레이 아이템으로 그린다. 그래서 이 아래
    # 메서드들은 self._cache.clear()를 호출하지 않는다(M3 구조 편집과의 의도적 차이).

    def words_in_rect(self, page_index: int, rect: QRectF) -> QRectF | None:
        """rect(페이지 로컬 pt)와 겹치는 실제 텍스트 단어들의 합집합 bbox — "하이라이트"
        도구가 드래그한 사각형을 실제 글자 경계에 맞춰 스냅하는 데 쓴다(라운드6, PRD
        §4-7 — 사용자 확정: 하이라이트=텍스트 정밀 스냅, 자유영역 하이라이트는 이 스냅을
        안 타고 드래그한 사각형을 그대로 쓴다 — 텍스트·이미지 구분 없이 쓰는 게 그 도구의
        존재 이유이므로 별개 경로로 둔다, mode_widgets.py `_on_gesture_completed` 참조).

        텍스트가 전혀 안 걸리면 None — 네이티브 텍스트가 있는 페이지에서 이미지 위를
        드래그한 경우 등, 호출자가 원본 드래그 사각형으로 폴백한다.

        스캔본(네이티브 텍스트가 없는 페이지)은 Tesseract가 준비돼 있으면(M6b) 그 단어
        목록에서 같은 방식으로 찾는다 — 게이트웨이 LLM 호출(M6a)은 검색 전용 기능이라
        여기서는 쓰지 않는다(주석을 찍을 때마다 과금하는 건 과함)."""
        page = self._doc[page_index]
        fitz_rect = _qrectf_to_fitz(rect)
        native_words = page.get_text("words")
        matched_native = [
            w for w in native_words if fitz.Rect(w[0], w[1], w[2], w[3]).intersects(fitz_rect)
        ]
        if matched_native:
            x0 = min(w[0] for w in matched_native)
            y0 = min(w[1] for w in matched_native)
            x1 = max(w[2] for w in matched_native)
            y1 = max(w[3] for w in matched_native)
            return QRectF(x0, y0, x1 - x0, y1 - y0)
        if ocr_pipeline.is_scanned_page(page) and ocr_pipeline.is_tesseract_ready():
            matched_ocr = [
                w for w in self._scanned_page_words(page_index) if w.rect.intersects(rect)
            ]
            if matched_ocr:
                union = matched_ocr[0].rect
                for word in matched_ocr[1:]:
                    union = union.united(word.rect)
                return QRectF(union)
        return None

    def add_annotation(
        self,
        page_index: int,
        kind: str,
        geometry: object,
        content: str = "",
        color: tuple[float, float, float] | None = None,
    ) -> str:
        """kind별로 알맞은 fitz 주석을 만들고 annotation_id(고유 `/NM`)를 반환한다(undo가
        삭제 대상을 찾는 키 — xref가 아니다: 페이지가 통째로 복사됐다 되돌아오는 경우
        (M3 페이지 삭제 undo)에도 살아남는 값이어야 해서 xref 대신 이 방식을 쓴다.
        자세한 이유는 AnnotationEntry 문서 참조).

        geometry 타입은 kind에 달렸다 — highlight/underline/strikeout/shape/freetext는
        QRectF(페이지-로컬 pt), ink는 list[list[QPointF]](스트로크 목록), note는
        QPointF(아이콘이 놓일 위치), arrow는 tuple[QPointF, QPointF](head, tail — head가
        화살촉 위치), stamp는 tuple[QRectF, bytes](배치 rect, 최종 합성 PNG 바이트 —
        색 치환·회전·투명도는 호출자가 이미 다 입힌 뒤 넘긴다). color는
        COLOR_ADJUSTABLE_KINDS에서만 의미 있고 None이면 그 kind의 기본색을 쓴다(M5).
        list_annotations()가 돌려주는 AnnotationEntry.geometry를 그대로 다시 넘기면
        삭제된 주석을 복원할 수 있다(DeleteAnnotationCommand.undo)."""
        page = self._doc[page_index]
        if kind == "highlight":
            annot = page.add_highlight_annot(quads=_qrectf_to_fitz(geometry))
            annot.set_colors(stroke=_HIGHLIGHT_COLOR)
        elif kind == "underline":
            annot = page.add_underline_annot(quads=_qrectf_to_fitz(geometry))
            annot.set_colors(stroke=color or _UNDERLINE_COLOR)
        elif kind == "strikeout":
            annot = page.add_strikeout_annot(quads=_qrectf_to_fitz(geometry))
            annot.set_colors(stroke=color or _STRIKEOUT_COLOR)
        elif kind == "shape":
            annot = page.add_rect_annot(_qrectf_to_fitz(geometry))
            annot.set_colors(stroke=color or _SHAPE_COLOR)
        elif kind == "freetext":
            annot = page.add_freetext_annot(_qrectf_to_fitz(geometry), content)
        elif kind == "note":
            point: QPointF = geometry  # type: ignore[assignment]
            annot = page.add_text_annot((point.x(), point.y()), content)
        elif kind == "ink":
            strokes = [[(p.x(), p.y()) for p in stroke] for stroke in geometry]  # type: ignore[union-attr]
            annot = page.add_ink_annot(strokes)
            annot.set_colors(stroke=color or _INK_COLOR)
            annot.set_border(width=2)
        elif kind == "arrow":
            # geometry = (head, tail) — head가 클릭으로 고정한 화살촉 위치(§4-7 상호작용
            # 재검토: "클릭한 지점이 머리(고정), 뗄 때까지 길이 조정"). fitz의
            # add_line_annot(p1, p2) + set_line_ends(p1측, p2측)이므로 p1=head에
            # OPEN_ARROW를 준다. 캡션은 없음(사용자 확정 — 필요하면 기존 텍스트상자
            # 도구를 옆에 따로 씀).
            head, tail = geometry  # type: ignore[misc]
            annot = page.add_line_annot((head.x(), head.y()), (tail.x(), tail.y()))
            annot.set_line_ends(fitz.PDF_ANNOT_LE_OPEN_ARROW, fitz.PDF_ANNOT_LE_NONE)
            annot.set_colors(stroke=color or _ARROW_COLOR)
            annot.set_border(width=2)
        elif kind == "stamp":
            rect_obj, image_bytes = geometry  # type: ignore[misc]
            fitz_rect = _qrectf_to_fitz(rect_obj)
            page.insert_image(fitz_rect, stream=image_bytes)
            self._cache.invalidate(page_index)  # 실제 픽셀 내용이 바뀌었으므로(다른 6종과의 의도적 차이)
            annot = page.add_rect_annot(fitz_rect)
            annot.set_border(width=0)
            annot.set_opacity(0)
            annot.set_flags(fitz.PDF_ANNOT_IS_HIDDEN | fitz.PDF_ANNOT_IS_NO_VIEW)
            annot.set_info(content=_STAMP_MARKER)
        else:
            raise ValueError(f"알 수 없는 주석 종류: {kind}")
        if content and kind not in ("freetext", "note", "stamp"):
            annot.set_info(content=content)
        annotation_id = uuid.uuid4().hex
        annot.set_name(annotation_id)
        annot.update()
        self._dirty = True
        return annotation_id

    def delete_annotation(self, page_index: int, annotation_id: str) -> bool:
        """annotation_id(`/NM`)로 주석을 지운다. 존재하지 않으면 조용히 False를 반환한다
        (예외를 던지지 않는다) — 실측으로 발견한 크로스-마일스톤 상호작용 때문이다:
        xref 기반이던 초기 구현에서는 주석을 단 페이지를 삭제했다가 undo하면(M3
        DeletePageCommand.undo → insert_page_bytes) 그 페이지의 주석은 되살아나지만
        insert_pdf가 페이지를 복사하는 과정에서 xref가 새로 매겨져, 그 뒤
        AddAnnotationCommand.undo()가 원래 xref로 지우려 하면 "그 페이지의 주석이
        아님" 예외로 앱 전체가 죽었다(재현·확인함). `/NM`은 이 복사를 그대로 통과하는
        게 확인돼(실측) 지금은 이걸 키로 쓴다 — 그래도 False 반환 경로는 남겨둔다.
        같은 종류의 아직 못 찾은 경로가 또 있을 수 있고, 예외로 죽는 것보다는
        "이 주석은 이미 없음"으로 조용히 넘어가는 쪽이 훨씬 안전한 실패 모드라서다.

        스탬프(M5)는 식별용 사각형 주석과 별개로 페이지 콘텐츠에 구워둔 이미지도 같이
        지운다 — 안 지우면 "목록에서는 삭제됐는데 그림은 그대로 남는" 상태가 된다."""
        page = self._doc[page_index]
        for annot in page.annots():
            if annot.info.get("name") == annotation_id:
                if annot.info.get("content") == _STAMP_MARKER:
                    image_info = _find_stamp_image_info(page, annot.rect)
                    if image_info is not None:
                        page.delete_image(image_info[0])
                    self._cache.invalidate(page_index)
                page.delete_annot(annot)
                self._dirty = True
                return True
        return False

    def list_annotations(self) -> list[AnnotationEntry]:
        """주석 목록 패널이 쓰는 목록 — 이 앱이 아는 7종+스탬프만 대상(PRD §4-7, §4-4).
        인식 못 하는 타입은 여기서 제외되지만(삭제·재생성 규약이 없음) 화면에서는 여전히
        보인다 — iter_all_annotation_rects()가 이것과 별개로 페이지의 모든 주석을 그린다."""
        entries: list[AnnotationEntry] = []
        for page_index in range(self.page_count):
            page = self._doc[page_index]
            for annot in page.annots():
                annotation_id = annot.info.get("name")
                if not annotation_id:
                    continue  # 이 앱이 만들지 않은(NM 없는) 동종 타입 — 삭제 대상 아님
                content_raw = annot.info.get("content", "")
                is_stamp = content_raw == _STAMP_MARKER
                kind = "stamp" if is_stamp else ANNOTATION_TYPE_TO_KIND.get(annot.type[1])
                if kind is None:
                    continue
                r = annot.rect
                rect = QRectF(r.x0, r.y0, r.width, r.height)
                color: tuple[float, float, float] | None = None
                if kind in COLOR_ADJUSTABLE_KINDS and kind != "stamp":
                    stroke = annot.colors.get("stroke")
                    if stroke:
                        color = tuple(stroke)
                if is_stamp:
                    content = ""
                    image_info = _find_stamp_image_info(page, r)
                    image_bytes = (
                        _extract_stamp_image_png(self._doc, image_info) if image_info is not None else b""
                    )
                    geometry: object = (QRectF(rect), image_bytes)
                elif kind == "ink":
                    content = content_raw
                    geometry = [[QPointF(x, y) for x, y in stroke] for stroke in annot.vertices]
                elif kind == "note":
                    content = content_raw
                    geometry = QPointF(r.x0, r.y0)
                elif kind == "arrow":
                    content = content_raw
                    (hx, hy), (tx, ty) = annot.vertices
                    geometry = (QPointF(hx, hy), QPointF(tx, ty))
                else:
                    content = content_raw
                    geometry = QRectF(rect)
                entries.append(
                    AnnotationEntry(page_index, annotation_id, kind, content, rect, geometry, color)
                )
        return entries

    def iter_all_annotation_rects(
        self,
    ) -> list[tuple[int, QRectF, str | None, list | None, tuple[float, float, float] | None, str]]:
        """오버레이 렌더 전용 — 페이지의 모든 주석을 (페이지 인덱스, rect, kind|None,
        strokes|None, color|None, content)으로 돌려준다. kind가 None이면 이 앱이 만들지
        않은 타입(예: 다른 뷰어에서 이미 있던 주석)이라는 뜻 — 그래도 안 그리면 "열었더니
        주석이 사라짐"이 되므로 회색 등 일반 스타일로라도 그린다(list_annotations()와의
        의도적 비대칭). strokes는 kind=="ink"일 때만 값이 있다(list[list[tuple[float,
        float]]], 페이지-로컬 pt). color는 COLOR_ADJUSTABLE_KINDS일 때 그 주석이 실제로
        저장한 색(M5) — 오버레이가 고정 스타일이 아니라 이 색으로 그려야 "선택한 색과
        화면이 다르게 보임" 불일치가 안 생긴다. 스탬프는 실제 그림이 이미 페이지 콘텐츠에
        구워져 있어(픽스맵에 그대로 나옴) 여기서 제외한다 — 포함하면 숨김 처리된 식별용
        사각형 주석이 kind=None 대체 스타일(회색 박스)로 그림 위에 덧그려진다.

        arrow도 strokes에 실어 보낸다 — [[head, tail]] 형태(ink와 같은 중첩 리스트 모양)로
        만들어 뷰어가 "strokes가 있으면 경로로 그린다"는 기존 분기를 그대로 타되, kind로
        구분해 화살촉을 추가로 그린다(viewer_widget.py render_annotations 참조).

        content는 freetext 인라인 편집(§4-7 재검토)이 생기며 함께 추가함 — 이전엔 이
        메서드가 content를 안 돌려줘 freetext 오버레이가 빈 박스로만 그려졌다(뷰어에
        QGraphicsTextItem 렌더 자체가 없었음). 인라인 편집 중엔 글자가 보이다가 커밋
        직후(오버레이 재렌더) 안 보이게 사라지는 회귀를 막기 위해 여기서부터 실어 보낸다.
        다른 kind는 빈 문자열("")로 채운다(뷰어가 freetext에서만 사용)."""
        results: list[
            tuple[int, QRectF, str | None, list | None, tuple[float, float, float] | None, str]
        ] = []
        for page_index in range(self.page_count):
            for annot in self._doc[page_index].annots():
                if annot.info.get("content") == _STAMP_MARKER:
                    continue
                r = annot.rect
                rect = QRectF(r.x0, r.y0, r.width, r.height)
                kind = ANNOTATION_TYPE_TO_KIND.get(annot.type[1])
                if kind == "ink":
                    strokes = annot.vertices
                elif kind == "arrow":
                    strokes = [annot.vertices]
                else:
                    strokes = None
                color: tuple[float, float, float] | None = None
                if kind in COLOR_ADJUSTABLE_KINDS:
                    stroke = annot.colors.get("stroke")
                    if stroke:
                        color = tuple(stroke)
                content = annot.info.get("content", "") if kind == "freetext" else ""
                results.append((page_index, rect, kind, strokes, color, content))
        return results

    # ---- 저장 (M4, PRD §9 완료 기준: "저장·재열람 일치") ----

    def save(self) -> None:
        """열었던 경로 그대로 덮어쓴다. incremental=True로 변경분만 append —
        실측(2026-09-08)으로 확인: Windows에서 열려 있는 파일을 통째로 다시 쓰고
        os.replace로 교체하려 하면 PermissionError(파일이 다른 프로세스에 의해 사용 중)가
        나지만, incremental 저장은 같은 파일 핸들에 쓰기만 하므로 이 문제가 없다.
        구조 편집(삽입/삭제/순서변경/회전) 뒤에도 incremental 저장이 되는 것도 실측 확인.
        드물게 incremental이 안 먹는 상태(예: 저장 방식이 섞인 문서)에 대비해 실패하면
        close+replace+reopen 경로로 한 번 더 시도한다."""
        try:
            self._doc.save(str(self.path), incremental=True, encryption=0)
        except Exception:
            self._save_full_same_path()
        self._dirty = False

    def _save_full_same_path(self) -> None:
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        self._doc.save(str(tmp_path), garbage=3, deflate=True)
        self._doc.close()
        try:
            os.replace(tmp_path, self.path)
            self._doc = fitz.open(str(self.path))
        except Exception:
            # self.path로 교체는 실패했지만(예: 다른 프로세스가 잠금) 방금 저장한 내용은
            # tmp_path에 온전히 있다 — self._doc를 닫아둔 채로 두면 다음 렌더·편집 호출이
            # 전부 "closed document" 예외로 앱이 죽는다. 최소한 거기서라도 다시 열어
            # 메모리 상태를 살려두고(사용자는 save_failed로 안내받음), 원인이 풀리면
            # 다음 저장 시도부터 정상 경로로 돌아온다.
            self._doc = fitz.open(str(tmp_path))
            raise

    def save_as(self, new_path: Path) -> None:
        """다른 경로로 전체 저장하고, 이후 save()가 그 경로를 대상으로 하도록 전환한다.

        incremental 저장은 "열었던 바로 그 파일"에만 되므로(실측: ValueError('incremental
        needs original file')) 새 경로로 저장한 뒤에는 그 경로로 다시 열어야 다음 저장부터
        다시 incremental이 먹는다. PdfDocument 객체(self) 자체는 그대로 유지하므로(속을
        바꿔치기할 뿐) 이미 만들어진 QUndoCommand들이 들고 있는 document 참조는 계속
        유효하다 — undo 스택을 끊지 않는다."""
        self._doc.save(str(new_path), garbage=3, deflate=True)
        self._doc.close()
        self._doc = fitz.open(str(new_path))
        self.path = Path(new_path)
        self._dirty = False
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
