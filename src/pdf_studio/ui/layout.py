from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSizeF


@dataclass(frozen=True)
class PageLayout:
    index: int
    top: float
    width: float
    height: float


def compute_page_layout(
    sizes: list[QSizeF], spacing: float
) -> tuple[list[PageLayout], float, float]:
    """페이지들을 세로로 쌓은 레이아웃(zoom=1, pt 단위)을 계산한다.

    Qt 위젯 없이 순수 계산만 하므로 오프스크린 없이도 단위 테스트 가능.
    반환: (페이지별 레이아웃, 전체 높이, 최대 폭)
    """
    layouts: list[PageLayout] = []
    y = 0.0
    max_width = 0.0
    for index, size in enumerate(sizes):
        layouts.append(PageLayout(index=index, top=y, width=size.width(), height=size.height()))
        y += size.height() + spacing
        max_width = max(max_width, size.width())
    total_height = y - spacing if sizes else 0.0
    return layouts, total_height, max_width


def visible_page_range(
    layouts: list[PageLayout], visible_top: float, visible_bottom: float, buffer_pages: int = 1
) -> tuple[int, int]:
    """뷰포트(zoom=1 환산 pt 좌표)와 겹치는 페이지 index 범위(양끝 포함, 앞뒤 버퍼 포함).

    가상화의 핵심 — 이 범위 밖 페이지는 렌더하지 않아 100쪽 문서에서도 초기 표시가
    문서 길이와 무관하게 빠르다(PRD §5 N6 완료 기준).
    """
    first: int | None = None
    last: int | None = None
    for layout in layouts:
        if layout.top + layout.height >= visible_top and layout.top <= visible_bottom:
            if first is None:
                first = layout.index
            last = layout.index
    if first is None:
        return (0, -1)
    return (max(0, first - buffer_pages), min(len(layouts) - 1, last + buffer_pages))


def current_page_index(layouts: list[PageLayout], visible_top: float) -> int:
    """뷰포트 상단이 걸쳐 있는 페이지 — N2 저장·페이지 이동 기준점."""
    for layout in layouts:
        if layout.top + layout.height > visible_top:
            return layout.index
    return len(layouts) - 1 if layouts else 0
