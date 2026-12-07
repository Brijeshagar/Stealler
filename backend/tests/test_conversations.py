"""Conversation lifecycle, restart safety, and reference preservation."""

from app.core.errors import ConflictError
from app.core.types import ConversationMessageStatus, ConversationMode
from app.domain.conversation_schemas import ConversationCreate, ConversationUpdate
from app.domain.conversations import ConversationService
from app.domain.schemas import SourceCreate
from app.core.types import SourceType
from app.retrieval.contracts import AnswerResult, CitedSource


def make_service(database):
    return ConversationService(database)


def test_create_persist_restart_rename_and_isolate(database):
    service = make_service(database)
    chat = service.create(ConversationCreate(mode=ConversationMode.CHAT))
    ideas = service.create(ConversationCreate(title="Ideas", mode=ConversationMode.IDEAS))
    message_id, _ = service.begin_turn(chat.id, mode=ConversationMode.CHAT,
                                       original_content="Why is this domain reserved?")
    result = AnswerResult(success=True, status="answered", question="Why is this domain reserved?",
                          answer="It is reserved for documentation.")
    assert service.finish_turn(message_id, result)
    service.update(chat.id, ConversationUpdate(title="Domain notes"))

    database.dispose()
    from app.db.database import Database
    reopened = Database(database.path)
    try:
        reopened.initialize()
        restarted = ConversationService(reopened)
        detail = restarted.get(chat.id)
        assert detail.title == "Domain notes"
        assert detail.mode == ConversationMode.CHAT
        assert [message.role.value for message in detail.messages] == ["user", "assistant"]
        assert detail.messages[0].content == "Why is this domain reserved?"
        assert detail.messages[1].result["answer"] == "It is reserved for documentation."
        listing = restarted.list(page=1, page_size=10, mode=ConversationMode.IDEAS)
        assert [item.id for item in listing["items"]] == [ideas.id]
    finally:
        reopened.dispose()


def test_citations_survive_conversation_result_persistence(database):
    service = make_service(database)
    conversation = service.create(ConversationCreate())
    message_id, _ = service.begin_turn(conversation.id, mode=ConversationMode.CHAT,
                                       original_content="What does the source say?")
    source = CitedSource(
        evidence_id="E1", source_id="source-id", document_id="document-id", chunk_id="chunk-id",
        source_type=SourceType.WEBSITE, original_url="https://example.com/page", title="Example",
        quote="The exact stored source excerpt.", locations=[], timestamp_url=None,
    )
    result = AnswerResult(success=True, status="answered", question="What does the source say?",
                          answer="The source says this. [E1]", sources=[source])
    service.finish_turn(message_id, result)
    assistant = service.get(conversation.id).messages[1]
    assert assistant.result["sources"][0]["quote"] == "The exact stored source excerpt."
    assert assistant.source_refs[0]["document_id"] == "document-id"


def test_failed_and_incomplete_turns_are_not_used_as_followup_facts(database):
    service = make_service(database)
    conversation = service.create(ConversationCreate())
    failed_id, _ = service.begin_turn(conversation.id, mode=ConversationMode.CHAT,
                                      original_content="Failed request")
    service.finish_turn(failed_id, AnswerResult(
        success=False, status="failed", question="Failed request", answer="Unavailable.", error_code="llm_unavailable",
    ))
    incomplete_id, _ = service.begin_turn(conversation.id, mode=ConversationMode.CHAT,
                                          original_content="Interrupted request")
    assert service.recover_incomplete() == 1
    messages = service.get(conversation.id).messages
    assert messages[0].completion_status == ConversationMessageStatus.FAILED
    assert messages[2].completion_status == ConversationMessageStatus.INCOMPLETE
    assert [item.content for item in service.context(conversation.id)] == []
    assert incomplete_id == messages[2].id


def test_followup_context_is_bounded_and_prefers_relevant_older_turns(database):
    service = make_service(database)
    conversation = service.create(ConversationCreate())
    turns = [
        ("Explain RAG retrieval.", "RAG retrieves relevant passages for a model."),
        ("Explain encryption.", "Encryption protects data using keys."),
        ("Explain gardening.", "Gardening involves plants and soil."),
        ("Explain astronomy.", "Astronomy studies stars and planets."),
        ("Explain cooking.", "Cooking uses heat to prepare food."),
    ]
    for question, answer in turns:
        message_id, _ = service.begin_turn(conversation.id, mode=ConversationMode.CHAT,
                                           original_content=question)
        service.finish_turn(message_id, AnswerResult(
            success=True, status="answered", question=question, answer=answer,
        ))

    selected = service.context(conversation.id, current_message="How does RAG retrieval work?")
    contents = [message.content for message in selected]
    assert "Explain RAG retrieval." in contents
    assert "RAG retrieves relevant passages for a model." in contents
    assert "Explain encryption." not in contents
    assert len(selected) <= 8
    assert sum(len(message.content) for message in selected) <= 4000


def test_cancel_pending_turn_suppresses_late_assistant_persistence(database):
    service = make_service(database)
    conversation = service.create(ConversationCreate())
    user_id, _ = service.begin_turn(conversation.id, mode=ConversationMode.CHAT,
                                    original_content="Stop this request")
    assert service.cancel_pending(conversation.id)
    assert not service.finish_turn(user_id, AnswerResult(
        success=True, status="answered", question="Stop this request", answer="Late response",
    ))
    detail = service.get(conversation.id)
    assert len(detail.messages) == 1
    assert detail.messages[0].completion_status == ConversationMessageStatus.CANCELLED


