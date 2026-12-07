/** Composer routing only: backend services own URL validation and source identity. */
export function splitSourceMessage(message) {
  const sources = [];
  const seen = new Set();
  let question = message.replace(/\b[a-z][a-z\d+.-]*:\/\/[^\s<>"'`]+/gi, (match) => {
    let url = match.replace(/[.,!?;:]+$/, '');
    // Prose/Markdown closing punctuation is not part of a URL; balanced URL
    // parentheses (e.g. Wikipedia article names) remain intact.
    for (const [open, close] of [['(', ')'], ['[', ']']]) {
      while (url.endsWith(close) && url.split(close).length > url.split(open).length) url = url.slice(0, -1);
    }
    url = url.replace(/[.,!?;:]+$/, '');
    if (!seen.has(url)) {
      let hostname = '';
      try { hostname = new URL(url).hostname.toLowerCase(); } catch { /* Backend reports invalid input. */ }
      const kind = ['youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be'].includes(hostname) ? 'youtube' : 'webpage';
      sources.push({ url, kind });
      seen.add(url);
    }
    return match.slice(url.length);
  });
  if (sources.length) {
    question = question.replace(/\[([^\]\n]+)\]\(\s*\)/g, '$1').replace(/\(\s*\)|\[\s*\]|<\s*>/g, '')
      .replace(/[ \t]+/g, ' ').trim();
    if (/^[\s:;,.!?()[\]<>"'`]*$/.test(question)) question = '';
  }
  return { question, sources };
}
