"""Pure normalization; these functions never fetch URLs or read local files."""

import hashlib
import ipaddress
import unicodedata
from urllib.parse import urlsplit, urlunsplit


def normalize_content(content: str) -> str:
    """Preserve whitespace while standardizing line endings and Unicode to NFC."""
    return unicodedata.normalize("NFC", content.replace("\r\n", "\n").replace("\r", "\n"))


def content_hash(content: str) -> str:
    """SHA-256 of normalized UTF-8 text, independent of titles and metadata."""
    return hashlib.sha256(normalize_content(content).encode("utf-8")).hexdigest()


def canonicalize_url(url: str) -> str:
    """Conservative identity normalization, NOT an SSRF-safe fetching policy.

    Keep query order, path case, escaping, and trailing slashes: changing these
    can merge different resources. Fragments do not identify fetched content.
    """
    if any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in url):
        raise ValueError("URLs must not contain whitespace or control characters.")
    if "\\" in url:
        raise ValueError("Backslashes are not allowed in URLs.")
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            raise ValueError("Use an absolute HTTP or HTTPS URL.")
        if parts.username is not None or parts.password is not None:
            raise ValueError("Credentials must not be included in source URLs.")
        hostname = parts.hostname
        if ":" in hostname:
            hostname = f"[{ipaddress.IPv6Address(hostname).compressed}]"
        else:
            hostname = hostname.encode("idna").decode("ascii").lower()
        port = parts.port
    except (UnicodeError, ValueError) as error:
        raise ValueError("Invalid HTTP(S) source URL or embedded credentials.") from error
    scheme = parts.scheme.lower()
    if port is not None and not (scheme == "http" and port == 80 or scheme == "https" and port == 443):
        hostname = f"{hostname}:{port}"
    return urlunsplit((scheme, hostname, parts.path or "/", parts.query, ""))
