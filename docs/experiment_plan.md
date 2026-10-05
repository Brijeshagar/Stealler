# Experiment Plan

## Purpose

Measure whether structured and hybrid retrieval improve useful, source-grounded synthesis rather than assuming they do.

## Dataset

Create a versioned, locally stored corpus containing diverse public documents and user-provided fixtures with stable source IDs. Record ingestion versions, extraction failures, and gold relevance labels. Do not include private material in shared fixtures.

## Retrieval comparison

Run the same query set through:

1. Keyword/FTS retrieval.
2. Semantic vector retrieval.
3. Structured concept and relationship retrieval.
4. Hybrid retrieval with documented weights.

Record recall@k, precision@k, MRR, source diversity, latency, context size, and citation coverage. Keep model, corpus, query, and configuration versions in each run.

## Generation comparison

For idea synthesis, record groundedness, evidence completeness, cross-source coverage, novelty, feasibility, and unsupported-claim rate. Use a rubric with blind human review where possible, plus automated checks for missing evidence and malformed output. Generated ideas remain speculative regardless of score.

## Reproducibility

Persist experiment configuration, retrieval strategy, embedding/model versions, prompt template version, random seed where applicable, timings, and outputs. Prefer deterministic fake providers for unit tests and a pinned local model/configuration for end-to-end comparisons.

## Decision rules

Do not adopt hybrid retrieval solely because it scores higher on one metric. Compare quality, latency, complexity, provenance completeness, and failure behavior. Document negative results and retain the baseline implementation.
