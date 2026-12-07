export const escape = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);

export function icon(name, size = 18) {
  const paths = {
    spark: '<path d="m12 2 2.5 7.5L22 12l-7.5 2.5L12 22l-2.5-7.5L2 12l7.5-2.5Z"/>',
    arrow: '<path d="M7 17 17 7M7 7h10v10"/>',
    book: '<path d="M3 4h6a3 3 0 0 1 3 3v14a4 4 0 0 0-4-3H3Zm18 0h-6a3 3 0 0 0-3 3v14a4 4 0 0 1 4-3h5Z"/>',
    chat: '<path d="M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-2 2V11.5a9.5 9.5 0 0 1 19 0Z"/><path d="M7 10h10M7 14h6"/>',
    layers: '<path d="m12 3 10 5-10 5L2 8Zm-9 10 9 5 9-5M3 18l9 5 9-5"/>',
    lock: '<rect x="5" y="10" width="14" height="11" rx="3"/><path d="M8 10V6a4 4 0 0 1 8 0v4M12 14v3"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    chevron: '<path d="m8 5 7 7-7 7"/>',
  };
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name] || paths.spark}</svg>`;
}

export function safeUrl(value) {
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

function link(url, label, className = 'source-link') {
  const href = safeUrl(url);
  return href ? `<a class="${className}" href="${escape(href)}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">${escape(label)} ${icon('arrow', 13)}</a>` : `<span>${escape(label)}</span>`;
}

/** A deliberately small, escaped Markdown subset; no HTML, images or remote embeds. */
function inline(text, references) {
  const tokens = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\[E[1-9]\d*(?:\s*,\s*E[1-9]\d*)*\])/g;
  return text.split(tokens).map((part) => {
    if (part.startsWith('`') && part.endsWith('`')) return `<code>${escape(part.slice(1, -1))}</code>`;
    if (part.startsWith('**') && part.endsWith('**')) return `<strong>${escape(part.slice(2, -2))}</strong>`;
    const match = /^\[(E[1-9]\d*(?:\s*,\s*E[1-9]\d*)*)\]$/.exec(part);
    if (match) {
      const ids = match[1].split(/\s*,\s*/);
      if (ids.some((id) => references.has(id))) {
        return ids.map((id) => (references.has(id)
          ? `<button class="citation" data-citation="${id}" aria-label="Inspect evidence ${id}">${id}</button>`
          : escape(id))).join(' ');
      }
    }
    return escape(part);
  }).join('');
}

function renderTextBlock(lines, references) {
  const tokens = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    const heading = /^#{1,6}\s+(.*)$/.exec(line);
    if (heading) {
      tokens.push({ type: 'html', html: `<h4>${inline(heading[1], references)}</h4>` });
      index += 1;
      continue;
    }
    if (/^[-*]\s+/.test(line)) {
      const items = [];
      while (index < lines.length && /^[-*]\s+/.test(lines[index])) {
        items.push(`<li>${inline(lines[index].replace(/^[-*]\s+/, ''), references)}</li>`);
        index += 1;
      }
      tokens.push({ type: 'ul', items });
      continue;
    }
    if (/^\d+[.)]\s+/.test(line)) {
      const items = [];
      while (index < lines.length && /^\d+[.)]\s+/.test(lines[index])) {
        const match = /^(\d+)[.)]\s+([\s\S]*)$/.exec(lines[index]);
        items.push(`<li value="${escape(match[1])}">${inline(match[2], references)}</li>`);
        index += 1;
      }
      tokens.push({ type: 'ol', items });
      continue;
    }
    const paraLines = [];
    while (index < lines.length && !/^#{1,6}\s+/.test(lines[index]) && !/^[-*]\s+/.test(lines[index]) && !/^\d+[.)]\s+/.test(lines[index])) {
      paraLines.push(lines[index]);
      index += 1;
    }
    tokens.push({ type: 'html', html: `<p>${inline(paraLines.join('\n'), references).replaceAll('\n', '<br>')}</p>` });
  }
  return tokens;
}

export function markdown(text, sources = []) {
  const references = new Set(sources.map((source) => source.evidence_id));
  return text.split(/(```[^\n]*\n[\s\S]*?```)/g).map((section) => {
    if (section.startsWith('```')) return `<pre><code>${escape(section.replace(/^```[^\n]*\n/, '').replace(/```$/, ''))}</code></pre>`;
    const rawTokens = section
      .split(/\n\s*\n/)
      .filter((paragraph) => paragraph.trim())
      .flatMap((paragraph) => renderTextBlock(paragraph.split('\n'), references));
    const merged = [];
    for (const token of rawTokens) {
      const prev = merged[merged.length - 1];
      if ((token.type === 'ol' || token.type === 'ul') && prev?.type === token.type) {
        prev.items.push(...token.items);
      } else {
        merged.push(token.type === 'html' ? token : { type: token.type, items: [...token.items] });
      }
    }
    return merged.map((token) => (token.type === 'html' ? token.html : `<${token.type}>${token.items.join('')}</${token.type}>`)).join('');
  }).join('');
}

