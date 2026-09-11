from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Theme:
    id: str
    label: str
    bg: str
    panel: str
    ink: str
    ink_muted: str
    accent: str
    accent_ink: str
    border: str


# design-bakeoff 라운드6(2026-09-10, ~/.claude/design-system/projects/pdf-studio.md) 확정
# 토큰 — 라이브 CSS 아티팩트(f18bd7ba)에서 세 안 전부 "좋음" 판정을 받아 하나로 줄이지
# 않고 선택 가능한 테마로 냄("N개 다 좋다 → 가변값" 패턴, 라운드2와 동일). PDF 용지·주석
# 마킹 색(하이라이트·밑줄 등)은 테마와 무관하게 고정 — document.py/viewer_widget.py의
# 기존 상수 그대로 두고, 여기서 건드리는 건 앱 크롬(메뉴바·툴바·레일·패널·상태바)뿐이다.
THEMES: dict[str, Theme] = {
    "coral": Theme(
        id="coral",
        label="코랄",
        bg="#f6f3ec",
        panel="#efe8db",
        ink="#2c2620",
        ink_muted="#89806f",
        accent="#da7756",
        accent_ink="#ffffff",
        border="#e1d8c8",
    ),
    "classic": Theme(
        id="classic",
        label="클래식",
        bg="#eef1f6",
        panel="#dde3eb",
        ink="#1e2733",
        ink_muted="#5f6b7d",
        accent="#2f6fed",
        accent_ink="#ffffff",
        border="#c6d0dd",
    ),
    "dark_amber": Theme(
        id="dark_amber",
        label="다크 앰버",
        bg="#1b1f27",
        panel="#242a34",
        ink="#e7e5df",
        ink_muted="#8d94a3",
        accent="#e0955c",
        accent_ink="#1b1f27",
        border="#333a46",
    ),
}

THEME_ORDER: list[str] = ["coral", "classic", "dark_amber"]
DEFAULT_THEME_ID = THEME_ORDER[0]

_active_theme_id = DEFAULT_THEME_ID


def get_active_theme() -> Theme:
    return THEMES[_active_theme_id]


def set_active_theme(theme_id: str) -> Theme:
    """전역 활성 테마를 바꾼다. 모르는 id는 기본 테마로 조용히 대체(설정 파일이 손상돼도
    앱이 죽지 않게 — view_state.py의 손상 파일 방어와 같은 원칙)."""
    global _active_theme_id
    _active_theme_id = theme_id if theme_id in THEMES else DEFAULT_THEME_ID
    return THEMES[_active_theme_id]


def next_theme_id(current_id: str) -> str:
    try:
        index = THEME_ORDER.index(current_id)
    except ValueError:
        index = -1
    return THEME_ORDER[(index + 1) % len(THEME_ORDER)]


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    value = hex_color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def build_stylesheet(theme: Theme) -> str:
    """앱 크롬 전용 QSS. 의도적으로 `QWidget`을 통째로 건드리지 않는다 — 그렇게 하면
    QGraphicsView(캔버스) 배경까지 스타일시트가 끼어들어 PdfViewerWidget.apply_canvas_theme()의
    setBackgroundBrush()와 레이어가 겹치므로, 크롬에 해당하는 위젯만 선택자로 콕 집는다."""
    return f"""
    QMainWindow {{ background: {theme.bg}; }}
    QMenuBar {{ background: {theme.bg}; color: {theme.ink}; border-bottom: 1px solid {theme.border}; }}
    QMenuBar::item {{ background: transparent; padding: 4px 10px; }}
    QMenuBar::item:selected {{ background: {theme.panel}; }}
    QMenu {{ background: {theme.panel}; color: {theme.ink}; border: 1px solid {theme.border}; }}
    QMenu::item:selected {{ background: {theme.accent}; color: {theme.accent_ink}; }}
    QMenu::item:disabled {{ color: {theme.ink_muted}; }}
    QToolBar {{ background: {theme.bg}; border: none; border-bottom: 1px solid {theme.border}; spacing: 2px; }}
    QToolBar QToolButton {{ color: {theme.ink}; background: transparent; border: 1px solid {theme.border}; border-radius: 6px; padding: 4px 8px; }}
    QToolBar QToolButton:hover {{ background: {theme.panel}; }}
    QToolBar QToolButton:checked {{ background: {theme.accent}; color: {theme.accent_ink}; border-color: {theme.accent}; }}
    QToolBar QLabel {{ color: {theme.ink}; }}
    QLabel#emptyStateLabel {{ color: {theme.ink_muted}; font-size: 14px; }}
    QStatusBar {{ background: {theme.panel}; color: {theme.ink_muted}; border-top: 1px solid {theme.border}; }}
    QToolButton#themeButton {{ color: {theme.ink}; padding: 4px 8px; border-radius: 6px; }}
    QToolButton#themeButton:hover {{ background: {theme.panel}; }}
    #modeRail {{ background: {theme.panel}; border-right: 1px solid {theme.border}; }}
    QStackedWidget#sidePanel {{ background: {theme.panel}; border-right: 1px solid {theme.border}; }}
    QStackedWidget#sidePanel QListWidget {{ background: {theme.panel}; color: {theme.ink}; border: none; }}
    QStackedWidget#sidePanel QListWidget::item:selected {{ background: {theme.accent}; color: {theme.accent_ink}; }}
    QSplitter::handle {{ background: {theme.border}; }}
    QToolButton#panelCollapseHandle {{
        background: {theme.panel}; color: {theme.ink_muted}; border: 1px solid {theme.border};
        border-radius: 4px;
    }}
    QToolButton#panelCollapseHandle:hover {{ background: {theme.accent}; color: {theme.accent_ink}; border-color: {theme.accent}; }}
    QLabel#panelHeader {{ color: {theme.ink_muted}; }}
    QLineEdit#globalSearchInput {{
        background: {theme.panel}; color: {theme.ink}; border: 1px solid {theme.border};
        border-radius: 6px; padding: 4px 10px;
    }}
    QLineEdit#globalSearchInput:hover {{ border-color: {theme.accent}; }}
    QLineEdit#globalSearchInput::placeholder {{ color: {theme.ink_muted}; }}
    """


def rail_button_style(theme: Theme) -> str:
    r, g, b = _hex_to_rgb(theme.accent)
    return f"""
    QToolButton {{ border: none; padding: 12px 4px; color: {theme.ink}; }}
    QToolButton:hover {{ background: {theme.bg}; }}
    QToolButton:checked {{ border-left: 3px solid {theme.accent}; background: rgba({r}, {g}, {b}, 0.12); }}
    """
