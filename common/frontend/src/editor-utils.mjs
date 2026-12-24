// Shared by both OCR editors. Sidecar HTML is untrusted document content.
export function sanitizeEditableHtml(html) {
  const tpl = document.createElement('template');
  tpl.innerHTML = String(html || '');
  const allowed = new Set(['B', 'STRONG', 'I', 'EM', 'U', 'SPAN', 'BR']);
  const drop = new Set(['SCRIPT', 'STYLE', 'IFRAME', 'OBJECT', 'EMBED', 'SVG', 'MATH']);
  const styleRules = {
    'font-weight': /^(?:normal|bold|[1-9]00)$/i,
    'font-style': /^(?:normal|italic|oblique)$/i,
    'text-decoration': /^(?:none|underline|line-through)(?:\s+(?:underline|line-through))*$/i,
    'font-size': /^\d+(?:\.\d+)?(?:px|pt|em|rem|%)$/i,
  };
  const walk = (node) => {
    for (const child of [...node.childNodes]) {
      if (child.nodeType !== 1) continue;
      if (drop.has(child.tagName)) { child.remove(); continue; }
      // Sanitize descendants before unwrapping: otherwise nested <img onerror>
      // or <span onclick> would escape the traversal.
      walk(child);
      if (!allowed.has(child.tagName)) {
        child.replaceWith(...child.childNodes);
        continue;
      }
      for (const attr of [...child.attributes]) {
        if (attr.name.toLowerCase() !== 'style') child.removeAttribute(attr.name);
      }
      if (child.hasAttribute('style')) {
        const keep = [];
        for (const part of child.getAttribute('style').split(';')) {
          const colon = part.indexOf(':');
          if (colon < 0) continue;
          const prop = part.slice(0, colon).trim().toLowerCase();
          const value = part.slice(colon + 1).trim();
          if (styleRules[prop]?.test(value)) keep.push(`${prop}: ${value}`);
        }
        if (keep.length) child.setAttribute('style', keep.join('; '));
        else child.removeAttribute('style');
      }
    }
  };
  walk(tpl.content);
  const output = document.createElement('div');
  output.appendChild(tpl.content.cloneNode(true));
  return output.innerHTML;
}

export function collectEditorParagraphs(root, existing = []) {
  const byId = new Map(existing.map(p => [String(p.id), p]));
  const used = new Set();
  const paragraphs = [];
  const add = (element) => {
    let id = element.dataset?.paraId;
    if (!id || used.has(id)) id = `edit_${globalThis.crypto.randomUUID()}`;
    used.add(id);
    if (element.dataset) element.dataset.paraId = id;
    const original = byId.get(id) || {};
    let text = String(element.innerText ?? element.textContent ?? '').replace(/\u00a0/g, ' ').trim();
    let html = sanitizeEditableHtml(element.innerHTML || '');
    const table = element.tagName === 'TABLE' ? element : element.querySelector?.('table');
    if (table) {
      const rows = [...table.querySelectorAll('tr')].map(row =>
        [...row.children].map(cell => (cell.innerText ?? cell.textContent ?? '').trim().replace(/\|/g, '\\|')));
      if (rows.length) {
        const width = Math.max(...rows.map(row => row.length));
        const lines = rows.map(row => `| ${Array.from({ length: width }, (_, i) => row[i] || '').join(' | ')} |`);
        lines.splice(1, 0, `| ${Array(width).fill('---').join(' | ')} |`);
        text = lines.join('\n');
        html = '';
      }
    }
    if (element.tagName === 'LI') {
      const parent = element.parentElement;
      const ordered = parent?.tagName === 'OL';
      const index = ordered ? [...parent.children].indexOf(element) + Number(parent.start || 1) : 0;
      let number = String(index);
      if (ordered && (parent.style?.listStyleType === 'lower-alpha' || parent.type === 'a')) {
        number = ''; let remaining = Math.max(1,index);
        while (remaining > 0) { remaining--; number = String.fromCharCode(97+remaining%26)+number; remaining = Math.floor(remaining/26); }
      }
      const marker = ordered ? `${number}. ` : '• ';
      text = marker + text;
      html = marker + html;
    }
    let bbox = original.bbox;
    try {
      const value = JSON.parse(element.dataset?.bbox || 'null');
      if (Array.isArray(value) && value.length === 4 && value.every(Number.isFinite)) bbox = value;
    } catch { /* retain original geometry */ }
    const style = element.dataset?.blockStyle
      || (element.classList?.contains('rich-heading1') ? 'heading1'
        : element.classList?.contains('rich-heading2') ? 'heading2'
          : element.classList?.contains('rich-quote') ? 'quote' : original.format?.style || 'body');
    const paragraph = {
      ...original, id, text, html,
      ...(bbox ? { bbox } : {}),
      format: {
        style,
        align: element.style?.textAlign || original.format?.align || '',
        fontSize: element.style?.fontSize || original.format?.fontSize || '',
      },
    };
    if (JSON.stringify(original.bbox) !== JSON.stringify(bbox)) delete paragraph.bbox_quad;
    paragraphs.push(paragraph);
  };
  const walk = (node) => {
    for (const child of [...node.childNodes]) {
      if (child.nodeType === 3) {
        if (child.textContent.trim()) add(child);
      } else if (child.nodeType === 1) {
        if (['UL', 'OL'].includes(child.tagName)
          || (child.tagName === 'DIV' && child.querySelector('p,div,ul,ol,li'))) walk(child);
        else add(child);
      }
    }
  };
  walk(root);
  return paragraphs;
}