function timestamp(seconds) {
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
}

function provenance(source) {
  const timing = source.locations.filter((location) => location.start_seconds != null);
  const pages = source.locations.filter((location) => location.page_number != null);
  return `<div class="provenance">
    ${source.timestamp_url ? link(source.timestamp_url, timing.length ? `Watch at ${timestamp(timing[0].start_seconds)}` : 'Watch passage') : ''}
    ${timing.map((location) => `<span>Time: ${escape(location.start_seconds)}–${escape(location.end_seconds)} s</span>`).join('')}
    ${pages.map((location) => `<span>Page ${escape(location.page_number)}</span>`).join('')}
    <span>Source <code>${escape(source.source_id)}</code></span>
    <span>Document <code>${escape(source.document_id)}</code></span>
    <span>Chunk <code>${escape(source.chunk_id)}</code></span>
  </div>`;
}

function sourceCard(source, index, kind = 'context') {
  const id = kind === 'evidence' ? source.evidence_id : `E${index + 1}`;
  return `<details class="source-card" ${kind === 'evidence' ? `data-evidence="${escape(id)}"` : ''}>
    <summary><span class="source-symbol">${icon(source.source_type === 'youtube' ? 'chat' : 'book', 16)}</span><span class="source-name"><strong>${escape(source.title || 'Untitled source')}</strong><small>${escape(source.source_type)} <span>· ${escape(id)}</span></small></span>${icon('chevron', 14)}</summary>
    <div class="source-body">${link(source.original_url, source.original_url)}
      <blockquote>${escape(kind === 'evidence' ? source.quote : source.text)}</blockquote>
      <details class="provenance-details"><summary>Provenance & locations</summary>${provenance(source)}</details>
    </div>
  </details>`;
}

function section(title, content, { open = false, badge = '', key = '' } = {}) {
  return `<details class="context-section" data-section="${key}" ${open ? 'open' : ''}><summary><span>${escape(title)}</span><span class="section-meta">${badge ? `<span class="count">${escape(badge)}</span>` : ''}${icon('chevron', 14)}</span></summary><div class="section-body">${content}</div></details>`;
}

export const dimensions = [
  ['novelty', 'Originality'],
  ['feasibility', 'Ease of implementation'],
  ['value_impact', 'Potential impact'],
];

function supportingEvidence(quotes, result) {
  return quotes.map((quote) => {
    const source = result.sources.find((item) => item.evidence_id === quote.evidence_id && item.quote === quote.quote) ||
      result.sources.find((item) => item.evidence_id === quote.evidence_id) ||
      result.retrieved_context.find((_, index) => `E${index + 1}` === quote.evidence_id);
    return `<div class="quote"><div class="quote-label"><span class="tag">${escape(quote.evidence_id)}</span>${source ? link(source.original_url, source.title || 'Source') : '<span>Source details not returned</span>'}</div><blockquote>${escape(quote.quote)}</blockquote></div>`;
  }).join('');
}

