"""Shared composition for CLI and local HTTP intelligence entry points."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import logging
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Iterator, Literal

from app.core.errors import ConflictError
from app.db.database import Database
from app.db.models import new_id
from app.domain.sources import SourceService
from app.domain.schemas import SourceError, SourceUpdate
from app.domain.conversations import ConversationService
from app.domain.conversation_schemas import (
    ConversationCreate, ConversationUpdate, IdeaFeedbackRecord, IdeaFeedbackUpsert,
    IdeaRefinementRequest, IdeaRefinementResult, SavedIdeaCreate, SavedIdeaRecord,
)
from app.core.types import ConversationMode, SourceStatus, SourceType
from app.ingestion.contracts import IndexedIngestionResult
from app.ingestion.service import WebpageIngestionService, YouTubeIngestionService
from app.retrieval.answering import AnswerService
from app.retrieval.contracts import AnswerResult, IdeaRankingResult, IntelligenceError, RankingWeights, RetrievalQuery
from app.retrieval.evaluation import IdeaEvaluationPipeline
from app.retrieval.ideas import IdeaGenerationService
from app.retrieval.ranking import IdeaRankingPipeline
from app.retrieval.refinement import IdeaRefinementService
from app.retrieval.semantic import SemanticRetriever
from app.retrieval.hybrid import HybridRetriever, RetrievalMode
from app.vault.contracts import (
    ContentPreview, DocumentVersion, IndexedChunk, Page, SourceDeletion,
    SourceUpdateResult, VaultSourceDetails, VaultSourceSummary,
)
from app.vault.service import KnowledgeVaultService, SortField

if TYPE_CHECKING:
    from app.llm.providers import LLMProvider

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IntelligenceRuntimeConfig:
    database_path: Path = Path("data/stealler.db")
    index_path: Path | None = None
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_revision: str | None = None
    model_cache: Path = Path("data/models")
    allow_model_download: bool = False
    ollama_model: str | None = None
    ollama_url: str = "http://127.0.0.1:11434"
    timeout_seconds: float = 120
    output_tokens: int = 1800
    context_characters: int = 8000
    context_tokens: int = 8192
    retrieval_mode: RetrievalMode = "hybrid"
    rrf_semantic_weight: float = 1.0
    rrf_keyword_weight: float = 1.0
    rrf_constant: int = 60


@dataclass
class IntelligenceRuntime:
    """Long-lived providers/index and reusable request-level services."""

    database: Database
    retriever: HybridRetriever
    index_info: dict[str, object]
    llm: LLMProvider | None
    answer_service: AnswerService | None
    idea_generation_service: IdeaGenerationService | None
    idea_evaluation_pipeline: IdeaEvaluationPipeline | None
    idea_ranking_pipeline: IdeaRankingPipeline | None
    webpage_ingestion: WebpageIngestionService | None = None
    youtube_ingestion: YouTubeIngestionService | None = None
    idea_refinement_service: IdeaRefinementService | None = None
    _operation_lock: Lock = field(default_factory=Lock, init=False, repr=False)
    _activity_lock: Lock = field(default_factory=Lock, init=False, repr=False)
    _active_conversations: dict[str, int] = field(default_factory=dict, init=False, repr=False)
    vault_service: KnowledgeVaultService = field(init=False, repr=False)
    conversation_service: ConversationService = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # All services share the retriever's existing source service/database.
        if self.webpage_ingestion is None:
            self.webpage_ingestion = WebpageIngestionService(self.retriever.sources)
        if self.youtube_ingestion is None:
            self.youtube_ingestion = YouTubeIngestionService(self.retriever.sources)
        self.vault_service = KnowledgeVaultService(self.retriever.sources, self.retriever)
        self.conversation_service = ConversationService(self.database)
        if self.idea_refinement_service is None and self.llm is not None:
            budget = self.answer_service.context_characters if self.answer_service else 8000
            self.idea_refinement_service = IdeaRefinementService(
                self.retriever, self.llm, self.conversation_service, context_characters=budget,
            )

    @contextmanager
    def _operation(self) -> Iterator[None]:
        # The mutable FAISS index/providers must not be refreshed during a query.
        # Fail promptly instead of accumulating unbounded long-running requests.
        if not self._operation_lock.acquire(blocking=False):
            raise IntelligenceError("runtime_busy", "Another local request is still running. Try again when it finishes.")
        try:
            yield
        finally:
            self._operation_lock.release()

    @contextmanager
    def _track_conversation(self, conversation_id: str | None) -> Iterator[None]:
        if conversation_id is None:
            yield
            return
        with self._activity_lock:
            self._active_conversations[conversation_id] = self._active_conversations.get(conversation_id, 0) + 1
        try:
            yield
        finally:
            with self._activity_lock:
                remaining = self._active_conversations.get(conversation_id, 0) - 1
                if remaining > 0:
                    self._active_conversations[conversation_id] = remaining
                else:
                    self._active_conversations.pop(conversation_id, None)

    def ask(
        self, query: RetrievalQuery, *, conversation_id: str | None = None,
        original_message: str | None = None,
    ) -> AnswerResult:
        with self._operation(), self._track_conversation(conversation_id):
            if self.answer_service is None:
                raise RuntimeError("The local Ollama model is not configured.")
            user_message_id = None
            history = None
            if conversation_id is not None:
                begin_kwargs = {"source_ids": query.source_ids} if query.source_ids is not None else {}
                user_message_id, history = self.conversation_service.begin_turn(
                    conversation_id, mode=ConversationMode.CHAT,
                    original_content=original_message or query.text,
                    **begin_kwargs,
                )
            try:
                result = (self.answer_service.ask(query, conversation_history=history)
                          if history else self.answer_service.ask(query))
            except Exception:
                if user_message_id is not None:
                    self.conversation_service.mark_incomplete(user_message_id)
                raise
            if user_message_id is not None:
                assistant_id = new_id()
                if self.conversation_service.finish_turn(
                    user_message_id, result, assistant_message_id=assistant_id,
                ):
                    title = self.conversation_service.get_title(conversation_id)
                    result = result.model_copy(update={"message_id": assistant_id, "conversation_title": title})
            return result

    def rank(
        self, query: RetrievalQuery, weights: RankingWeights | None = None, *,
        conversation_id: str | None = None, original_message: str | None = None,
    ) -> IdeaRankingResult:
        with self._operation(), self._track_conversation(conversation_id):
            if self.idea_ranking_pipeline is None:
                raise RuntimeError("The local Ollama model is not configured.")
            user_message_id = None
            history = None
            if conversation_id is not None:
                begin_kwargs = {"source_ids": query.source_ids} if query.source_ids is not None else {}
                user_message_id, history = self.conversation_service.begin_turn(
                    conversation_id, mode=ConversationMode.IDEAS,
                    original_content=original_message or query.text,
                    **begin_kwargs,
                )
            try:
                result = (self.idea_ranking_pipeline.rank_request(query, weights, conversation_history=history)
                          if history else self.idea_ranking_pipeline.rank_request(query, weights))
            except Exception:
                if user_message_id is not None:
                    self.conversation_service.mark_incomplete(user_message_id)
                raise
            if user_message_id is not None:
                assistant_id = new_id()
                if self.conversation_service.finish_turn(
                    user_message_id, result, assistant_message_id=assistant_id,
                ):
                    title = self.conversation_service.get_title(conversation_id)
                    result = result.model_copy(update={"message_id": assistant_id, "conversation_title": title})
            return result

    def create_conversation(self, request: ConversationCreate):
        return self.conversation_service.create(request)

    def list_conversations(
        self,
        *,
        page: int,
        page_size: int,
        mode: ConversationMode | None = None,
        search: str | None = None,
    ):
        # Independent read-only SQLite query using its own session; safe while index/model work runs.
        return self.conversation_service.list(page=page, page_size=page_size, mode=mode, search=search)

    def get_conversation(self, conversation_id: str, *, page: int = 1, page_size: int = 100):
        # Independent read-only SQLite query using its own session; safe while index/model work runs.
        return self.conversation_service.get(conversation_id, page=page, page_size=page_size)

    def update_conversation(self, conversation_id: str, request: ConversationUpdate):
        # Short SQLite metadata update; safe during AI generation without acquiring _operation_lock.
        return self.conversation_service.update(conversation_id, request)

    def delete_conversation(self, conversation_id: str) -> None:
        with self._activity_lock:
            if self._active_conversations.get(conversation_id, 0) > 0:
                raise ConflictError(
                    "Cannot delete a conversation while a request or refinement is still running.",
                    code="conversation_busy",
                )
        self.conversation_service.delete(conversation_id)

    def upsert_idea_feedback(
        self, conversation_id: str, message_id: str, idea_id: str, request: IdeaFeedbackUpsert,
    ) -> IdeaFeedbackRecord:
        with self._operation():
            return self.conversation_service.upsert_idea_feedback(conversation_id, message_id, idea_id, request)

    def delete_idea_feedback(self, conversation_id: str, message_id: str, idea_id: str) -> None:
        with self._operation():
            self.conversation_service.delete_idea_feedback(conversation_id, message_id, idea_id)

    def refine_idea(
        self, conversation_id: str, message_id: str, idea_id: str, request: IdeaRefinementRequest,
    ) -> IdeaRefinementResult:
        with self._operation(), self._track_conversation(conversation_id):
            if self.idea_refinement_service is None:
                raise RuntimeError("The local Ollama model is not configured.")
            return self.idea_refinement_service.refine(conversation_id, message_id, idea_id, request)

    def save_idea(self, request: SavedIdeaCreate) -> SavedIdeaRecord:
        with self._operation():
            return self.conversation_service.save_idea(request)

    def list_saved_ideas(
        self,
        *,
        search: str | None = None,
        sort_by: str = "saved_at",
        sort_order: str = "desc",
        page: int = 1,
        page_size: int = 20,
    ):
        return self.conversation_service.list_saved_ideas(
            search=search, sort_by=sort_by, sort_order=sort_order, page=page, page_size=page_size,
        )

    def delete_saved_idea(self, saved_id: str) -> None:
        with self._operation():
            self.conversation_service.delete_saved_idea(saved_id)

    def cancel_conversation_request(self, conversation_id: str) -> bool:
        # This short SQLite update stays available while the synchronous LLM request runs.
        return self.conversation_service.cancel_pending(conversation_id)

    def recover_incomplete_conversations(self) -> int:
        return self.conversation_service.recover_incomplete()

    def ingest_source(self, kind: Literal["webpage", "youtube"], url: str) -> IndexedIngestionResult:
        """Persist through existing ingestion, then refresh the existing retriever.

        Calling this method explicitly authorizes fetching this public source.
        Network work never holds a database transaction. No content is returned.
        """
        if kind not in {"webpage", "youtube"}:
            raise ValueError("Unsupported ingestion adapter.")
        with self._operation():
            ingestion = self.webpage_ingestion if kind == "webpage" else self.youtube_ingestion
            assert ingestion is not None
            result = ingestion.ingest(url, allow_network=True)
            details = result.model_dump()
            if not result.success:
                return IndexedIngestionResult(**details)
            try:
                source = self.retriever.sources.get_source(result.source_id)
                document = self.retriever.sources.get_document(result.document_id)
                details.update(original_url=source.original_url, canonical_url=source.canonical_url,
                               title=document.title, metadata=document.metadata)
                self.index_info = self.retriever.prepare()
                chunks = sum(ref.document_id == document.id for ref in self.retriever.references)
                if not chunks:
                    raise IntelligenceError("no_indexed_content", "No searchable passages are available.")
                return IndexedIngestionResult(**details, ready_for_questions=True, chunk_count=chunks)
            except Exception as error:
                # Persistence already committed. Do not report a rollback or expose
                # provider exceptions containing paths, URLs, or source text.
                logger.warning("ingestion_index_failed source_id=%s error_type=%s", result.source_id, type(error).__name__)
                code = error.code if isinstance(error, IntelligenceError) else "index_refresh_failed"
                return IndexedIngestionResult(**details, index_error=SourceError(
                    code=code, message="Source saved, but search preparation failed. Retry ingestion to refresh the index.",
                ))

    def list_vault_sources(
        self, *, page: int, page_size: int, source_type: SourceType | None,
        status: SourceStatus | None, search: str | None, sort_by: SortField, descending: bool,
    ) -> Page[VaultSourceSummary]:
        with self._operation():
            return self.vault_service.list_sources(
                page=page, page_size=page_size, source_type=source_type, status=status,
                search=search, sort_by=sort_by, descending=descending,
            )

    def get_vault_source(self, source_id: str) -> VaultSourceDetails:
        with self._operation():
            return self.vault_service.get_source(source_id)

    def list_vault_documents(
        self, source_id: str, *, page: int, page_size: int,
    ) -> Page[DocumentVersion]:
        with self._operation():
            return self.vault_service.list_document_versions(source_id, page=page, page_size=page_size)

    def preview_vault_document(
        self, source_id: str, document_id: str, *, offset: int, limit: int,
    ) -> ContentPreview:
        with self._operation():
            return self.vault_service.preview(source_id, document_id, offset=offset, limit=limit)

    def list_vault_chunks(
        self, source_id: str, *, document_id: str | None, page: int, page_size: int,
    ) -> Page[IndexedChunk]:
        with self._operation():
            return self.vault_service.list_chunks(
                source_id, document_id=document_id, page=page, page_size=page_size,
            )

    def update_vault_source(self, source_id: str, request: SourceUpdate) -> SourceUpdateResult:
        with self._operation():
            return self.vault_service.update_source(source_id, request)

    def delete_vault_source(self, source_id: str) -> SourceDeletion:
        with self._operation():
            self.retriever.sources.delete_source(source_id)
            try:
                self.index_info = self.retriever.prepare(rebuild=True)
                return SourceDeletion(deleted=True, source_id=source_id, index_ready=True)
            except Exception as error:
                # The database deletion has committed. A stale index cannot be queried:
                # SemanticRetriever compares the corpus fingerprint before every search.
                logger.warning("vault_delete_index_refresh_failed source_id=%s error_type=%s",
                               source_id, type(error).__name__)
                return SourceDeletion(
                    deleted=True, source_id=source_id, index_ready=False,
                    index_error="Source deleted, but the search index needs to be rebuilt before asking questions.",
                )

    def close(self) -> None:
        self.database.dispose()


def create_intelligence_runtime(config: IntelligenceRuntimeConfig) -> IntelligenceRuntime:
    """Initialize the database and semantic index once, then build reusable services."""
    database = Database(config.database_path)
    try:
        database.initialize()
        # Optional retrieval dependencies stay lazily imported for storage-only CLI commands.
        from app.retrieval.embeddings import SentenceTransformerEmbeddings

        embedding = SentenceTransformerEmbeddings(
            config.embedding_model,
            revision=config.embedding_revision,
            allow_download=config.allow_model_download,
            cache_folder=str(config.model_cache),
        )
        semantic = SemanticRetriever(
            SourceService(database), embedding,
            cache_path=config.index_path or database.path.with_suffix(".semantic.npz"),
        )
        retriever = HybridRetriever(
            semantic, mode=config.retrieval_mode,
            semantic_weight=config.rrf_semantic_weight,
            keyword_weight=config.rrf_keyword_weight,
            rrf_constant=config.rrf_constant,
        )
        index_info = retriever.prepare()
        llm = None
        answer_service = idea_generation_service = idea_evaluation_pipeline = idea_ranking_pipeline = None
        if config.ollama_model:
            from app.llm.providers import OllamaConfig, OllamaProvider

            llm = OllamaProvider(OllamaConfig(
                model=config.ollama_model,
                base_url=config.ollama_url,
                timeout_seconds=config.timeout_seconds,
                context_tokens=config.context_tokens,
                output_tokens=config.output_tokens,
            ))
            answer_service = AnswerService(retriever, llm, context_characters=config.context_characters)
            idea_generation_service = IdeaGenerationService(retriever, llm, context_characters=config.context_characters)
            idea_evaluation_pipeline = IdeaEvaluationPipeline(retriever, llm, context_characters=config.context_characters)
            idea_ranking_pipeline = IdeaRankingPipeline(
                retriever, llm, context_characters=config.context_characters,
            )
        return IntelligenceRuntime(
            database=database,
            retriever=retriever,
            index_info=index_info,
            llm=llm,
            answer_service=answer_service,
            idea_generation_service=idea_generation_service,
            idea_evaluation_pipeline=idea_evaluation_pipeline,
            idea_ranking_pipeline=idea_ranking_pipeline,
            idea_refinement_service=(
                IdeaRefinementService(retriever, llm, ConversationService(database), context_characters=config.context_characters)
                if llm is not None else None
            ),
        )
    except BaseException:
        database.dispose()
        raise
