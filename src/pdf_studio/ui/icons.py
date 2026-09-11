from __future__ import annotations

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# 아이콘 스타일 = 듀오톤(라운드7, 2026-09-10) — 옅은 면(fill-opacity 낮음) + 진한 선(stroke)
# 두 겹. 라운드8(같은 날 후속)에서 개별 아이콘에 실사용 의미를 더 실어달라는 요청(실제
# 텍스트에 밑줄·취소선을 긋기, 사각형은 항상 빨강, 하이라이트류는 코랄 포인트 등)을
# 반영 — ~/.claude/design-system/projects/pdf-studio.md 라운드8 참조.
#
# 색은 SVG에 하드코딩하지 않는다(테마 3종을 따라가야 하므로, theme.py 참조) — 템플릿은
# 네임드 플레이스홀더를 쓴다:
#   {c}  = 기본(ink) 색 — 대부분의 아이콘이 이것만 씀
#   {a}  = 강조(accent) 색 — 하이라이트·자유영역처럼 "코랄 포인트"가 의미 있는 아이콘 전용.
#          체크(on) 상태에선 배경이 이미 강조색으로 꽉 차므로 accent 대신 ink_on을 넘겨
#          대비를 유지한다(get_icon 참조).
#   {bg} = 패널/배경색 — "구성"(페이지 스택) 아이콘의 뒷장이 앞장에 가려진 것처럼 보이게
#          "지우는" 용도(실제 그 자리 배경과 같은 색으로 덮어 구멍처럼 보이게 함).
#   {r}  = 고정 빨강 — 사각형 도구 전용(테마 무관, 실제 사각형 주석 기본색도 빨강으로
#          맞춤(document.py `_SHAPE_COLOR`), 아이콘만 따로 놀지 않게).
SHAPE_RED = "#d64545"

