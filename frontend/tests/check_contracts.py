"""Check browser fixtures against authoritative backend response models; no network."""

import json
from pathlib import Path
import subprocess

from app.retrieval.contracts import AnswerResult, IdeaRankingResult
from app.ingestion.contracts import IndexedIngestionResult


def main() -> None:
    frontend = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--input-type=module", "-e",
         "import {answer,ranked,ingestion} from './tests/fixtures.js'; console.log(JSON.stringify({answer,ranked,ingestion}));"],
        cwd=frontend, check=True, capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    fixtures = json.loads(result.stdout)
    AnswerResult.model_validate(fixtures["answer"])
    IdeaRankingResult.model_validate(fixtures["ranked"])
    IndexedIngestionResult.model_validate(fixtures["ingestion"])
    print("AnswerResult, IdeaRankingResult, and IndexedIngestionResult browser fixtures match backend contracts.")


if __name__ == "__main__":
    main()
