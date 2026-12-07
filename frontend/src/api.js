/** Presentation checks only. Backend owns validation, evidence, and all scoring. */
const object = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const string = (v) => typeof v === 'string';
const number = (v) => typeof v === 'number' && Number.isFinite(v);
const list = (v, check) => Array.isArray(v) && v.every(check);
const optionalString = (v) => v == null || string(v);
const quote = (v) => object(v) && string(v.evidence_id) && string(v.quote);
const location = (v) => object(v) && number(v.start_offset) && number(v.end_offset) &&
  (v.start_seconds == null || number(v.start_seconds)) && (v.end_seconds == null || number(v.end_seconds)) &&
  (v.page_number == null || number(v.page_number));
const provenance = (v) => object(v) && ['source_id', 'document_id', 'chunk_id', 'source_type', 'original_url'].every((key) => string(v[key])) &&
  optionalString(v.title) && optionalString(v.timestamp_url) && list(v.locations, location);
const dimension = (v) => object(v) && number(v.score) && string(v.explanation) && list(v.supporting_evidence, quote);
const idea = (v) => object(v) && number(v.rank) && number(v.aggregate_score) && optionalString(v.idea_id) && object(v.idea) &&
  ['title', 'approach', 'description', 'rationale'].every((key) => string(v.idea[key])) &&
  list(v.idea.supporting_evidence, quote) && ['novelty', 'feasibility', 'value_impact'].every((key) => dimension(v[key]));

export function isResult(v, mode) {
  if (!object(v) || typeof v.success !== 'boolean' || !string(v.question) ||
      !optionalString(v.conversation_title) ||
      !list(v.sources, (source) => provenance(source) && quote(source)) ||
      !list(v.retrieved_context, (chunk) => provenance(chunk) && string(chunk.text) && number(chunk.score)) ||
      (v.source_ids != null && !list(v.source_ids, string)) ||
      !list(v.warnings, string) || !optionalString(v.error_code)) return false;
  if (v.interpretation != null && (!object(v.interpretation) ||
      !['intent', 'task_type', 'domain', 'desired_output'].every((key) => string(v.interpretation[key])) ||
      !list(v.interpretation.topics, string) || !list(v.interpretation.constraints, string))) return false;
  if (mode === 'chat') return ['answered', 'insufficient_evidence', 'failed'].includes(v.status) && string(v.answer) && string(v.uncertainty);
  return ['ranked', 'insufficient_evidence', 'failed'].includes(v.status) && optionalString(v.message_id) && list(v.ranked_ideas, idea) &&
    list(v.tradeoffs, (t) => object(t) && string(t.kind) && string(t.explanation) && list(t.idea_titles, string)) &&
    object(v.weights) && ['novelty', 'feasibility', 'value_impact'].every((key) => number(v.weights[key])) &&
    string(v.decision_support_note) && string(v.score_scale) && optionalString(v.limitation);
}

const failures = {
  duplicate_ideas: 'Some ideas overlapped too closely to compare cleanly. Try asking for more specific angles or adding another source.',
  llm_unavailable: 'The local AI service is unavailable. Check that Ollama is running, then try again.',
  llm_model_missing: 'The configured local model is unavailable. Check the backend model configuration.',
  embedding_unavailable: 'The retrieval model is unavailable. Check the backend’s cached embedding model.',
  index_stale: 'Your knowledge changed after the index was prepared. Restart the local API to refresh it.',
  query_too_long: 'This question is too long for the retrieval model. Try a shorter, more focused question.',
  malformed_llm_output: 'The local model returned an answer that could not be validated. Please try again.',
  malformed_idea_output: 'The local model returned ideas that could not be validated. Please try again.',
  runtime_busy: 'Another local request is still running. Wait for it to finish, then try again.',
};

export function failureMessage(code) {
  return failures[code] || 'STEALLER couldn’t complete this request. Check the local AI service, or try a more focused question.';
}

export class ApiError extends Error {
  constructor(message, result = null) { super(message); this.name = 'ApiError'; this.result = result; }
}

