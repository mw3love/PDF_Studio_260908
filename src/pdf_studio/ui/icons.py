from __future__ import annotations

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# 아이콘 스타일 = 듀오톤(라운드7, 2026-09-10, ~/.claude/design-system/projects/pdf-studio.md
# 참조) — 옅은 면(fill-opacity 낮음) + 진한 선(stroke) 두 겹. 라인(I1)·필드/솔리드(I2)와
# 베이크오프한 결과 듀오톤이 확정됨("I1과 우열을 가리기 어려우나 이쪽이 약간 더 끌림").
#
# 색은 SVG에 하드코딩하지 않는다 — get_icon()이 호출 시점의 활성 테마 색(ink/accent_ink)을
# 받아 매번 새로 렌더링한다. 정적 SVG 파일로 두면 테마가 바뀔 때(코랄→다크 앰버 등) 아이콘
# 색이 안 따라가 다크 배경에 어두운 아이콘이 그려져 안 보이는 문제가 생기므로(theme.py의
# QSS는 텍스트 color만 바꾸고 QIcon 픽스맵은 재칠하지 않음), 이 모듈이 호출자(MainWindow.
# _apply_theme)로부터 테마 전환마다 다시 불려 새 QIcon을 만든다.
#
# `{c}` 자리에 hex 색을 그대로 넣는다(중복 삽입 — SVG는 CSS currentColor 상속이 없어
# fill/stroke 각각에 명시해야 함).
_ICON_BODIES: dict[str, str] = {
    "select": (
        '<path d="M5 3 L5 19 L9.3 15.3 L12 20.5 L14.7 19 L12 13.9 L17.8 13.6 Z" '
        'fill="{c}" fill-opacity="0.18"/>'
        '<path d="M5 3 L5 19 L9.3 15.3 L12 20.5 L14.7 19 L12 13.9 L17.8 13.6 Z" '
        'fill="none" stroke="{c}" stroke-width="1.5" stroke-linejoin="round"/>'
    ),
    "highlight": (
        '<rect x="3.5" y="19.5" width="7.5" height="2.3" rx="1.1" fill="{c}" fill-opacity="0.3"/>'
        '<path d="M14.2 4.8l5 5L11 18l-6 1 1-6z" fill="{c}" fill-opacity="0.18"/>'
        '<path d="M14.2 4.8l5 5L11 18l-6 1 1-6z" fill="none" stroke="{c}" '
        'stroke-width="1.5" stroke-linejoin="round"/>'
    ),
    "freeform_highlight": (
        '<rect x="4" y="6" width="16" height="12" rx="3" fill="{c}" fill-opacity="0.18"/>'
        '<rect x="4" y="6" width="16" height="12" rx="3" fill="none" stroke="{c}" '
        'stroke-width="1.5" stroke-dasharray="2.8 2.4"/>'
    ),
    "shape": (
        '<rect x="4" y="5" width="16" height="14" rx="2" fill="{c}" fill-opacity="0.18"/>'
        '<rect x="4" y="5" width="16" height="14" rx="2" fill="none" stroke="{c}" stroke-width="1.6"/>'
    ),
    "underline": (
        '<rect x="5" y="16.3" width="14" height="2.6" rx="1.3" fill="{c}" fill-opacity="0.3"/>'
        '<path d="M6 6h5M6 11h8" fill="none" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
    ),
    "strikeout": (
        '<rect x="4" y="11" width="16" height="2.6" rx="1.3" fill="{c}" fill-opacity="0.3"/>'
        '<path d="M6 7h6M6 17h8" fill="none" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
    ),
    "ink": (
        '<path d="M5 19l1-4L16 5l3 3L9 18l-4 1z" fill="{c}" fill-opacity="0.18"/>'
        '<path d="M5 19l1-4L16 5l3 3L9 18l-4 1z" fill="none" stroke="{c}" '
        'stroke-width="1.5" stroke-linejoin="round"/>'
    ),
    "freetext": (
        '<rect x="4" y="5" width="16" height="14" rx="2" fill="{c}" fill-opacity="0.18"/>'
        '<rect x="4" y="5" width="16" height="14" rx="2" fill="none" stroke="{c}" stroke-width="1.5"/>'
        '<path d="M9 10h6M9 14h4" fill="none" stroke="{c}" stroke-width="1.4" stroke-linecap="round"/>'
    ),
    "note": (
        '<path d="M20 21H6a2 2 0 0 1-2-2V8l5-5h9a2 2 0 0 1 2 2z" fill="{c}" fill-opacity="0.18"/>'
        '<path d="M20 21H6a2 2 0 0 1-2-2V8l5-5h9a2 2 0 0 1 2 2z" fill="none" stroke="{c}" stroke-width="1.5"/>'
        '<path d="M9 12h6M9 15.5h4" fill="none" stroke="{c}" stroke-width="1.4" stroke-linecap="round"/>'
    ),
    "stamp": (
        '<ellipse cx="12" cy="16" rx="7" ry="3" fill="{c}" fill-opacity="0.2"/>'
        '<ellipse cx="12" cy="16" rx="7" ry="3" fill="none" stroke="{c}" stroke-width="1.5"/>'
        '<path d="M9 16V9a3 3 0 0 1 6 0v7" fill="none" stroke="{c}" stroke-width="1.5" stroke-linecap="round"/>'
    ),
    "notes_list": (
        '<rect x="4" y="4.5" width="16" height="15" rx="3" fill="{c}" fill-opacity="0.14"/>'
        '<circle cx="7.3" cy="8.5" r="1.1" fill="{c}"/>'
        '<circle cx="7.3" cy="12.5" r="1.1" fill="{c}"/>'
        '<circle cx="7.3" cy="16.5" r="1.1" fill="{c}"/>'
        '<path d="M10.5 8.5h7M10.5 12.5h7M10.5 16.5h5" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
    ),
    "pages": (
        # 실측: 뒷장을 옅은 채움만으로 두면 20px 렌더에서 앞장 사각형과 뭉개져 "적층된
        # 페이지"로 안 읽히고 사각형 하나처럼 보임 — 뒷장에도 옅은 테두리를 줘 윤곽이
        # 갈라지게 했다(2026-09-10, 실제 툴바 스크린샷으로 확인 후 수정).
        '<rect x="9" y="3" width="11" height="14" rx="2" fill="{c}" fill-opacity="0.22"/>'
        '<rect x="9" y="3" width="11" height="14" rx="2" fill="none" stroke="{c}" '
        'stroke-width="1.3" stroke-opacity="0.55"/>'
        '<rect x="4" y="6" width="11" height="14" rx="2" fill="{c}" fill-opacity="0.18"/>'
        '<rect x="4" y="6" width="11" height="14" rx="2" fill="none" stroke="{c}" stroke-width="1.6"/>'
    ),
    "file_open": (
        '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h4.6l1.6 2H19.5A1.5 1.5 0 0 1 21 8.5v9'
        'A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z" fill="{c}" fill-opacity="0.18"/>'
        '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h4.6l1.6 2H19.5A1.5 1.5 0 0 1 21 8.5v9'
        'A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z" fill="none" stroke="{c}" '
        'stroke-width="1.5" stroke-linejoin="round"/>'
    ),
    "file_save": (
        '<path d="M5 4h11l3 3v13H5z" fill="{c}" fill-opacity="0.18"/>'
        '<path d="M5 4h11l3 3v13H5z" fill="none" stroke="{c}" stroke-width="1.5" stroke-linejoin="round"/>'
        '<rect x="8" y="4" width="7" height="5" rx="0.5" fill="none" stroke="{c}" stroke-width="1.4"/>'
        '<rect x="7.5" y="13" width="9" height="6" rx="0.5" fill="{c}" fill-opacity="0.25"/>'
    ),
    "zoom_in": (
        '<circle cx="10.5" cy="10.5" r="6.5" fill="{c}" fill-opacity="0.16"/>'
        '<circle cx="10.5" cy="10.5" r="6.5" fill="none" stroke="{c}" stroke-width="1.6"/>'
        '<path d="M10.5 7.5v6M7.5 10.5h6" stroke="{c}" stroke-width="1.5" stroke-linecap="round"/>'
        '<path d="M15.2 15.2L20 20" stroke="{c}" stroke-width="1.8" stroke-linecap="round"/>'
    ),
    "zoom_reset": (
        '<circle cx="12" cy="12" r="7" fill="{c}" fill-opacity="0.16"/>'
        '<circle cx="12" cy="12" r="7" fill="none" stroke="{c}" stroke-width="1.5"/>'
        '<circle cx="12" cy="12" r="2.2" fill="{c}"/>'
    ),
}


