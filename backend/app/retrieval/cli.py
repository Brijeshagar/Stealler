"""Local semantic indexing, retrieval, and grounded question-answering CLI."""

import argparse
import json
import logging
import os
from pathlib import Path

from app.core.errors import SteallerError


def main() -> int:
    parser = argparse.ArgumentParser(description="Index, search, answer questions, or generate, evaluate, and rank grounded ideas.")
    parser.add_argument("command", choices=["index", "search", "ask", "ideas", "evaluate", "rank"])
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
    parser.add_argument("--retrieval-mode", choices=["semantic", "keyword", "hybrid"],
                        default=os.environ.get("STEALLER_RETRIEVAL_MODE", "hybrid"))
    parser.add_argument("--rrf-semantic-weight", type=float,
                        default=float(os.environ.get("STEALLER_RRF_SEMANTIC_WEIGHT", "1")))
    parser.add_argument("--rrf-keyword-weight", type=float,
                        default=float(os.environ.get("STEALLER_RRF_KEYWORD_WEIGHT", "1")))
    parser.add_argument("--rrf-constant", type=int, default=int(os.environ.get("STEALLER_RRF_CONSTANT", "60")))
    parser.add_argument("--ollama-model", default=os.environ.get("STEALLER_OLLAMA_MODEL"))
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--output-tokens", type=int, help="Ollama response token limit (defaults to 3000 for rank, 1800 otherwise)")
    parser.add_argument("--context-tokens", type=int, default=int(os.environ.get("STEALLER_OLLAMA_CONTEXT_TOKENS", "8192")),
                        help="Ollama context window (default 8192; lower it if local VRAM is constrained)")
    parser.add_argument("--output", type=Path, help="Optionally save a new JSON run record; existing files are never overwritten")
    args = parser.parse_args()
    if args.command != "index" and not args.question:
        parser.error("search, ask, ideas, evaluate, and rank require a question")
    if args.command in {"ask", "ideas", "evaluate", "rank"} and not args.ollama_model:
        parser.error(f"{args.command} requires --ollama-model or STEALLER_OLLAMA_MODEL")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    runtime = None
    try:
        from app.retrieval.runtime import IntelligenceRuntimeConfig, create_intelligence_runtime
        from app.retrieval.contracts import RankingWeights
        from app.retrieval.contracts import RetrievalQuery

        query = RetrievalQuery(text=args.question, top_k=args.top_k, min_score=args.min_score) if args.question else None
        output_tokens = args.output_tokens if args.output_tokens is not None else (3000 if args.command == "rank" else 1800)
        runtime = create_intelligence_runtime(IntelligenceRuntimeConfig(
            database_path=args.path,
            index_path=args.index_path,
            embedding_model=args.embedding_model,
            embedding_revision=args.embedding_revision,
            model_cache=Path(args.model_cache),
            allow_model_download=args.allow_model_download,
            ollama_model=args.ollama_model if args.command in {"ask", "ideas", "evaluate", "rank"} else None,
            ollama_url=args.ollama_url,
            timeout_seconds=args.timeout,
            output_tokens=output_tokens,
            context_tokens=args.context_tokens,
            retrieval_mode=args.retrieval_mode,
            rrf_semantic_weight=args.rrf_semantic_weight,
            rrf_keyword_weight=args.rrf_keyword_weight,
            rrf_constant=args.rrf_constant,
        ))
        if args.command == "index":
            data, exit_code = {"success": True, **runtime.index_info}, 0
        elif args.command == "search":
            data, exit_code = runtime.retriever.retrieve(query).model_dump(mode="json"), 0
        elif args.command == "ask":
            result = runtime.answer_service.ask(query)
            data, exit_code = result.model_dump(mode="json"), 0 if result.success else 1
        elif args.command == "ideas":
            result = runtime.idea_generation_service.generate(query)
            data, exit_code = result.model_dump(mode="json"), 0 if result.success else 1
        elif args.command == "evaluate":
            result = runtime.idea_evaluation_pipeline.evaluate_request(query)
            data, exit_code = result.model_dump(mode="json"), 0 if result.success else 1
        else:
            result = runtime.rank(query, RankingWeights())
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
        if runtime is not None:
            runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