async function postJson(endpoint, payload, { signal } = {}) {
  const timeout = Number(import.meta.env.VITE_REQUEST_TIMEOUT_MS || 600000);
  if (!Number.isFinite(timeout) || timeout < 1000 || timeout > 1800000) {
    throw new ApiError('The frontend request timeout is misconfigured. Check the local configuration.');
  }
  const controller = new AbortController();
  let timedOut = false;
  const cancel = () => controller.abort();
  signal?.addEventListener('abort', cancel, { once: true });
  if (signal?.aborted) cancel();
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeout);
  try {
    const response = await fetch(endpoint, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify(payload), signal: controller.signal, credentials: 'omit', redirect: 'error',
    });
    let result;
    try { result = await response.json(); }
    catch { throw new ApiError(response.ok ? 'The API returned an unreadable response. Please try again.' : 'The backend is unavailable or returned an invalid response. Check that the local API is running.'); }
    if (!response.ok && result?.code === 'runtime_busy') throw new ApiError(failureMessage('runtime_busy'));
    return { response, result };
  } catch (error) {
    if (timedOut) throw new ApiError('This request timed out. The backend may still be working; wait before trying again.');
    if (signal?.aborted) throw new ApiError('Stopped waiting. The backend may still finish this request.');
    if (error instanceof ApiError) throw error;
    throw new ApiError('Cannot reach the local backend. Check that FastAPI is running and the frontend API address is configured correctly.');
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', cancel);
  }
}

export async function requestResult(mode, text, options = {}) {
  const endpoint = mode === 'ideas' ? '/api/v1/ideas/rank' : '/api/v1/answer';
  const payload = { text };
  if (options.conversationId) {
    payload.conversation_id = options.conversationId;
    payload.original_message = options.originalMessage || text;
  }
  if (options.sourceIds !== undefined) {
    payload.source_ids = options.sourceIds;
  }
  const { response, result } = await postJson(endpoint, payload, options);
  if (response.status === 422) throw new ApiError('The API could not accept this question. Check the input and try a shorter question.');
  if (!isResult(result, mode)) {
    if (!response.ok) throw new ApiError('The backend could not complete this request. Check that the local API and AI service are ready.');
    throw new ApiError('The API returned an unexpected response format. Check that the frontend and backend versions match.');
  }
  if (!response.ok || result.status === 'failed' || !result.success) throw new ApiError(failureMessage(result.error_code), result);
  return result;
}

export async function ingestSource(kind, url, options = {}) {
  if (!['webpage', 'youtube'].includes(kind)) throw new ApiError('Unsupported source type.');
  const { response, result } = await postJson(`/api/v1/sources/${kind}`, { url }, options);
  if (!object(result) || typeof result.success !== 'boolean' || typeof result.ready_for_questions !== 'boolean') {
    throw new ApiError('The source could not be ingested. Check the URL and that the backend supports source ingestion.');
  }
  if (!response.ok || !result.success || !result.ready_for_questions) {
    const error = result.index_error || result.error;
    const message = object(error) && string(error.message) ? error.message : 'The source could not be prepared for questions.';
    throw new ApiError(`${message} No question was sent to the model.`);
  }
  if (!['source_id', 'document_id', 'original_url', 'canonical_url'].every((key) => string(result[key]) && result[key]) ||
      !optionalString(result.title) || !object(result.metadata) || !Number.isInteger(result.version) || result.version < 1 ||
      !Number.isInteger(result.chunk_count) || result.chunk_count < 1 ||
      typeof result.reused_source !== 'boolean' || typeof result.reused_document !== 'boolean') {
    throw new ApiError('The ingestion API returned an unexpected response format. No question was sent to the model.');
  }
  return result;
}

export async function checkHealth() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetch('/api/v1/health', { signal: controller.signal, credentials: 'omit', cache: 'no-store', redirect: 'error' });
    return response.ok && (await response.json()).status === 'ok';
  } catch { return false; }
  finally { clearTimeout(timer); }
}

async function vaultRequest(path, { method = 'GET', body } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? { Accept: 'application/json' } : {
        Accept: 'application/json', 'Content-Type': 'application/json',
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: 'omit', redirect: 'error',
    });
  } catch {
    throw new ApiError('Cannot reach the local backend. Check that FastAPI is running.');
  }
  let result;
  try { result = await response.json(); }
  catch { throw new ApiError('The Vault API returned an unreadable response.'); }
  if (!response.ok) {
    if (response.status === 404) throw new ApiError('This source or document is no longer available. Refresh the library.');
    if (result?.code === 'runtime_busy') throw new ApiError(failureMessage('runtime_busy'));
    throw new ApiError('The Vault request could not be completed. Refresh the view and try again.');
  }
  return result;
}

