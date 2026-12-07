"""Lightweight conversational intent routing and clarification helpers."""

from __future__ import annotations

import re

from app.domain.conversation_schemas import ConversationContextMessage
from app.retrieval.contracts import QueryInterpretation

_GREETING_RE = re.compile(
    r"^\s*(?:hi+|hello+|hey+|good\s+(?:morning|afternoon|evening)|howdy|greetings|"
    r"thanks(?:\s+you)?|thank\s+you(?:\s+so\s+much)?|thx|bye|goodbye|"
    r"how\s+are\s+you(?:\s+doing)?)\s*(?:stealler\s*)?[!?.]*\s*$",
    re.IGNORECASE,
)
_THANKS_RE = re.compile(r"^\s*(?:thanks(?:\s+you)?|thank\s+you(?:\s+so\s+much)?|thx|bye|goodbye)\b", re.IGNORECASE)
_CAPABILITY_RE = re.compile(
    r"\b(?:what\s+can\s+(?:you|stealler)\s+(?:do|help(?:\s+with)?)|"
    r"how\s+can\s+(?:you|stealler)\s+help|what\s+are\s+your\s+(?:features|capabilities)|"
    r"how\s+do(?:es)?\s+stealler\s+work)\b",
    re.IGNORECASE,
)
_OFFER_TO_SHARE_RE = re.compile(
    r"(?:\bif\s+i\s+(?:share|give|send|tell|provide|paste|describe)\b|"
    r"\b(?:want|like|going|ready)\s+to\s+share\s+(?:some|a\s+few|my)?\s*"
    r"(?:ideas|notes|details|concepts|drafts)\b)",
    re.IGNORECASE,
)
_KNOWLEDGE_CUE_RE = re.compile(
    r"\b(?:what\s+(?:is|are|does|did|do)|why\s+(?:is|are|does|do)|explain|summarize|"
    r"according\s+to|top\s+\d+|tips\s+for|steps\s+to|how\s+to|compare|list)\b",
    re.IGNORECASE,
)
_CITATION_OR_SOURCE_NOISE_RE = re.compile(r"\[E\d+\]|according\s+to\b|the\s+source\s+says\b", re.IGNORECASE)
_CLARIFICATION_TOPIC_TERMS = ("music", "soundtrack", "song", "audio", "track")


def _safe_clarifying_question(
    question: str,
    interpretation: QueryInterpretation | None,
) -> str:
    candidate = (interpretation.clarifying_question or "").strip() if interpretation else ""
    if (
        candidate
        and len(candidate) <= 220
        and not _CITATION_OR_SOURCE_NOISE_RE.search(candidate)
        and "?" in candidate
    ):
        return candidate
    combined = f"{question} {interpretation.main_topic if interpretation else ''}".casefold()
    if any(term in combined for term in _CLARIFICATION_TOPIC_TERMS):
        return (
            "What is your video about, and what mood, pacing, target audience, "
            "or platform (such as YouTube or Instagram Reels) are you aiming for?"
        )
    return "What topic, goal, audience, or key constraints would you like me to focus on?"


def maybe_conversational_reply(
    question: str,
    interpretation: QueryInterpretation | None,
    *,
    history: list[ConversationContextMessage] | None = None,
) -> tuple[str, str] | None:
    """Return (kind, reply_text) without retrieval when the turn is purely conversational or unready.

    Never fires for follow-ups with resolved context or concrete knowledge/creative queries.
    """
    text = question.strip()
    if not text:
        return None
    if interpretation and (interpretation.resolved_references or interpretation.requires_context):
        return None

    kind = interpretation.interaction_kind if interpretation else None

    if _GREETING_RE.match(text):
        if _THANKS_RE.match(text):
            return ("greeting", "You're welcome! Let me know whenever you want to explore your sources or work through a new idea.")
        return (
            "greeting",
            "Hello! I'm STEALLER. You can ask questions grounded in **My Library**, paste a webpage or YouTube link to save, or switch to **Idea Studio** to generate and compare ranked ideas.\n\nWhat would you like to explore today?",
        )

    if _CAPABILITY_RE.search(text) or kind == "capability":
        if not _KNOWLEDGE_CUE_RE.search(text) or _CAPABILITY_RE.search(text):
            return (
                "capability",
                "Here is what I can help you with right here in STEALLER:\n\n"
                "- **Grounded Chat:** Ask questions or get practical tips synthesized from your saved articles and YouTube transcripts, with exact quoted citations.\n"
                "- **Idea Studio:** Generate, score, compare, refine, and bookmark creative or workflow concepts based on your library.\n"
                "- **Source Management:** Paste any public webpage or YouTube URL to save and scope future responses to specific sources.\n\n"
                "Share a question, a link, or the kind of project you're planning to get started.",
            )

    if _OFFER_TO_SHARE_RE.search(text) or kind == "offer_to_share":
        clarifier = _safe_clarifying_question(text, interpretation)
        return (
            "offer_to_share",
            f"Yes—please share your ideas whenever you're ready, and I can help you choose directions using your saved library and your goals.\n\n{clarifier}",
        )

    if kind == "greeting" and len(text.split()) <= 6:
        return (
            "greeting",
            "Hello! Ask a question about your saved sources, share what you're working on, or switch to **Idea Studio** to brainstorm ideas.",
        )

    if (
        kind == "needs_clarification"
        and not history
        and not _KNOWLEDGE_CUE_RE.search(text)
        and len(text.split()) <= 16
    ):
        clarifier = _safe_clarifying_question(text, interpretation)
        return (
            "needs_clarification",
            f"I'd be happy to help once I know a bit more about what you need.\n\n{clarifier}",
        )

    return None
