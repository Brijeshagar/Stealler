"""Local semantic indexing, retrieval, and grounded question-answering CLI."""

import argparse
import json
import logging
import os
from pathlib import Path

from app.core.errors import SteallerError
from app.db.database import Database
from app.domain.sources import SourceService


def main() -> int:
    parser = argparse.ArgumentParser(description="Index, search, or ask questions about locally stored knowledge.")
    parser.add_argument("command", choices=["index", "search", "ask"])
    parser.add_argument("question", nargs="?")
    parser.add_argument("--path", type=Path, default=Path("data/stealler.db"))
    parser.add_argument("--index-path", type=Path)
    parser.add_argument("--embedding-model", default=os.environ.get("STEALLER_EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"))
    parser.add_argument("--embedding-revision")
    parser.add_argument("--model-cache", default="data/models")
    parser.add_argument("--allow-model-download", action="store_true")
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--min-score", type=float, default=0.25)
    parser.add_argument("--ollama-model", default=os.environ.get("STEALLER_OLLAMA_MODEL"))
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--output", type=Path, help="Optionally save a new JSON run record; existing files are never overwritten")
    args = parser.parse_args()
    if args.command != "index" and not args.question:
        parser.error("search and ask require a question")
    if args.command == "ask" and not args.ollama_model:
        parser.error("ask requires --ollama-model or STEALLER_OLLAMA_MODEL")
    database = Database(args.path)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        from app.llm.providers import OllamaConfig, OllamaProvider
        from app.retrieval.answering import AnswerService
        from app.retrieval.contracts import RetrievalQuery
        from app.retrieval.embeddings import SentenceTransformerEmbeddings
        from app.retrieval.semantic import SemanticRetriever

        query = RetrievalQuery(text=args.question, top_k=args.top_k, min_score=args.min_score) if args.question else None
        config = OllamaConfig(model=args.ollama_model, base_url=args.ollama_url, timeout_seconds=args.timeout) if args.command == "ask" else None
        database.initialize()
        embedding = SentenceTransformerEmbeddings(args.embedding_model, revision=args.embedding_revision,
                                                  allow_download=args.allow_model_download, cache_folder=args.model_cache)
        retriever = SemanticRetriever(SourceService(database), embedding,
                                      cache_path=args.index_path or database.path.with_suffix(".semantic.npz"))
        index = retriever.prepare(rebuild=args.rebuild)
        if args.command == "index":
            data, exit_code = {"success": True, **index}, 0
        elif args.command == "search":
            data, exit_code = retriever.retrieve(query).model_dump(mode="json"), 0
        else:
            result = AnswerService(retriever, OllamaProvider(config)).ask(query)
            data, exit_code = result.model_dump(mode="json"), 0 if result.success else 1
        output = json.dumps(data, ensure_ascii=True, indent=2)
        if args.output:
            with args.output.open("x", encoding="utf-8") as stream:
                stream.write(output + "\n")
        print(output)
        return exit_code
    except ImportError:
        print(json.dumps({"success": False, "error": "Install with python -m pip install -e '.[test,intelligence]'"}))
        return 1
    except (SteallerError, ValueError, OSError) as error:
        print(json.dumps({"success": False, "error_code": getattr(error, "code", "configuration_or_storage_error"),
                          "error": str(error) if isinstance(error, SteallerError) else "Invalid configuration, unavailable storage, or output file already exists."}))
        return 1
    finally:
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