const isPage = (value, check) => object(value) && list(value.items, check) &&
  Number.isInteger(value.page) && Number.isInteger(value.page_size) && Number.isInteger(value.total) &&
  typeof value.has_next === 'boolean';
const vaultSource = (value) => object(value) && string(value.id) && string(value.source_type) &&
  ['title', 'original_url', 'status'].every((key) => value[key] == null || string(value[key])) &&
  Number.isInteger(value.indexed_chunk_count) && Number.isInteger(value.created_at ? Date.parse(value.created_at) : NaN);
const vaultDocument = (value) => object(value) && string(value.id) && Number.isInteger(value.version) &&
  typeof value.is_active === 'boolean' && object(value.metadata);
const vaultChunk = (value) => object(value) && ['chunk_id', 'source_id', 'document_id', 'text'].every((key) => string(value[key])) &&
  Number.isInteger(value.start_offset) && Number.isInteger(value.end_offset) && list(value.locations, object);

export async function listVaultSources(filters = {}) {
  const query = new URLSearchParams({
    page: String(filters.page || 1), page_size: String(filters.pageSize || 10),
    sort_by: filters.sortBy || 'added_at', sort_order: filters.sortOrder || 'desc',
  });
  if (filters.sourceType) query.set('source_type', filters.sourceType);
  if (filters.status) query.set('status', filters.status);
  if (filters.search?.trim()) query.set('search', filters.search.trim());
  const result = await vaultRequest(`/api/v1/sources?${query}`);
  if (!isPage(result, vaultSource)) throw new ApiError('The Vault returned an unexpected source-list format.');
  return result;
}

export async function getVaultSource(sourceId) {
  const result = await vaultRequest(`/api/v1/sources/${encodeURIComponent(sourceId)}`);
  if (!vaultSource(result) || !object(result.metadata) || !Number.isInteger(result.document_count)) {
    throw new ApiError('The Vault returned an unexpected source-detail format.');
  }
  return result;
}

export async function listVaultDocuments(sourceId, page = 1) {
  const result = await vaultRequest(`/api/v1/sources/${encodeURIComponent(sourceId)}/documents?page=${page}&page_size=20`);
  if (!isPage(result, vaultDocument)) throw new ApiError('The Vault returned an unexpected version-list format.');
  return result;
}

export async function getVaultPreview(sourceId, documentId, offset = 0, limit = 2000) {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  const result = await vaultRequest(`/api/v1/sources/${encodeURIComponent(sourceId)}/documents/${encodeURIComponent(documentId)}/preview?${query}`);
  if (!object(result) || result.source_id !== sourceId || result.document_id !== documentId || !string(result.text) ||
      !Number.isInteger(result.total_characters) || typeof result.has_more !== 'boolean') {
    throw new ApiError('The Vault returned an unexpected content-preview format.');
  }
  return result;
}

export async function listVaultChunks(sourceId, documentId = null, page = 1) {
  const query = new URLSearchParams({ page: String(page), page_size: '10' });
  if (documentId) query.set('document_id', documentId);
  const result = await vaultRequest(`/api/v1/sources/${encodeURIComponent(sourceId)}/chunks?${query}`);
  if (!isPage(result, vaultChunk)) throw new ApiError('The Vault returned an unexpected chunk-list format.');
  return result;
}

export async function updateVaultSource(sourceId, update) {
  const result = await vaultRequest(`/api/v1/sources/${encodeURIComponent(sourceId)}`, { method: 'PATCH', body: update });
  if (!object(result) || !vaultSource(result.source) || typeof result.index_ready !== 'boolean') {
    throw new ApiError('The Vault returned an unexpected update format.');
  }
  return result;
}

export async function deleteVaultSource(sourceId) {
  const result = await vaultRequest(`/api/v1/sources/${encodeURIComponent(sourceId)}`, { method: 'DELETE' });
  if (!object(result) || result.source_id !== sourceId || result.deleted !== true || typeof result.index_ready !== 'boolean') {
    throw new ApiError('The Vault returned an unexpected deletion result.');
  }
  return result;
}

