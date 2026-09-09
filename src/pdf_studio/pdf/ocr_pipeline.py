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
import csv
import difflib
import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import fitz
from PySide6.QtCore import QRectF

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


# ---- Tesseract OCR bbox (M6b, PRD §4-5 F4·§8-2) ----
#
# §8-2 실측(2026-09-08, 재측정 금지 — CLAUDE.md 참조): 필수 옵션 `-l kor+eng --psm 6` +
# 입력 300dpi(psm 기본값 3을 쓰면 92%→59%로 떨어짐). `fast` traineddata 채택(정확도차
# 0.6%p, 속도 1.6배). 이 파일의 상수는 그 실측값을 그대로 옮긴 것 — 바꾸려면 재실측부터.
_TESSERACT_LANG = "kor+eng"
_TESSERACT_PSM = "6"
_TESSERACT_DPI = 300.0

# bbox 신뢰도 임계값 — §4-5 실측 표의 conf=0(Modbus, dx -233) 같은 위치 이상치만 걸러내는
# 용도다. conf가 이보다 높아도 인식 텍스트 자체는 틀릴 수 있다(§4-5 "텍스트가 8% 틀림" —
# 그건 이 임계값이 푸는 문제가 아니라 M6c 하이브리드 정렬의 몫). 추정값: 실제 스캔 PDF로
# 재조정 필요(핸드오프 20260909-1013 "conf 임계값" 항목, 아직 미확정).
CONF_THRESHOLD = 30.0

# Tesseract는 render_mode=3(투명) 텍스트 삽입 시 base14 폰트로는 한글 인코딩이 안 되므로
# CJK 내장 폰트 별칭이 필요하다 — 합성 스캔 페이지로 실측: "korea-s"가 한글·영문·숫자
# 모두 정상 추출됨(render_mode=3이라 화면엔 어차피 안 보이므로 자간·모양은 무관, 필요한
# 건 올바른 유니코드 인코딩뿐).
_INVISIBLE_TEXT_FONT = "korea-s"

_APPDATA_TESSDATA_DIR = Path(os.environ.get("APPDATA", "")) / "PDF Studio" / "tessdata"


class TesseractError(Exception):
    """Tesseract 실행 실패(미설치·언어팩 없음·subprocess 오류) — 호출자는 이 페이지를
    "Tesseract bbox 없음"으로 처리하고 M6a 수준(게이트웨이 텍스트만)으로 폴백한다."""


@dataclass(frozen=True)
class TesseractWord:
    text: str
    conf: float
    rect: QRectF  # 페이지 로컬 pt 좌표 (search_for()와 같은 좌표계)


def find_tesseract_exe() -> Path | None:
    """설치된 tesseract.exe를 찾는다 — PATH 우선, 그다음 winget 기본 설치 경로
    (§8-2 실측: `C:\\Program Files\\Tesseract-OCR\\tesseract.exe`)."""
    on_path = shutil.which("tesseract")
    if on_path:
        return Path(on_path)
    default = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    if default.exists():
        return default
    return None


def find_tessdata_dir(tesseract_exe: Path) -> Path | None:
    """kor.traineddata가 있는 tessdata 디렉터리를 찾는다.

    실측(2026-09-09): 일반 사용자 권한으로 `Program Files\\Tesseract-OCR\\tessdata`에
    쓰기 시도 시 PermissionError(관리자 권한 필요) — §8-2가 안내하는 "kor.traineddata를
    별도로 받으라"는 절차 자체가 비관리자 사용자에게는 그대로 안 먹힐 수 있다는 뜻이다.
    그래서 기본 설치 위치 다음으로 앱 전용 쓰기 가능 위치(%APPDATA%\\PDF Studio\\tessdata,
    stamp_library.py와 같은 패턴)도 폴백으로 확인한다 — 여기 두면 관리자 권한 없이도
    한국어 OCR을 쓸 수 있다."""
    default_dir = tesseract_exe.parent / "tessdata"
    if (default_dir / "kor.traineddata").exists():
        return default_dir
    if (_APPDATA_TESSDATA_DIR / "kor.traineddata").exists():
        return _APPDATA_TESSDATA_DIR
    return None


@lru_cache(maxsize=1)
def is_tesseract_ready() -> bool:
    """바이너리 + 한국어 언어팩이 모두 갖춰졌는가. 세션 동안 한 번만 계산한다 —
    실행 도중 설치 상태가 바뀌는 경우는 다루지 않는다(문서를 다시 열면 새 프로세스이므로
    무관)."""
    exe = find_tesseract_exe()
    if exe is None:
        return False
    return find_tessdata_dir(exe) is not None


