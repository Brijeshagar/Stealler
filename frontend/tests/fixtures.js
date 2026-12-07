// Representative wire responses. Verified against the Python models by check_contracts.py.
export const passage = '# Example Domains\n\nExample domains are reserved for documentation.\nThey are not available for registration or transfer.';
const location = { start_offset: 0, end_offset: passage.length, start_seconds: 62.5, end_seconds: 70.25, page_number: null };
export const source = {
  source_id: 'source-1', document_id: 'document-1', chunk_id: 'chunk-1', source_type: 'youtube',
  original_url: 'https://www.youtube.com/watch?v=AbCdEfGh_12', title: 'Example Domains',
  timestamp_url: 'https://www.youtube.com/watch?v=AbCdEfGh_12&t=62s', locations: [location],
};
export const evidence = { evidence_id: 'E1', quote: 'They are not available for registration or transfer.' };
const common = {
  success: true, question: 'Example domains?', sources: [{ ...source, ...evidence }],
  retrieved_context: [{ ...source, content_hash: 'a'.repeat(64), start_offset: 0, end_offset: passage.length, text: passage, score: .8 }],
  interpretation: { intent: 'Understand example domains', task_type: 'research', topics: ['Domains'], domain: 'Documentation', constraints: [], desired_output: 'A cited answer' },
  warnings: [], error_code: null, diagnostics: {},
};
export const answer = { ...common, status: 'answered', answer: 'These domains are **reserved for documentation**. [E1]\n\n- Not for registration\n- Not for transfer', uncertainty: 'This is based on the stored source, not independent verification.' };
const dimension = (score, explanation) => ({ score, explanation, supporting_evidence: [evidence] });
const makeIdea = (title, rank, score, approach, novelty, feasibility, impact) => ({
  rank, aggregate_score: score,
  idea: { title, approach, description: `A practical ${title.toLowerCase()} using reserved domains.`, rationale: `The source informs this ${title.toLowerCase()}.`, supporting_evidence: [evidence] },
  novelty: dimension(novelty, 'This combines the retrieved guidance with a distinct application.'),
  feasibility: dimension(feasibility, 'The proposed scope is small enough for a focused prototype.'),
  value_impact: dimension(impact, 'This could reduce incorrect uses of examples.'),
});
export const ranked = {
  ...common, status: 'ranked', ranked_ideas: [
    makeIdea('Documentation linter', 1, 4.333333333333, 'documentation', 4, 5, 4),
    makeIdea('Classroom exercise', 2, 4, 'education', 5, 3, 4),
    makeIdea('Dependency monitor', 2, 4, 'validation_tooling', 3, 5, 4),
  ],
  weights: { novelty: 1 / 3, feasibility: 1 / 3, value_impact: 1 / 3 },
  score_scale: '1–5: 1 very low, 2 low, 3 moderate, 4 high, 5 very high',
  decision_support_note: 'Ranking is decision support, not an objectively best choice.', limitation: null,
  tradeoffs: [{ kind: 'novelty_feasibility', idea_titles: ['Classroom exercise', 'Dependency monitor'], explanation: 'The classroom exercise has higher novelty; the monitor has higher feasibility.' }],
};
export const ingestion = {
  success: true, source_id: 'source-web', document_id: 'document-web', status: 'completed', version: 1,
  reused_source: false, reused_document: false, duplicate_source_ids: [],
  content_hash: 'a'.repeat(64), uncompressed_bytes: 870, compressed_bytes: 463,
  compression_algorithm: 'zlib', integrity_verified: true, error: null, failure_recorded: false,
  original_url: 'https://www.iana.org/help/example-domains', canonical_url: 'https://www.iana.org/help/example-domains',
  title: 'Example Domains', metadata: { untrusted_source_content: true },
  ready_for_questions: true, chunk_count: 2, index_error: null,
};