async function conversationRequest(path, { method = 'GET', body } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? { Accept: 'application/json' } : {
        Accept: 'application/json', 'Content-Type': 'application/json',
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: 'omit', redirect: 'error',
    });
  } catch { throw new ApiError('Cannot reach the local backend. Check that FastAPI is running.'); }
  if (response.status === 204) return null;
  let result;
  try { result = await response.json(); }
  catch { throw new ApiError('The conversation API returned an unreadable response.'); }
  if (!response.ok) {
    if (response.status === 404) throw new ApiError('This conversation is no longer available. Refresh the history.');
    if (response.status === 409) {
      if (result?.code === 'conversation_busy') {
        throw new ApiError('Cannot delete a conversation while a request or refinement is still running.');
      }
      throw new ApiError('The selected conversation mode changed. Refresh the history and retry.');
    }
    if (result?.code === 'runtime_busy') throw new ApiError(failureMessage('runtime_busy'));
    throw new ApiError('The conversation request could not be completed. Refresh the history and try again.');
  }
  return result;
}

const conversationSummary = (value) => object(value) && string(value.id) && string(value.title) &&
  ['chat', 'ideas'].includes(value.mode) && Number.isInteger(Date.parse(value.created_at)) &&
  Number.isInteger(Date.parse(value.updated_at)) && Number.isInteger(value.message_count);
const conversationMessage = (value) => object(value) && string(value.id) && string(value.conversation_id) &&
  ['user', 'assistant'].includes(value.role) && string(value.content) &&
  ['pending', 'completed', 'failed', 'incomplete', 'cancelled'].includes(value.completion_status) &&
  (value.result == null || object(value.result)) && (value.source_refs == null || Array.isArray(value.source_refs));
const ideaFeedbackRecord = (value) => object(value) && string(value.id) && string(value.conversation_id) &&
  string(value.message_id) && string(value.idea_id) &&
  (value.rating == null || (Number.isInteger(value.rating) && value.rating >= 1 && value.rating <= 5)) &&
  list(value.tags, string) && optionalString(value.comment);
const ideaRevisionRecord = (value) => object(value) && string(value.id) && string(value.conversation_id) &&
  string(value.parent_message_id) && string(value.parent_idea_id) && string(value.root_idea_id) &&
  Number.isInteger(value.revision_number) && value.revision_number >= 1 && idea(value.ranked_idea) &&
  list(value.sources, (source) => provenance(source) && quote(source)) &&
  list(value.retrieved_context, (chunk) => provenance(chunk) && string(chunk.text) && number(chunk.score));
const savedIdeaRecord = (value) => object(value) && string(value.id) && string(value.idea_id) &&
  optionalString(value.conversation_id) && optionalString(value.message_id) && optionalString(value.revision_id) &&
  typeof value.is_revision === 'boolean' && typeof value.conversation_available === 'boolean' &&
  optionalString(value.conversation_title) && idea(value.ranked_idea) &&
  (value.feedback == null || (object(value.feedback) &&
    (value.feedback.rating == null || (Number.isInteger(value.feedback.rating) && value.feedback.rating >= 1 && value.feedback.rating <= 5)) &&
    list(value.feedback.tags || [], string) && optionalString(value.feedback.comment))) &&
  list(value.sources || [], (source) => provenance(source) && quote(source)) && string(value.created_at);

export const IDEA_FEEDBACK_TAGS = [
  'Too expensive',
  'Too complex',
  'Needs originality',
  'Needs detail',
  'Not relevant',
  'Good potential',
];

export async function createConversation(mode = 'chat', title = null) {
  const result = await conversationRequest('/api/v1/conversations', { method: 'POST', body: { mode, title } });
  if (!conversationSummary(result)) throw new ApiError('The API returned an unexpected conversation format.');
  return result;
}

export async function listConversations({ page = 1, pageSize = 20, mode = '', search = '' } = {}) {
  const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  if (mode) query.set('mode', mode);
  if (search?.trim()) query.set('search', search.trim());
  const result = await conversationRequest(`/api/v1/conversations?${query}`);
  if (!isPage(result, conversationSummary)) throw new ApiError('The API returned an unexpected conversation-list format.');
  return result;
}