export function contextPanel(result, mode) {
  if (!result) return `<div class="context-empty"><div class="source-illustration" aria-hidden="true"><span></span><span></span><span></span>${icon('book', 24)}</div><h3>Your sources, in focus.</h3><p>Retrieved passages and supporting evidence<br>will appear here with each response.</p><span class="quiet-label">EXPLANATIONS, NOT HIDDEN REASONING</span></div>`;
  const ideas = mode === 'ideas' ? result.ranked_ideas : [];
  const interpretation = result.interpretation;
  const why = `${interpretation ? `<div class="interpretation"><span class="eyebrow">Request understanding</span><p>${escape(interpretation.intent)}</p><dl><dt>Domain</dt><dd>${escape(interpretation.domain)}</dd><dt>Output</dt><dd>${escape(interpretation.desired_output)}</dd></dl>${interpretation.constraints.length ? `<p class="muted">Constraints: ${escape(interpretation.constraints.join(' · '))}</p>` : ''}</div>` : '<p class="muted">No request interpretation returned.</p>'}
    ${ideas.map((item) => `<article class="explanation"><h4>${escape(item.idea.title)}</h4><p>${escape(item.idea.rationale)}</p></article>`).join('')}`;
  const evaluation = ideas.length ? ideas.map((item) => `<article class="explanation"><h4>${escape(item.idea.title)}</h4>${dimensions.map(([key, label]) => `<div class="evaluation"><h5>${label}<span>${escape(item[key].score)} / 5</span></h5><p>${escape(item[key].explanation)}</p><details><summary>Supporting evidence</summary>${supportingEvidence(item[key].supporting_evidence, result)}</details></div>`).join('')}</article>`).join('') : '<p class="muted">Evaluations are returned with ranked ideas, not ordinary answers.</p>';
  const tradeoffs = mode === 'ideas' ? (result.tradeoffs.length ? result.tradeoffs.map((tradeoff) => `<article class="tradeoff"><span class="eyebrow">${escape(tradeoff.kind.replaceAll('_', ' '))}</span><h4>${escape(tradeoff.idea_titles.join(' ↔ '))}</h4><p>${escape(tradeoff.explanation)}</p></article>`).join('') : '<p class="muted">No significant score-based trade-off identified.</p>') : '<p class="muted">Trade-offs appear when you generate and rank ideas.</p>';
  return section('Saved sections', result.retrieved_context.length ? result.retrieved_context.map((source, index) => sourceCard(source, index)).join('') : '<p class="muted">No relevant sections were returned.</p>', { open: true, badge: result.retrieved_context.length, key: 'retrieved' }) +
    section('Why It Matters', why, { key: 'why' }) +
    section('Evaluation', evaluation, { key: 'evaluation' }) +
    section('Trade-offs', tradeoffs, { key: 'tradeoffs' }) +
    section('Evidence', result.sources.length ? result.sources.map((source, index) => sourceCard(source, index, 'evidence')).join('') : '<p class="muted">No supporting citations were returned.</p>', { badge: result.sources.length, key: 'evidence' });
}

export function rankingPanel(result, mode) {
  if (!result || mode !== 'ideas') return `<div class="ranking-empty"><div class="empty-bars" aria-hidden="true"><span></span><span></span><span></span></div><h3>Good ideas deserve a closer look.</h3><p>Ask Idea Studio to compare originality, ease of implementation,<br>and potential impact—with the evidence behind each option.</p></div>`;
  if (!result.ranked_ideas.length) return `<div class="ranking-empty"><h3>No ranked ideas yet.</h3><p>${result.status === 'insufficient_evidence' ? 'Your saved sources do not cover enough specific details for grounded ideas yet. Try selecting broader sources or adding another link.' : 'This request did not return ranked ideas.'}</p></div>`;
  return `<p class="ranking-note">${escape(result.decision_support_note)}</p><div class="idea-grid">${result.ranked_ideas.map((item, index) => `<article class="idea-card" data-testid="idea-card" data-idea-id="${escape(item.idea_id || '')}" data-idea-index="${index}">
    <div class="idea-topline"><span class="rank-badge">#${escape(item.rank)}</span><span class="eyebrow">${escape(item.idea.approach.replaceAll('_', ' '))}</span><div class="aggregate"><strong>${item.aggregate_score.toFixed(2)}</strong><span> / 5</span><small>Decision-support score</small></div></div>
    <h3>${escape(item.idea.title)}</h3><p class="idea-description">${escape(item.idea.description)}</p>
    <div class="score-dimensions">${dimensions.map(([key, label]) => `<div class="score-dimension"><div><span>${label}</span><strong>${escape(item[key].score)}<small> / 5</small></strong></div><meter min="0" max="5" value="${escape(item[key].score)}" aria-label="${label} for ${escape(item.idea.title)}">${escape(item[key].score)} out of 5</meter></div>`).join('')}</div>
    <details class="idea-detail"><summary>Rationale & evaluation ${icon('chevron', 13)}</summary><p>${escape(item.idea.rationale)}</p>${dimensions.map(([key, label]) => `<div class="evaluation"><h5>${label} · ${escape(item[key].score)} / 5</h5><p>${escape(item[key].explanation)}</p></div>`).join('')}</details>
    <details class="idea-detail"><summary>Evidence ${icon('chevron', 13)}</summary>${supportingEvidence(item.idea.supporting_evidence, result)}</details>
    <details class="idea-detail"><summary>Ranking calculation ${icon('chevron', 13)}</summary><p class="muted">Backend-provided weighted score; not a confidence estimate.</p><p class="calculation">${dimensions.map(([key, label]) => `${label}: ${escape(item[key].score)} × ${escape(result.weights[key])}`).join('<br>')}<br><strong>Returned aggregate: ${escape(item.aggregate_score)} / 5</strong></p><p class="muted">${escape(result.score_scale)}</p></details>
    ${result.tradeoffs.filter((tradeoff) => tradeoff.idea_titles.includes(item.idea.title)).map((tradeoff) => `<div class="card-tradeoff"><span class="eyebrow">Trade-off</span><p>${escape(tradeoff.explanation)}</p></div>`).join('')}
    <div class="idea-card-extensions" data-slot="idea-actions" hidden></div>
  </article>`).join('')}</div>`;
}
