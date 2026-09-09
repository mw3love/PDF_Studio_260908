from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageFilter

# 국소 배경(그림자·조명 얼룩) 추정용 블러 반경 — PRD §4-4의 "적응 임계값" 의도를
# OpenCV 없이 Pillow+numpy만으로 구현한 것(이 앱의 확정 의존성엔 OpenCV가 없음, CLAUDE.md
# Tech Stack). 큰 가우시안 블러가 각 픽셀 주변의 "종이 밝기"를 근사하므로, 원본에서 그걸
# 빼면 국소 대비(=잉크 여부)만 남아 그림자·얼룩이 자연히 흡수된다.
BACKGROUND_BLUR_RADIUS = 25
THRESHOLD_C = 12.0  # 국소 배경보다 이만큼 어두워야 잉크로 판정
ALPHA_GAIN = 3.0  # 대비→알파 증폭 — 단순 이진화보다 획 끝이 부드럽게 바램(PRD 문구)
CROP_MARGIN_PX = 4


class SignatureNotFoundError(Exception):
    """사진에서 임계값을 넘는 획을 하나도 찾지 못함 — 사진이 너무 흐리거나 빈 종이임."""


def extract_signature_png(photo_bytes: bytes) -> bytes:
    """종이에 그린 사인 사진 → 투명 배경 PNG (PRD §4-4 F3).

    사진 → 그레이스케일 → (국소 배경 대비) 적응 임계값 → 알파 스케일 → 여백 크롭.
    RGB는 항상 검정(0,0,0)으로 추출한다 — 색 치환은 tint_png()가 별도로 맡는다(배치
    시점에 고르는 설계, CLAUDE.md M5 결정).
    """
    img = Image.open(io.BytesIO(photo_bytes)).convert("L")
    arr = np.asarray(img, dtype=np.float64)
    local_bg = np.asarray(img.filter(ImageFilter.GaussianBlur(BACKGROUND_BLUR_RADIUS)), dtype=np.float64)

    diff = local_bg - arr  # 양수면 주변보다 어두움(=잉크 후보), 그림자는 국소 배경도 같이 낮아져 diff가 안 뜸
    mask = diff > THRESHOLD_C
    alpha = np.clip(diff * ALPHA_GAIN, 0, 255)
    alpha[~mask] = 0
    alpha_u8 = alpha.astype(np.uint8)

    ys, xs = np.where(alpha_u8 > 0)
    if len(xs) == 0:
        raise SignatureNotFoundError("사진에서 사인 선을 찾지 못함 — 더 또렷한 사진으로 다시 시도할 것")

    height, width = arr.shape
    x0 = max(int(xs.min()) - CROP_MARGIN_PX, 0)
    x1 = min(int(xs.max()) + CROP_MARGIN_PX, width)
    y0 = max(int(ys.min()) - CROP_MARGIN_PX, 0)
    y1 = min(int(ys.max()) + CROP_MARGIN_PX, height)

    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[..., 3] = alpha_u8
    cropped = rgba[y0:y1, x0:x1]

    out = Image.fromarray(cropped, mode="RGBA")
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def tint_png(png_bytes: bytes, rgb: tuple[int, int, int] | None) -> bytes:
    """RGB 채널만 치환하고 알파(획 모양)는 그대로 유지한다(PRD "잉크 색 치환").

    rgb가 None이면 원본을 그대로 돌려준다(=등록된 원색 그대로, 보통 검정)."""
    if rgb is None:
        return png_bytes
    img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    arr = np.asarray(img).copy()
    arr[..., 0] = rgb[0]
    arr[..., 1] = rgb[1]
    arr[..., 2] = rgb[2]
    out = Image.fromarray(arr, mode="RGBA")
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def compose_stamp(png_bytes: bytes, *, opacity: float = 1.0, rotation: int = 0) -> bytes:
    """배치 직전 최종 합성 — 회전·투명도 적용(PRD "크기·회전·투명도 조절").

    크기는 여기서 다루지 않는다 — PdfDocument.add_annotation()이 insert_image()로
    배치 rect에 맞춰 그대로 늘려 넣으므로 크기 조절은 호출자가 rect로 표현한다."""
    img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    if rotation % 360 != 0:
        img = img.rotate(-rotation, expand=True, resample=Image.BICUBIC)
    if opacity < 1.0:
        arr = np.asarray(img).copy()
        factor = max(0.0, min(1.0, opacity))
        arr[..., 3] = (arr[..., 3].astype(np.float64) * factor).astype(np.uint8)
        img = Image.fromarray(arr, mode="RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