export async function getConversation(id, page = 1, pageSize = 100) {
  const query = new URLSearchParams({ message_page: String(page), page_size: String(pageSize) });
  const result = await conversationRequest(`/api/v1/conversations/${encodeURIComponent(id)}?${query}`);
  if (!conversationSummary(result) || !list(result.messages, conversationMessage) ||
      (result.idea_feedback != null && !list(result.idea_feedback, ideaFeedbackRecord)) ||
      (result.idea_revisions != null && !list(result.idea_revisions, ideaRevisionRecord)) ||
      (result.saved_ideas != null && !list(result.saved_ideas, savedIdeaRecord)) ||
      !Number.isInteger(result.message_page) || !Number.isInteger(result.message_page_size) ||
      !Number.isInteger(result.total_messages) || typeof result.has_older_messages !== 'boolean') {
    throw new ApiError('The API returned an unexpected conversation-detail format.');
  }
  return result;
}

export async function saveIdeaFeedback(conversationId, messageId, ideaId, feedback) {
  const path = `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/ideas/${encodeURIComponent(ideaId)}/feedback`;
  const result = await conversationRequest(path, { method: 'PUT', body: feedback });
  if (!ideaFeedbackRecord(result)) throw new ApiError('The API returned an unexpected idea-feedback format.');
  return result;
}

export async function deleteIdeaFeedback(conversationId, messageId, ideaId) {
  const path = `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/ideas/${encodeURIComponent(ideaId)}/feedback`;
  return conversationRequest(path, { method: 'DELETE' });
}

export async function refineIdea(conversationId, messageId, ideaId, { instruction = null, hasExplicitSourceIds = false, sourceIds = null, signal } = {}) {
  const endpoint = `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/ideas/${encodeURIComponent(ideaId)}/refine`;
  const payload = { instruction: instruction?.trim() || null };
  if (hasExplicitSourceIds) payload.source_ids = sourceIds;
  const { response, result } = await postJson(endpoint, payload, { signal });
  if (response.status === 422) {
    throw new ApiError('The API could not accept this refinement request. Check the instruction length and selected sources.');
  }
  if (!object(result) || typeof result.success !== 'boolean' ||
      !['refined', 'insufficient_evidence', 'failed'].includes(result.status)) {
    if (!response.ok) throw new ApiError('The backend could not complete this refinement. Check that the local API and AI service are ready.');
    throw new ApiError('The API returned an unexpected refinement response format.');
  }
  if (result.status === 'refined' && !ideaRevisionRecord(result.revision)) {
    throw new ApiError('The API returned an unexpected idea revision format.');
  }
  if (!response.ok || result.status === 'failed' || !result.success) {
    throw new ApiError(failureMessage(result.error_code), result);
  }
  return result;
}

export async function saveIdeaBookmark({ conversationId, messageId, ideaId }) {
  const result = await conversationRequest('/api/v1/saved-ideas', {
    method: 'POST',
    body: { conversation_id: conversationId, message_id: messageId, idea_id: ideaId },
  });
  if (!savedIdeaRecord(result)) throw new ApiError('The API returned an unexpected saved-idea format.');
  return result;
}

export async function listSavedIdeas({ page = 1, pageSize = 20, search = '', sortBy = 'saved_at', sortOrder = 'desc' } = {}) {
  const query = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
    sort_by: sortBy,
    sort_order: sortOrder,
  });
  if (search.trim()) query.set('search', search.trim());
  const result = await conversationRequest(`/api/v1/saved-ideas?${query}`);
  if (!isPage(result, savedIdeaRecord)) throw new ApiError('The API returned an unexpected saved-ideas list format.');
  return result;
}

export async function deleteSavedIdea(savedId) {
  return conversationRequest(`/api/v1/saved-ideas/${encodeURIComponent(savedId)}`, { method: 'DELETE' });
}

export async function updateConversation(id, update) {
  const result = await conversationRequest(`/api/v1/conversations/${encodeURIComponent(id)}`, { method: 'PATCH', body: update });
  if (!conversationSummary(result)) throw new ApiError('The API returned an unexpected conversation-update format.');
  return result;
}

export async function deleteConversation(id) {
  return conversationRequest(`/api/v1/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export async function cancelConversationRequest(id) {
  const result = await conversationRequest(`/api/v1/conversations/${encodeURIComponent(id)}/cancel`, { method: 'POST', body: {} });
  if (!object(result) || typeof result.cancelled !== 'boolean') throw new ApiError('The API returned an unexpected cancellation result.');
  return result.cancelled;
}
