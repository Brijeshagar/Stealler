"""Shared composition for CLI and local HTTP intelligence entry points."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from app.db.database import Database
from app.domain.sources import SourceService
from app.retrieval.answering import AnswerService
from app.retrieval.contracts import IdeaRankingResult, RankingWeights, RetrievalQuery
from app.retrieval.evaluation import IdeaEvaluationPipeline
from app.retrieval.ideas import IdeaGenerationService
from app.retrieval.ranking import IdeaRankingPipeline
from app.retrieval.semantic import SemanticRetriever

if TYPE_CHECKING:
    from app.llm.providers import LLMProvider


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


@dataclass
class IntelligenceRuntime:
    """Long-lived providers/index and reusable request-level services."""

    database: Database
    retriever: SemanticRetriever
    index_info: dict[str, object]
    llm: LLMProvider | None
    answer_service: AnswerService | None
    idea_generation_service: IdeaGenerationService | None
    idea_evaluation_pipeline: IdeaEvaluationPipeline | None
    idea_ranking_pipeline: IdeaRankingPipeline | None

    def rank(self, query: RetrievalQuery, weights: RankingWeights | None = None) -> IdeaRankingResult:
        if self.idea_ranking_pipeline is None:
            raise RuntimeError("The local Ollama model is not configured.")
        return self.idea_ranking_pipeline.rank_request(query, weights)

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
        retriever = SemanticRetriever(
            SourceService(database), embedding,
            cache_path=config.index_path or database.path.with_suffix(".semantic.npz"),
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
        )
    except BaseException:
        database.dispose()
        raise