def test_mode_mismatch_and_deleting_conversation_does_not_delete_sources(database, service):
    source = service.create_source(SourceCreate(source_type=SourceType.TXT, file_identity="notes:test"))
    conversations = make_service(database)
    conversation = conversations.create(ConversationCreate(mode=ConversationMode.CHAT))
    import pytest
    with pytest.raises(ConflictError):
        conversations.begin_turn(conversation.id, mode=ConversationMode.IDEAS, original_content="Wrong mode")
    conversations.delete(conversation.id)
    assert service.get_source(source.id) == source


def test_automatic_naming_fallback_interpretation_and_manual_rename_protection(database):
    from app.domain.conversation_naming import generate_fallback_title
    from app.retrieval.contracts import IdeaRankingResult, QueryInterpretation

    service = make_service(database)

    # 1. Deterministic 3-7 word fallback when interpretation is None (Chat and Ideas).
    chat = service.create(ConversationCreate(mode=ConversationMode.CHAT))
    msg_id, _ = service.begin_turn(
        chat.id, mode=ConversationMode.CHAT,
        original_content="Can you explain why example.com and example.org are reserved for documentation?",
    )
    provisional = service.get(chat.id).title
    assert 3 <= len(provisional.split()) <= 7
    assert len(provisional) < 80
    # Fails or has no interpretation -> keeps deterministic fallback title.
    assert service.finish_turn(msg_id, AnswerResult(
        success=True, status="answered", question="Why?", answer="Reserved.",
    ))
    assert service.get(chat.id).title == provisional

    # 2. Interpretation-assisted upgrade on turn 1, and NO regeneration on turn 2.
    ideas = service.create(ConversationCreate(mode=ConversationMode.IDEAS))
    first_prompt = "Generate and rank three distinct remote team break routines using our saved sources."
    m1, _ = service.begin_turn(ideas.id, mode=ConversationMode.IDEAS, original_content=first_prompt)
    interp = QueryInterpretation(
        intent="create remote team break routines",
        task_type="creative",
        topics=["remote team", "break routines"],
        domain="workplace wellness",
        constraints=[],
        desired_output="three ranked ideas",
        main_topic="Remote Team Break Routines",
    )
    assert service.finish_turn(m1, IdeaRankingResult(
        success=True, status="ranked", question=first_prompt, interpretation=interp,
        decision_support_note="Decision support.",
    ))
    auto_title = service.get(ideas.id).title
    assert "Remote Team Break" in auto_title
    assert 3 <= len(auto_title.split()) <= 7

    # Subsequent turn does NOT rename the conversation.
    m2, _ = service.begin_turn(ideas.id, mode=ConversationMode.IDEAS, original_content="What about budget office gear?")
    interp2 = interp.model_copy(update={"main_topic": "Budget Office Equipment"})
    assert service.finish_turn(m2, IdeaRankingResult(
        success=True, status="ranked", question="Budget?", interpretation=interp2,
        decision_support_note="Decision support.",
    ))
    assert service.get(ideas.id).title == auto_title

    # 3. Manual rename DURING generation (even using the exact provisional title!) is never overwritten.
    guarded = service.create(ConversationCreate(mode=ConversationMode.CHAT))
    prompt3 = "How does SQLite FTS5 contentless search index keywords efficiently?"
    expected_provisional = generate_fallback_title(prompt3, ConversationMode.CHAT)
    m3, _ = service.begin_turn(guarded.id, mode=ConversationMode.CHAT, original_content=prompt3)
    assert service.get(guarded.id).title == expected_provisional
    service.update(guarded.id, ConversationUpdate(title=expected_provisional))
    assert service.finish_turn(m3, AnswerResult(
        success=True, status="answered", question=prompt3, answer="FTS5 uses inverted postings.",
        interpretation=QueryInterpretation(
            intent="understand FTS5 postings", task_type="research",
            topics=["inverted index"], domain="databases", constraints=[], desired_output="explanation",
            main_topic="SQLite FTS5 Postings Architecture",
        ),
    ))
    assert service.get(guarded.id).title == expected_provisional

    # 4. Explicit custom title on creation is never overwritten.
    explicit = service.create(ConversationCreate(mode=ConversationMode.CHAT, title="Custom Research Thread"))
    m4, _ = service.begin_turn(explicit.id, mode=ConversationMode.CHAT, original_content="Explain Python.")
    assert service.finish_turn(m4, AnswerResult(
        success=True, status="answered", question="Explain Python.", answer="Python is a language.",
        interpretation=interp,
    ))
    assert service.get(explicit.id).title == "Custom Research Thread"


def test_conversation_search_and_delete_protection_while_pending(database):
    from app.core.errors import ConflictError
    import pytest

    service = make_service(database)
    a = service.create(ConversationCreate(title="SQLite Index % Notes"))
    b = service.create(ConversationCreate(title="Python Learning Plan"))

    filtered = service.list(page=1, page_size=10, search="% Notes")
    assert [item.id for item in filtered["items"]] == [a.id]
    assert service.list(page=1, page_size=10, search="python")["total"] == 1

    service.begin_turn(b.id, mode=ConversationMode.CHAT, original_content="Tell me about Python.")
    with pytest.raises(ConflictError) as exc:
        service.delete(b.id)
    assert exc.value.code == "conversation_busy"
    assert service.get(b.id).id == b.id
