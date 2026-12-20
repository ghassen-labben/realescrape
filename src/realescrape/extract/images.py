from __future__ import annotations

import io
from typing import Protocol

from PIL import Image

_U64_MASK = (1 << 64) - 1
_SIGN_BIT = 1 << 63


class OCRProviderProtocol(Protocol):
    def extract_text(self, image_bytes: bytes) -> str: ...


def unsigned_to_signed_int64(value: int) -> int:
    masked = value & _U64_MASK
    return masked - (1 << 64) if masked >= _SIGN_BIT else masked


def compute_dhash_int64(image_bytes: bytes) -> int:
    """Compute a 64-bit difference hash (dHash) stored as signed PostgreSQL BIGINT."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        gray = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
        pixels = list(gray.get_flattened_data())
    bits = 0
    for row in range(8):
        offset = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
    return unsigned_to_signed_int64(bits)


def hamming_distance_int64(hash_a: int, hash_b: int) -> int:
    return ((hash_a & _U64_MASK) ^ (hash_b & _U64_MASK)).bit_count()


def run_ocr_if_needed(
    *,
    has_phone: bool,
    image_bytes_list: list[bytes],
    ocr_provider: OCRProviderProtocol | None = None,
) -> str:
    """Run OCR selectively only when text lacks phone/agency watermark signals."""
    if has_phone or ocr_provider is None or not image_bytes_list:
        return ""
    texts: list[str] = []
    for raw in image_bytes_list:
        extracted = ocr_provider.extract_text(raw).strip()
        if extracted:
            texts.append(extracted)
    return "\n".join(texts)
