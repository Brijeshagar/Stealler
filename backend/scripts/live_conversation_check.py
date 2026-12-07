"""Live Qwen verification for Chat and Ideas follow-ups against the local IANA DB.

Run from the repository root with STEALLER_OLLAMA_MODEL=qwen3:8b. This uses
the existing database and index read-only through the retrieval services; it
does not create or persist conversations.
"""

from __future__ import annotations

from app.api.config import ApiSettings
from app.domain.conversation_schemas import ConversationContextMessage
from app.retrieval.contracts import RetrievalQuery
from app.retrieval.runtime import create_intelligence_runtime


def main() -> int:
    runtime = create_intelligence_runtime(ApiSettings.from_environment().runtime)
    try:
        chat_question = "Why are example.com and example.org reserved?"
        first_chat = runtime.answer_service.ask(RetrievalQuery(text=chat_question, top_k=5, min_score=0.1))
        if not first_chat.success or not first_chat.sources:
            raise RuntimeError(f"First Chat request failed: {first_chat.error_code or first_chat.status}")
        chat_history = [
            ConversationContextMessage(role="user", content=chat_question),
            ConversationContextMessage(role="assistant", content=first_chat.answer),
        ]
        chat = runtime.answer_service.ask(
            RetrievalQuery(text="Can I register them?", top_k=5, min_score=0.1),
            conversation_history=chat_history,
        )
        chat_exact = all(
            source.quote in next(chunk.text for chunk in chat.retrieved_context if chunk.chunk_id == source.chunk_id)
            for source in chat.sources
        )
        chat_context = bool(chat.interpretation and chat.interpretation.requires_context)
        print({"pipeline": "Chat follow-up", "status": chat.status, "context_used": chat_context,
               "standalone_query": chat.interpretation.standalone_query if chat.interpretation else None,
               "citations": len(chat.sources), "exact_source_quotes": chat_exact}, flush=True)
        if not chat.success or not chat.sources or not chat_exact or not chat_context:
            raise RuntimeError(f"Chat follow-up failed validation: {chat.error_code or chat.status}")

        idea_question = "Generate distinct ideas using the IANA example-domain guidance."
        initial_ideas = runtime.rank(RetrievalQuery(text=idea_question, top_k=5, min_score=0.1))
        if initial_ideas.status != "ranked" or len(initial_ideas.ranked_ideas) < 3:
            raise RuntimeError(f"Initial Ideas request failed: {initial_ideas.error_code or initial_ideas.status}")
        first_title = initial_ideas.ranked_ideas[0].idea.title
        idea_summary = "\n".join(
            f"{item.rank}. {item.idea.title}: {item.idea.description}" for item in initial_ideas.ranked_ideas
        )
        idea_history = [
            ConversationContextMessage(role="user", content=idea_question),
            ConversationContextMessage(role="assistant", content=idea_summary),
        ]
        ideas = runtime.idea_ranking_pipeline.rank_request(
            RetrievalQuery(text="Make the first one suitable for a classroom under $20.", top_k=5, min_score=0.1),
            conversation_history=idea_history,
        )
        idea_exact = all(
            source.quote in next(chunk.text for chunk in ideas.retrieved_context if chunk.chunk_id == source.chunk_id)
            for source in ideas.sources
        )
        idea_context = bool(ideas.interpretation and ideas.interpretation.requires_context)
        resolved_targets = {item.resolved_to for item in ideas.interpretation.resolved_references} if ideas.interpretation else set()
        print({"pipeline": "Ideas follow-up through evaluation and ranking", "status": ideas.status,
               "context_used": idea_context, "first_ranked_idea": first_title,
               "standalone_query": ideas.interpretation.standalone_query if ideas.interpretation else None,
               "resolves_displayed_first_idea": first_title in resolved_targets,
               "ranked_count": len(ideas.ranked_ideas), "citations": len(ideas.sources),
               "exact_source_quotes": idea_exact}, flush=True)
        if (ideas.status != "ranked" or not ideas.ranked_ideas or not ideas.sources or not idea_exact
                or not idea_context or first_title not in resolved_targets):
            raise RuntimeError(f"Ideas follow-up failed validation: {ideas.error_code or ideas.status}")
    finally:
        runtime.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
