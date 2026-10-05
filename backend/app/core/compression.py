"""Lossless UTF-8 storage; compression never normalizes, truncates, or summarizes."""

import hashlib
import zlib
from dataclasses import dataclass

from app.core.errors import ContentIntegrityError

MAX_CONTENT_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class CompressedContent:
    payload: bytes
    algorithm: str
    uncompressed_bytes: int
    content_hash: str


def decompress_text(content: CompressedContent) -> str:
    """Validate a bounded, complete zlib stream and reconstruct the exact original text."""
    if content.algorithm != "zlib" or not 0 <= content.uncompressed_bytes <= MAX_CONTENT_BYTES:
        raise ContentIntegrityError("Unsupported compression metadata or content size.")
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(content.payload, content.uncompressed_bytes + 1)
        if (
            len(raw) != content.uncompressed_bytes or not decoder.eof
            or decoder.unused_data or decoder.unconsumed_tail
        ):
            raise ContentIntegrityError("Compressed text length or stream integrity check failed.")
        if hashlib.sha256(raw).hexdigest() != content.content_hash:
            raise ContentIntegrityError("Stored text SHA-256 verification failed.")
        return raw.decode("utf-8", errors="strict")
    except (zlib.error, UnicodeError):
        raise ContentIntegrityError("Stored text could not be decoded losslessly.") from None


def compress_text(text: str) -> CompressedContent:
    raw = text.encode("utf-8")
    if len(raw) > MAX_CONTENT_BYTES:
        raise ContentIntegrityError("Text exceeds the 64 MiB storage limit; nothing was truncated.")
    result = CompressedContent(
        payload=zlib.compress(raw, level=6), algorithm="zlib",
        uncompressed_bytes=len(raw), content_hash=hashlib.sha256(raw).hexdigest(),
    )
    if decompress_text(result) != text:
        raise ContentIntegrityError("Compression round-trip verification failed.")
    return result
