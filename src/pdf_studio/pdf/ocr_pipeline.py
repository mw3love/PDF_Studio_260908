"""스캔본 페이지 OCR 텍스트 추출 — M6a(PRD §4-5, §8-1).

M6a는 게이트웨이 비전 LLM(gemini-3.5-flash)의 텍스트만 쓴다. 좌표(bbox)는 요구하지
않는다 — §4-5 실측(2026-09-08)에서 이 LLM의 bbox가 체계적으로 부정확함(페이지
하단일수록 y오차가 누적돼 −75px까지 벌어짐, 글자 높이 ~50px보다 커서 다른 줄을
잘못 칠할 정도)이 확인돼 있다. 정확한 좌표는 M6b(Tesseract)가 공급한다.

게이트웨이 호출은 `jbnu-gateway` 스킬의 `_gw.py`(BASE URL·헤더·키 로딩)와 같은 방식을
그대로 따르되, 그 스킬엔 chat/completions 스크립트가 없다(§8-1에 이미 명시된 사실 —
"이 프로젝트에서 직접 호출하거나 스킬에 스크립트를 추가해야 한다") — 이 프로젝트가
게이트웨이 스킬 설치 위치(~/.claude/skills)에 의존하지 않게 이 파일 안에 자급자족으로
넣었다.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import fitz

# §8-1 실측 그대로 — 게이트웨이 베이스·인증 방식·Cloudflare가 기본 Python UA를 막는다는
# 사실까지 jbnu-gateway 스킬의 _gw.py와 동일.
_GATEWAY_BASE = "https://factchat-cloud.mindlogic.ai/v1/gateway"
_GATEWAY_MODEL = "gemini-3.5-flash"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# §4-5 실측에 쓰인 해상도 그대로 — 임의로 높이면 토큰·비용이 늘고, 이 값으로 정확도를
# 실측해 둔 근거를 벗어난다.
_RENDER_DPI = 200.0

_OCR_PROMPT = (
    "이 이미지는 스캔한 문서 페이지다. 보이는 모든 텍스트를 줄바꿈을 유지해서 그대로 "
    "옮겨 적어라. 설명·요약·마크다운 기호 없이 텍스트만 출력하라."
)


class GatewayError(Exception):
    """게이트웨이 호출 실패(키 없음·네트워크·HTTP·응답 형식) — 호출자는 이 페이지를
    "검색 안 됨"으로 처리하면 된다(검색 자체가 죽으면 안 되므로 예외를 문서 레벨까지
    전파하지 않는다 — document.py의 호출부가 삼킨다)."""


def _load_gateway_key() -> str | None:
    """jbnu-gateway 스킬의 `_gw.py`와 같은 순서: 환경변수 우선, 그다음 `.secrets` 파일.
    키가 없으면 None을 반환한다(스킬처럼 sys.exit하지 않는다 — 검색 도중 호출되므로
    앱을 죽이면 안 된다)."""
    key = os.environ.get("JBNU_GATEWAY_API_KEY", "").strip()
    if key:
        return key
    key_file = Path.home() / ".claude" / ".secrets" / "jbnu-gateway.key"
    if key_file.exists():
        lines = key_file.read_text(encoding="utf-8").splitlines()
        if lines and lines[0].strip():
            return lines[0].strip()
    return None


def is_scanned_page(page: "fitz.Page") -> bool:
    """추출 가능한 텍스트가 없고 이미지가 있으면 스캔본으로 간주한다. 텍스트도 이미지도
    없는 빈 페이지는 스캔본이 아니다로 취급(검색할 것 자체가 없으므로 OCR을 호출할
    이유가 없다)."""
    if page.get_text().strip():
        return False
    return bool(page.get_images())


def render_page_data_uri(page: "fitz.Page", dpi: float = _RENDER_DPI) -> str:
    """게이트웨이 비전 입력 형식(§8-1 실측: `data:image/png;base64,...`)으로 페이지를
    렌더링한다."""
    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    encoded = base64.b64encode(pix.tobytes("png")).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def extract_text_via_gateway(data_uri: str, timeout: float = 120.0) -> str:
    """게이트웨이 비전 LLM으로 이미지의 텍스트를 그대로 추출한다(§8-1 실측 호출 형식).
    실패하면 GatewayError를 던진다 — 호출자가 페이지별로 처리한다."""
    key = _load_gateway_key()
    if not key:
        raise GatewayError(
            "게이트웨이 API 키를 찾을 수 없음 "
            "(환경변수 JBNU_GATEWAY_API_KEY 또는 ~/.claude/.secrets/jbnu-gateway.key)"
        )
    body = {
        "model": _GATEWAY_MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _OCR_PROMPT},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }
        ],
    }
    req = urllib.request.Request(
        _GATEWAY_BASE + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "User-Agent": _USER_AGENT,
            "Accept": "*/*",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")
        raise GatewayError(f"게이트웨이 HTTP {exc.code}: {exc.reason} — {body_text}") from exc
    except urllib.error.URLError as exc:
        raise GatewayError(f"게이트웨이 네트워크 오류: {exc.reason}") from exc
    try:
        return payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise GatewayError(f"게이트웨이 응답 형식이 예상과 다름: {payload}") from exc