_ICON_BODIES: dict[str, str] = {
    "select": (
        '<path d="M5 3 L5 19 L9.3 15.3 L12 20.5 L14.7 19 L12 13.9 L17.8 13.6 Z" '
        'fill="{c}" fill-opacity="0.18"/>'
        '<path d="M5 3 L5 19 L9.3 15.3 L12 20.5 L14.7 19 L12 13.9 L17.8 13.6 Z" '
        'fill="none" stroke="{c}" stroke-width="1.5" stroke-linejoin="round"/>'
    ),
    "highlight": (
        # 실제로 칠해지는 부분(마크)만 강조색 — 펜 본체는 ink 그대로(2026-09-10 요청).
        # 실측 2차 피드백: 끝이 너무 둥글어(rx 1.1) 알약처럼 보였음 — 형광펜으로 그은
        # 두꺼운 직선에 가깝게 폭을 넓히고 끝을 덜 둥글렸다.
        # 3차 피드백: 마커 도구 자체 길이만큼 안 길어 보임 — 폭을 마커의 가로 폭에
        # 맞춰 더 늘렸다(9.5→17).
        '<rect x="2" y="19.3" width="17" height="2.8" rx="0.6" fill="{a}"/>'
        '<path d="M14.2 4.8l5 5L11 18l-6 1 1-6z" fill="{c}" fill-opacity="0.18"/>'
        '<path d="M14.2 4.8l5 5L11 18l-6 1 1-6z" fill="none" stroke="{c}" '
        'stroke-width="1.5" stroke-linejoin="round"/>'
    ),
    "freeform_highlight": (
        # 안쪽 면만 연한 강조색, 테두리(점선)는 ink(2026-09-10 요청).
        '<rect x="4" y="6" width="16" height="12" rx="3" fill="{a}" fill-opacity="0.3"/>'
        '<rect x="4" y="6" width="16" height="12" rx="3" fill="none" stroke="{c}" '
        'stroke-width="1.5" stroke-dasharray="2.8 2.4"/>'
    ),
    "shape": (
        # 채움 없이 빨강 테두리만(2026-09-10 요청, 테마 무관 고정 — 실제 사각형 주석
        # 기본색도 빨강으로 맞춤). on/off 상태 구분 없이 항상 같은 빨강을 쓴다(get_icon).
        '<rect x="4" y="5" width="16" height="14" rx="2" fill="none" stroke="{r}" stroke-width="1.8"/>'
    ),
    "arrow": (
        # 대각선 + 열린 화살촉(§4-7 상호작용 재검토, 화살표 신규 — 2026-09-10). 실제
        # 주석의 fitz PDF_ANNOT_LE_OPEN_ARROW 모양과 맞춰 채움 없는 V자로 그린다.
        '<path d="M5 19L18 6" stroke="{c}" stroke-width="1.8" stroke-linecap="round"/>'
        '<path d="M9.5 6H18V14.5" fill="none" stroke="{c}" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "underline": (
        # 실제 글자(가)에 밑줄을 그어 보여준다(2026-09-10 요청, 참고 이미지 반영).
        '<text x="3.5" y="17.5" font-family="\'Noto Sans KR\',sans-serif" font-size="15" '
        'font-weight="700" fill="{c}">가</text>'
        '<rect x="3.5" y="19" width="15" height="2" rx="1" fill="{c}"/>'
    ),
    "strikeout": (
        # 실측 2차 피드백: 취소선 글자가 밑줄판보다 작게 느껴지고 아래쪽 여백이 커
        # 보였음 — 글자를 키우고(15→17) 기준선을 살짝 내려 세로 공간을 더 채운다.
        '<text x="3.2" y="19" font-family="\'Noto Sans KR\',sans-serif" font-size="17" '
        'font-weight="700" fill="{c}">가</text>'
        '<rect x="2.8" y="12.1" width="17" height="2.2" rx="1.1" fill="{c}"/>'
    ),
    "ink": (
        # 펜 끝에서 흘러나온 곡선 자취를 더해 "자유로운 필기"라는 느낌을 준다
        # (2026-09-10 요청). 실측: 굵기 1.3·불투명도 0.45로는 20px에서 거의 안 보여서
        # (스크린샷으로 확인) 굵기·불투명도를 키우고 궤적을 펜촉 쪽까지 더 끌어왔다.
        # 2차 피드백: 여전히 짧아 보여 시작점을 더 왼쪽·아래로 빼 길이를 늘렸다.
        # 3차 피드백: 펜(마커 몸통) 길이만큼 길어야 한다는 요청 — 파동을 하나 더 추가해
        # 펜의 가로 폭(x=5~19)에 맞먹는 길이로 늘렸다.
        '<path d="M0.3 21.5c1.8-4 2.8 3.6 4.4-0.4s2.6-4.6 4.2-1.2s2.6 4.2 3.8 0.8" fill="none" '
        'stroke="{c}" stroke-width="1.9" stroke-linecap="round" stroke-opacity="0.75"/>'
        '<path d="M5 19l1-4L16 5l3 3L9 18l-4 1z" fill="{c}" fill-opacity="0.18"/>'
        '<path d="M5 19l1-4L16 5l3 3L9 18l-4 1z" fill="none" stroke="{c}" '
        'stroke-width="1.5" stroke-linejoin="round"/>'
    ),
    "freetext": (
        # 안에 T 기호를 넣어 "텍스트"를 바로 알아보게 한다(2026-09-10 요청).
        '<rect x="4" y="5" width="16" height="14" rx="2" fill="{c}" fill-opacity="0.18"/>'
        '<rect x="4" y="5" width="16" height="14" rx="2" fill="none" stroke="{c}" stroke-width="1.5"/>'
        '<path d="M8.5 9.5h7M12 9.5v6" stroke="{c}" stroke-width="1.8" stroke-linecap="round"/>'
    ),
    "note": (
        # 핀으로 꽂힌 메모지(2026-09-10 요청, 기존 말풍선 모양에서 교체).
        '<g transform="rotate(-8 12 13)">'
        '<rect x="6" y="6" width="12" height="14" rx="1.5" fill="{c}" fill-opacity="0.18"/>'
        '<rect x="6" y="6" width="12" height="14" rx="1.5" fill="none" stroke="{c}" stroke-width="1.4"/>'
        '<path d="M9 11h6M9 15h4" stroke="{c}" stroke-width="1.2" stroke-linecap="round"/>'
        "</g>"
        '<circle cx="12.3" cy="4.6" r="2" fill="{c}"/>'
        '<path d="M12.3 6.4v2.2" stroke="{c}" stroke-width="1.3" stroke-linecap="round"/>'
    ),
    "stamp": (
        # 후보 b(실제 도장 옆모습) 확정 후 사용자 제공 참고 이미지로 재조정(2026-09-10)
        # — 손잡이 링 + 곡선 목(고블릿 실루엣) + 결무늬 있는 받침대 + 바닥의 "찍힌 자국"
        # 두 줄. 찍힌 자국만 코랄(강조색) — 하이라이트·자유영역과 같은 "코랄 포인트" 패턴.
        # 2차 피드백: 아래쪽 여백이 커 보임 — 받침대를 키우고 찍힌 자국을 바닥 쪽으로
        # 내려 전체 구성이 24px 세로를 더 고르게 채우게 했다.
        '<circle cx="12" cy="3.6" r="1.6" fill="none" stroke="{c}" stroke-width="1.4"/>'
        '<path d="M9.8 5.1c-1 1.9-1 3.9 0.3 5.7h3.8c1.3-1.8 1.3-3.8 0.3-5.7" '
        'fill="{c}" fill-opacity="0.18"/>'
        '<path d="M9.8 5.1c-1 1.9-1 3.9 0.3 5.7h3.8c1.3-1.8 1.3-3.8 0.3-5.7" '
        'fill="none" stroke="{c}" stroke-width="1.4" stroke-linejoin="round"/>'
        '<rect x="5" y="10.8" width="14" height="5.6" rx="2.4" fill="{c}" fill-opacity="0.18"/>'
        '<rect x="5" y="10.8" width="14" height="5.6" rx="2.4" fill="none" stroke="{c}" stroke-width="1.5"/>'
        '<path d="M6.6 12.9h8.6M6.6 14.9h6.4" stroke="{c}" stroke-width="1" stroke-opacity="0.5" '
        'stroke-linecap="round"/>'
        '<path d="M3.5 20h7.3M13.2 20h7.3" stroke="{a}" stroke-width="1.8" stroke-linecap="round"/>'
    ),
    "notes_list": (
        # I1(라인) 스타일로 통일(2026-09-10 요청) — 배경 채움 없이 순수 선+점만.
        '<circle cx="6" cy="7" r="1" fill="{c}"/>'
        '<circle cx="6" cy="12" r="1" fill="{c}"/>'
        '<circle cx="6" cy="17" r="1" fill="{c}"/>'
        '<path d="M10 7h9M10 12h9M10 17h9" stroke="{c}" stroke-width="1.6" stroke-linecap="round"/>'
    ),
    "pages": (
        # I1(라인) 스타일로 통일(2026-09-10 요청) — 뒷장은 {bg}(패널색)로 "지워서" 앞장에
        # 가려진 것처럼 보이게 하고 옅은 테두리만 남긴다(뭉개짐 방지, 라운드7 폴리시 유지).
        '<rect x="8" y="2" width="12" height="15" rx="1.8" fill="{bg}"/>'
        '<rect x="8" y="2" width="12" height="15" rx="1.8" fill="none" stroke="{c}" '
        'stroke-width="1.3" stroke-opacity="0.55"/>'
        '<rect x="5" y="4" width="12" height="15" rx="1.8" fill="{bg}"/>'
        '<rect x="5" y="4" width="12" height="15" rx="1.8" fill="none" stroke="{c}" stroke-width="1.6"/>'
    ),
    "toolbar_compact": (
        # 도구줄 축소 토글(§3-1 라운드11 A3, 지금 보통 크기 → 누르면 축소). 실측
        # 피드백 2차(2026-09-11) — 1차 시도는 코너 꺾쇠+대각선만으로 방향을 나타내려
        # 했는데 화살촉이 없어 "펼치기"와 시각적으로 거의 구분이 안 됐다(둘 다 그냥
        # 사각형 네 귀퉁이 모양으로 보임). 업계 표준 "압축(compress)" 아이콘 — 꺾쇠가
        # 중앙 쪽에 있고 거기서 선이 모서리로 뻗어나간다 — 로 바꿔 "펼치기"(모서리에
        # 꺾쇠) 아이콘과 형태 자체가 다르게 만들었다.
        '<path d="M9 3v3a3 3 0 0 1-3 3H3M15 3v3a3 3 0 0 0 3 3h3'
        'M9 21v-3a3 3 0 0 0-3-3H3M15 21v-3a3 3 0 0 1 3-3h3" '
        'fill="none" stroke="{c}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "toolbar_expand": (
        # 위 아이콘의 반대 상태(지금 축소돼 있음, 누르면 원래 크기로) — 꺾쇠가 모서리에
        # 있는 표준 "전체화면/펼치기" 모양(compress 아이콘과 형태가 뚜렷이 다름).
        '<path d="M3 9V3h6M21 9V3h-6M3 15v6h6M21 15v6h-6" '
        'fill="none" stroke="{c}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "chevron_left": (
        # 패널 접기 손잡이(§3-1 라운드11 B1) — 유니코드 "❮"이 폰트에 따라 너무 가늘게
        # 나와(실측 피드백) 다른 아이콘과 같은 굵은 선 스타일로 교체.
        '<path d="M14.5 4.5L7 12l7.5 7.5" fill="none" stroke="{c}" stroke-width="2.4" '
        'stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "chevron_right": (
        '<path d="M9.5 4.5L17 12l-7.5 7.5" fill="none" stroke="{c}" stroke-width="2.4" '
        'stroke-linecap="round" stroke-linejoin="round"/>'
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


def _render_pixmap(body: str, size: int, **fmt: str) -> QPixmap:
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'.format(**fmt)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pixmap = QPixmap(QSize(size, size))
    # 실측 버그(라운드7): fill(0)은 투명이 아니라 불투명 검정(정수 0이 QColor로 암묵
    # 변환됨) — Qt.GlobalColor.transparent를 명시해야 실제로 투명해진다.
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    return pixmap


def get_icon(
    name: str,
    *,
    ink_off: str,
    ink_on: str,
    accent: str,
    panel: str,
    size: int = 22,
) -> QIcon:
    """`name`(_ICON_BODIES 키)의 듀오톤 아이콘을 만든다.

    - `ink_off`/`ink_on` — 평상시(State.Off)·체크됐을 때(State.On)의 기본 색. 체크 시
      배경이 강조색으로 꽉 차는 QToolButton과 짝을 맞추려면 ink_on은 보통 그 테마의
      accent_ink(강조색 배경 위에서 읽히는 색)를 넘긴다.
    - `accent` — 하이라이트·자유영역처럼 "코랄(강조색) 포인트"가 의미 있는 아이콘의
      {a} 자리. On 상태에선 accent 대신 ink_on을 써서(아래) 강조색 배경과 안 섞이게 한다.
    - `panel` — "구성" 아이콘의 뒷장을 지우는 배경색(그 아이콘이 놓일 자리의 실제
      배경과 같은 색이어야 자연스럽다 — 레일 배경은 항상 theme.panel).
    - `{r}`(고정 빨강)은 인자로 안 받는다 — SHAPE_RED 상수를 그대로 쓴다(테마 무관).
    """
    icon = QIcon()
    body = _ICON_BODIES[name]
    off_pixmap = _render_pixmap(body, size, c=ink_off, a=accent, bg=panel, r=SHAPE_RED)
    on_pixmap = _render_pixmap(body, size, c=ink_on, a=ink_on, bg=panel, r=SHAPE_RED)
    icon.addPixmap(off_pixmap, QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(on_pixmap, QIcon.Mode.Normal, QIcon.State.On)
    return icon