def _render_pixmap(name: str, color: str, size: int) -> QPixmap:
    body = _ICON_BODIES[name].format(c=color)
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pixmap = QPixmap(QSize(size, size))
    # 실측 버그: fill(0)은 투명이 아니라(정수 0은 QColor로 암묵변환되며 검정) 불투명
    # 검은 사각형이 됨 — Qt.GlobalColor.transparent를 명시해야 실제로 투명해진다.
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    return pixmap


def get_icon(name: str, off_color: str, on_color: str, size: int = 22) -> QIcon:
    """`name`(_ICON_BODIES 키)의 듀오톤 아이콘을 만든다. `off_color`/`on_color`는 각각
    평상시(QIcon.State.Off)·체크됐을 때(State.On) 색 — 체크 시 배경이 강조색으로 바뀌는
    QToolButton(theme.py의 `QToolBar QToolButton:checked`)과 짝을 맞추려면 on_color를
    보통 그 테마의 accent_ink(강조색 배경 위에서 읽히는 색)로 넘긴다. Qt가 버튼의
    checked 상태에 따라 두 픽스맵 중 하나를 자동으로 골라 그린다."""
    icon = QIcon()
    icon.addPixmap(_render_pixmap(name, off_color, size), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(_render_pixmap(name, on_color, size), QIcon.Mode.Normal, QIcon.State.On)
    return icon
