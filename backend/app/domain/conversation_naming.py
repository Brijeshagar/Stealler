"""Deterministic and interpretation-assisted 3-7 word conversation naming."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from app.core.types import ConversationMode
from app.retrieval.contracts import QueryInterpretation

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._'-]*")

_LEADING_BOILERPLATE = (
    re.compile(r"^(?:can|could|would|will)\s+you\s+(?:please\s+)?", re.IGNORECASE),
    re.compile(r"^please\s+", re.IGNORECASE),
    re.compile(r"^help\s+me\s+(?:to\s+)?", re.IGNORECASE),
    re.compile(r"^i\s+(?:want|need)\s+to\s+", re.IGNORECASE),
    re.compile(r"^(?:tell\s+me\s+(?:about\s+)?|explain\s+(?:why|how|what|the\s+)?)", re.IGNORECASE),
    re.compile(r"^(?:what|why|how|when|where|which)\s+(?:are|is|do|does|did|can|should|would)\s+(?:the\s+)?", re.IGNORECASE),
    re.compile(r"^(?:generate\s+and\s+rank\s+(?:three|3|several|distinct)?\s*(?:distinct\s+)?(?:applications|ideas)\s+(?:of|for)\s+(?:the\s+)?)", re.IGNORECASE),
    re.compile(r"^(?:generate\s+and\s+rank|generate\s+ideas\s+(?:for|about|on)|generate|brainstorm|rank|list|describe|summarize|compare)\s+(?:the\s+)?", re.IGNORECASE),
)

_EDGE_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does",
    "for", "from", "how", "i", "in", "into", "is", "it", "me", "my", "of",
    "on", "or", "our", "please", "some", "tell", "that", "the", "their",
    "them", "these", "this", "those", "to", "what", "when", "where", "which",
    "who", "why", "with", "would", "you", "your",
}

_GENERIC_INTERPRETATION_TERMS = {
    "unspecified", "none", "n/a", "general", "research", "decision", "creative",
    "understand", "understanding", "explanation", "question", "request", "answer",
    "user", "information", "knowledge", "topic", "topics",
}

_LOWERCASE_MIDDLE_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "via", "vs", "with"}


def _format_token(token: str, *, is_first: bool) -> str:
    cleaned = token.strip(".,!?;:\"'()[]{}")
    if not cleaned:
        return ""
    # Preserve domains, numbers/units, and existing all-caps/mixed acronyms cleanly.
    if "." in cleaned or any(ch.isupper() for ch in cleaned[1:]) or cleaned.isupper() and len(cleaned) > 1:
        return cleaned
    lowered = cleaned.lower()
    if not is_first and lowered in _LOWERCASE_MIDDLE_WORDS:
        return lowered
    return lowered.capitalize()


def _trim_edge_stopwords(words: list[str], *, min_keep: int = 3) -> list[str]:
    result = list(words)
    while len(result) > min_keep and result[0].lower() in _EDGE_STOPWORDS:
        result.pop(0)
    while len(result) > min_keep and result[-1].lower() in _EDGE_STOPWORDS:
        result.pop()
    return result


def _finalize_words(words: list[str], mode: ConversationMode, *, max_words: int = 7) -> str:
    cleaned = [w.strip(".,!?;:\"'()[]{}") for w in words]
    cleaned = [w for w in cleaned if w]
    cleaned = _trim_edge_stopwords(cleaned, min_keep=2)

    if not cleaned:
        return "Idea Studio Session" if mode == ConversationMode.IDEAS else "Knowledge Base Chat"

    if len(cleaned) == 1:
        cleaned.extend(["Use", "Case", "Ideas"] if mode == ConversationMode.IDEAS else ["Topic", "Overview"])
    elif len(cleaned) == 2:
        cleaned.append("Ideas" if mode == ConversationMode.IDEAS else "Overview")

    selected = cleaned[:max_words]
    selected = _trim_edge_stopwords(selected, min_keep=3)
    if len(selected) < 3:
        selected = cleaned[:min(3, len(cleaned))]

    formatted = [_format_token(tok, is_first=(index == 0)) for index, tok in enumerate(selected)]
    formatted = [tok for tok in formatted if tok]
    title = " ".join(formatted)[:76].strip()
    if not title:
        return "Idea Studio Session" if mode == ConversationMode.IDEAS else "Knowledge Base Chat"
    return title


def _url_hint_words(text: str) -> list[str]:
    words: list[str] = []
    for raw_url in _URL_RE.findall(text):
        parsed = urlparse(raw_url.rstrip(".,);!?"))
        host = (parsed.netloc or "").removeprefix("www.")
        if host:
            words.append(host)
        for segment in parsed.path.split("/"):
            parts = [part for part in re.split(r"[-_]+", segment) if part and part.lower() not in {"watch", "help", "shorts"}]
            words.extend(parts[:3])
        if words:
            break
    return words


def generate_fallback_title(content: str, mode: ConversationMode) -> str:
    """Create a deterministic 3-7 word title from the first user message without an LLM call."""
    raw = " ".join((content or "").strip().split())
    without_urls = _URL_RE.sub(" ", raw)
    stripped = " ".join(without_urls.split())
    for pattern in _LEADING_BOILERPLATE:
        updated = pattern.sub("", stripped).strip()
        if updated:
            stripped = updated
    # Re-run once in case two boilerplate layers stacked (e.g. "Can you explain why...").
    for pattern in _LEADING_BOILERPLATE:
        updated = pattern.sub("", stripped).strip()
        if updated:
            stripped = updated

    words = _WORD_RE.findall(stripped)
    if not words:
        url_words = _url_hint_words(raw)
        if url_words:
            suffix = ["Ideas"] if mode == ConversationMode.IDEAS else ["Source", "Notes"]
            return _finalize_words(url_words[:4] + suffix, mode)
    return _finalize_words(words, mode)


def generate_title_from_interpretation(
    content: str,
    interpretation: QueryInterpretation | None,
    mode: ConversationMode,
) -> str:
    """Reuse existing query-understanding output for a concise 3-7 word title, falling back deterministically."""
    if interpretation is None:
        return generate_fallback_title(content, mode)

    candidates: list[str] = []
    seen_lower: set[str] = set()

    def add_phrase(phrase: str | None) -> None:
        if not phrase:
            return
        cleaned = _URL_RE.sub(" ", phrase).strip()
        for pattern in _LEADING_BOILERPLATE:
            cleaned = pattern.sub("", cleaned).strip()
        for token in _WORD_RE.findall(cleaned):
            low = token.lower()
            if low in _GENERIC_INTERPRETATION_TERMS or low in seen_lower:
                continue
            seen_lower.add(low)
            candidates.append(token)

    add_phrase(interpretation.main_topic)
    if len(candidates) < 4:
        for topic in interpretation.topics:
            add_phrase(topic)
            if len(candidates) >= 5:
                break
    if len(candidates) < 3:
        add_phrase(interpretation.intent)
    if len(candidates) < 3:
        for entity in interpretation.entities:
            add_phrase(entity)
            if len(candidates) >= 4:
                break

    meaningful = [w for w in candidates if w.lower() not in _EDGE_STOPWORDS]
    if len(meaningful) < 2:
        return generate_fallback_title(content, mode)

    if mode == ConversationMode.IDEAS and "ideas" not in seen_lower and len(candidates) <= 5:
        candidates.append("Ideas")

    return _finalize_words(candidates, mode)