def run_tesseract_words(page: "fitz.Page", dpi: float = _TESSERACT_DPI) -> list[TesseractWord]:
    """페이지를 OCR해 단어별 (텍스트, conf, bbox)를 반환한다. bbox는 pt 좌표로 변환됨
    (§8-2 실측: TSV 출력의 word-level(레벨 5) 행만 쓰고, conf 필터는 호출자가 한다 —
    이 함수는 있는 그대로의 인식 결과를 다 돌려준다).

    Tesseract가 준비 안 됐거나 subprocess가 실패하면 TesseractError를 던진다 — 검색
    자체가 이 때문에 죽으면 안 되므로 호출자(PdfDocument)가 삼킨다."""
    exe = find_tesseract_exe()
    if exe is None:
        raise TesseractError("Tesseract 실행파일을 찾을 수 없음")
    tessdata_dir = find_tessdata_dir(exe)
    if tessdata_dir is None:
        raise TesseractError("한국어 언어팩(kor.traineddata)을 찾을 수 없음")

    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)

    with tempfile.TemporaryDirectory(prefix="pdf_studio_ocr_") as tmp_dir:
        input_png = Path(tmp_dir) / "page.png"
        output_base = Path(tmp_dir) / "page"
        pix.save(str(input_png))
        try:
            subprocess.run(
                [
                    str(exe),
                    str(input_png),
                    str(output_base),
                    "-l",
                    _TESSERACT_LANG,
                    "--psm",
                    _TESSERACT_PSM,
                    "--tessdata-dir",
                    str(tessdata_dir),
                    "tsv",
                ],
                capture_output=True,
                timeout=60,
                check=True,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise TesseractError(f"Tesseract 실행 실패: {exc}") from exc

        tsv_path = output_base.with_suffix(".tsv")
        try:
            tsv_text = tsv_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise TesseractError(f"Tesseract TSV 출력을 읽을 수 없음: {exc}") from exc

    scale = 72.0 / dpi
    words: list[TesseractWord] = []
    reader = csv.DictReader(tsv_text.splitlines(), delimiter="\t")
    for row in reader:
        if row.get("level") != "5":
            continue
        text = (row.get("text") or "").strip()
        if not text:
            continue
        try:
            conf = float(row["conf"])
            left, top, width, height = (
                float(row[key]) for key in ("left", "top", "width", "height")
            )
        except (KeyError, ValueError):
            continue
        rect = QRectF(left * scale, top * scale, width * scale, height * scale)
        words.append(TesseractWord(text=text, conf=conf, rect=rect))
    return words


# ---- 하이브리드 정렬 (M6c, PRD §4-5·§9) ----
#
# M6a(게이트웨이 텍스트, ~100% 정확·bbox 없음)와 M6b(Tesseract bbox, 정확한 위치·텍스트
# 8% 오류)를 문자 단위로 정렬해 두 결손을 동시에 메운다. `difflib.SequenceMatcher`(표준
# 라이브러리, 손안의 카드 원칙대로 새 의존성 없이 먼저 시도해 충분함을 확인) —
# Tesseract 단어를 공백으로 이어붙인 haystack과 LLM 텍스트를 정렬해, 두 텍스트가 문자
# 그대로 일치하는(=신뢰 가능한) 구간에 속한 단어만 matched=True로 표시한다. 부분
# 겹침(단어 일부만 일치)은 그 단어의 텍스트 자체가 LLM과 다르다는 뜻이므로 통째로
# 불신한다 — 정확한 하이라이트가 목표이므로 애매하면 버리는 쪽을 택함.
@dataclass(frozen=True)
class AlignedWord:
    word: TesseractWord
    matched: bool  # True = LLM 텍스트와 정렬 확인됨(텍스트 신뢰 가능)


def align_words_with_llm_text(words: list[TesseractWord], llm_text: str) -> list[AlignedWord]:
    """Tesseract 단어 목록을 LLM 텍스트와 정렬한다.

    llm_text가 비어 있으면(게이트웨이 실패) 정렬 자체가 불가능하므로 전부 matched=True로
    돌려준다 — M6b 수준(정렬 없이 Tesseract 원문 그대로 신뢰) 동작으로 자연 폴백해
    게이트웨이 장애가 검색 기능 자체를 M6a 이전 수준으로 퇴행시키지 않는다."""
    if not llm_text:
        return [AlignedWord(w, True) for w in words]
    if not words:
        return []

    pieces: list[str] = []
    spans: list[tuple[int, int]] = []
    cursor = 0
    for word in words:
        start = cursor
        pieces.append(word.text)
        cursor += len(word.text)
        spans.append((start, cursor))
        pieces.append(" ")
        cursor += 1
    haystack = "".join(pieces)

    matcher = difflib.SequenceMatcher(None, haystack, llm_text, autojunk=False)
    blocks = [b for b in matcher.get_matching_blocks() if b.size > 0]

    def is_covered(start: int, end: int) -> bool:
        return any(a <= start and end <= a + size for a, _b, size in blocks)

    return [AlignedWord(word, is_covered(s, e)) for word, (s, e) in zip(words, spans)]
