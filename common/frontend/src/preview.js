import { sanitizeEditableHtml, collectEditorParagraphs } from './editor-utils.mjs';
// Preview panel controller. Currently implements PRE-OCR mode only;
// openPostOcr will be added in Phase 4.
//
// Public exports:
//   openPreOcr(api, file)  — file = { path, name, kind }
//   parseRange(str, total) — "1-3, 5, 8" → Set<int>
//   serializeRange(set, total) — Set<int> → "1-3, 5, 8"
//   getStateForFile(path)  — read saved {includedPages, rotations}

const PREFS_KEY = 'batchocr.preview.v1';
const CONFIDENCE_THRESHOLD_KEY = 'batchocr.confidenceThreshold.v1';
const DEFAULT_CONFIDENCE_THRESHOLD = 70;
const LAZY_THRESHOLD = 100;  // pages ≥ this → lazy-load thumbnails
const THUMB_DPI = 120;       // crisp at ~700px display width for A4
const $ = (sel, root = document) => root.querySelector(sel);

// LRU-style page render cache. Bounded to keep memory reasonable.
const PAGE_CACHE_MAX = 10;
const pageCache = new Map();   // key → {data_uri, w, h}
let previewStateSaveQueue = Promise.resolve();
let previewStateSaveError = '';

function cacheKey(path, page, rotation, dpi) {
  return `${path}|${page}|${rotation}|${dpi}`;
}
function cacheGet(key) {
  if (!pageCache.has(key)) return undefined;
  // Refresh LRU order: delete and re-insert
  const v = pageCache.get(key);
  pageCache.delete(key);
  pageCache.set(key, v);
  return v;
}
function cacheSet(key, val) {
  if (pageCache.has(key)) pageCache.delete(key);
  pageCache.set(key, val);
  while (pageCache.size > PAGE_CACHE_MAX) {
    // Evict oldest (first inserted)
    const first = pageCache.keys().next().value;
    pageCache.delete(first);
  }
}
function cacheClear() {
  pageCache.clear();
}

function isScrollablePane(container, slack = 80) {
  return !!container && container.scrollHeight > container.clientHeight + slack;
}

function setPaneScrollEdge(container, edge = 'top') {
  if (!container) return;
  const apply = () => {
    container.scrollTop = edge === 'bottom'
      ? Math.max(0, container.scrollHeight - container.clientHeight)
      : 0;
  };
  requestAnimationFrame(() => {
    apply();
    setTimeout(apply, 140);
  });
}

function attachPaneScrollSync(left, right) {
  if (!left || !right) return;
  if (left.__pairedScrollSyncHandler) left.removeEventListener('scroll', left.__pairedScrollSyncHandler);
  if (right.__pairedScrollSyncHandler) right.removeEventListener('scroll', right.__pairedScrollSyncHandler);
  let locked = false;
  const sync = (src, dst) => {
    if (locked || !isScrollablePane(src, 10)) return;
    const srcMax = Math.max(1, src.scrollHeight - src.clientHeight);
    const dstMax = Math.max(0, dst.scrollHeight - dst.clientHeight);
    locked = true;
    dst.scrollTop = dstMax ? (src.scrollTop / srcMax) * dstMax : 0;
    setTimeout(() => { locked = false; }, 0);
  };
  left.__pairedScrollSyncHandler = () => sync(left, right);
  right.__pairedScrollSyncHandler = () => sync(right, left);
  left.addEventListener('scroll', left.__pairedScrollSyncHandler, { passive: true });
  right.addEventListener('scroll', right.__pairedScrollSyncHandler, { passive: true });
}

function attachAutoPageScroll(container, opts = {}) {
  if (!container) return;
  if (container.__autoPageScrollHandler) {
    container.removeEventListener('scroll', container.__autoPageScrollHandler);
  }
  let ready = false;
  let lastTop = container.scrollTop;
  setTimeout(() => { ready = true; }, 450);
  const handler = () => {
    const top = container.scrollTop;
    const delta = top - lastTop;
    lastTop = top;
    if (!ready || !isScrollablePane(container)) return;
    const state = opts.state?.();
    if (state && Number(state.autoScrollBusyUntil || 0) > Date.now()) return;
    const current = Number(opts.current?.() || 0);
    const max = Number(opts.max?.() || 0);
    const nearBottom = top + container.clientHeight >= container.scrollHeight - 60;
    const nearTop = top <= 8;
    if (delta > 0 && nearBottom && current < max) {
      ready = false;
      if (state) state.autoScrollBusyUntil = Date.now() + 900;
      opts.go?.(current + 1, 'top');
    } else if (delta < 0 && nearTop && current > 0) {
      ready = false;
      if (state) state.autoScrollBusyUntil = Date.now() + 900;
      opts.go?.(current - 1, 'bottom');
    }
  };
  container.__autoPageScrollHandler = handler;
  container.addEventListener('scroll', handler, { passive: true });
}

function loadAll() {
  try { return JSON.parse(localStorage.getItem(PREFS_KEY) || '{}'); }
  catch { return {}; }
}
function saveAll(obj) {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(obj)); }
  catch (e) { console.warn('preview savePrefs failed:', e); }
}
function loadConfidenceThreshold() {
  const raw = parseInt(localStorage.getItem(CONFIDENCE_THRESHOLD_KEY) || '', 10);
  if (!Number.isInteger(raw)) return DEFAULT_CONFIDENCE_THRESHOLD;
  return Math.max(0, Math.min(100, raw));
}
function saveConfidenceThreshold(value) {
  const parsed = parseInt(value, 10);
  const clamped = Math.max(0, Math.min(100, Number.isFinite(parsed) ? parsed : DEFAULT_CONFIDENCE_THRESHOLD));
  try { localStorage.setItem(CONFIDENCE_THRESHOLD_KEY, String(clamped)); }
  catch (e) { console.warn('confidence threshold save failed:', e); }
  return clamped;
}
export function getStateForFile(path) {
  const all = loadAll();
  return all[path] || { includedPages: null, rotations: {} };
}
function setStateForFile(path, state) {
  const all = loadAll();
  all[path] = state;
  saveAll(all);
  if (apiRef?.save_preview_state) {
    const snapshot = JSON.parse(JSON.stringify(state));
    previewStateSaveQueue = previewStateSaveQueue.then(async () => {
      const result = await apiRef.save_preview_state(path,snapshot);
      if (!result?.ok) throw new Error(result?.error || 'Selecția paginilor nu a fost salvată');
      previewStateSaveError = '';
    }).catch(error => {
      previewStateSaveError = error?.message || String(error);
      $('#preview-mode-label').textContent = `Eroare salvare pagini: ${previewStateSaveError}`;
    });
  }
}

async function loadStateForFile(path) {
  await previewStateSaveQueue;
  if (previewStateSaveError) throw new Error(previewStateSaveError);
  const local = getStateForFile(path);
  if (!apiRef?.load_preview_state) return local;
  const result = await apiRef.load_preview_state(path);
  if (!result?.ok) throw new Error(result?.error || 'Selecția paginilor nu poate fi citită');
  if (result.found) {
    const all = loadAll(); all[path] = result.state; saveAll(all);
    return result.state;
  }
  if (loadAll()[path] && apiRef.save_preview_state) {
    const saved = await apiRef.save_preview_state(path,local);
    if (!saved?.ok) throw new Error(saved?.error || 'Selecția paginilor nu poate fi salvată');
  }
  return local;
}

window.__batchocrPreviewStateChanged = (path,state) => {
  const all = loadAll();
  if (JSON.stringify(all[path]) === JSON.stringify(state)) return;
  all[path] = state; saveAll(all);
  if (currentFile?.path !== path || postState) return;
  rotations = {...(state.rotations || {})};
  included = state.includedPages == null ? new Set(thumbs.map(page=>page.page)) : new Set(state.includedPages);
  if (preprocState) void showPreprocessPage(preprocState.pageIdx);
  else {
    for (const thumbnail of thumbs) thumbnail.data_uri = '';
    renderThumbs(false); setupLazyLoader(true);
  }
};

// ── Range parse/serialize ──
export function parseRange(str, total) {
  const out = new Set();
  if (!str || !str.trim()) return out;
  for (const part of str.split(/[;,]/)) {
    const p = part.trim();
    if (!p) continue;
    if (/^\d+\s*-\s*\d+$/.test(p)) {
      const [a, b] = p.split('-').map(s => parseInt(s.trim(), 10));
      if (Number.isInteger(a) && Number.isInteger(b)) {
        const lo = Math.max(1, Math.min(a, b));
        const hi = Math.min(total, Math.max(a, b));
        for (let i = lo; i <= hi; i++) out.add(i);
      }
    } else if (/^\d+$/.test(p)) {
      const n = parseInt(p, 10);
      if (Number.isInteger(n) && n >= 1 && n <= total) out.add(n);
    }
  }
  return out;
}
export function serializeRange(set, total) {
  const sorted = [...set].filter(n => n >= 1 && n <= total).sort((a, b) => a - b);
  if (sorted.length === 0) return '';
  const parts = [];
  let start = sorted[0], prev = sorted[0];
  for (let i = 1; i <= sorted.length; i++) {
    const n = sorted[i];
    if (n === prev + 1) { prev = n; continue; }
    parts.push(start === prev ? `${start}` : `${start}-${prev}`);
    start = prev = n;
  }
  return parts.join(', ');
}

// Afișează un mesaj de eroare/stare în fereastra de preview — fără `alert()`,
// care pe macOS + pywebview poate declanșa crash în WebKit.
function showPreviewMessage(file, mode, text) {
  const title = $('#preview-title');
  const modeLabel = $('#preview-mode-label');
  const thumbs = $('#preview-thumbs');
  const split = $('#preview-split');
  const compare = $('#preview-compare');
  const preToolbar = $('#preview-preocr-toolbar');
  const postToolbar = $('#preview-postocr-toolbar');
  const preprocessToolbar = $('#preview-preprocess-toolbar');
  if (title) title.textContent = file?.name || '';
  if (modeLabel) modeLabel.textContent = mode;
  if (preToolbar) preToolbar.hidden = true;
  if (postToolbar) postToolbar.hidden = true;
  if (preprocessToolbar) preprocessToolbar.hidden = true;
  if (split) split.hidden = true;
  if (compare) compare.hidden = true;
  if (thumbs) {
    thumbs.hidden = false;
    thumbs.textContent = '';
    const p = document.createElement('p');
    p.style.padding = '24px';
    p.style.color = '#555';
    p.style.fontSize = '14px';
    p.style.maxWidth = '560px';
    p.textContent = text;
    thumbs.appendChild(p);
  }
}

function splitTextParagraphs(text) {
  return String(text || '')
    .split(/\n\s*\n/g)
    .map((p) => p.trim())
    .filter(Boolean);
}

function markdownTableElement(text) {
  const lines = String(text || '')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  const tableLines = lines.filter((line) => line.startsWith('|') && line.endsWith('|') && line.split('|').length >= 3);
  if (tableLines.length < 2 || tableLines.length !== lines.length) return null;
  const rows = [];
  for (const line of tableLines) {
    const cells = line.replace(/^\|/, '').replace(/\|$/, '').split('|').map((cell) => cell.trim().replace(/\\\|/g, '|'));
    if (cells.length && cells.every((cell) => /^:?-{3,}:?$/.test(cell || ''))) continue;
    rows.push(cells);
  }
  if (!rows.length || Math.max(...rows.map((row) => row.length)) < 2) return null;
  const width = Math.max(...rows.map((row) => row.length));
  const table = document.createElement('table');
  table.className = 'preview-ocr-table';
  rows.forEach((row, rowIdx) => {
    const tr = document.createElement('tr');
    for (let i = 0; i < width; i++) {
      const cell = document.createElement(rowIdx === 0 ? 'th' : 'td');
      cell.textContent = row[i] || '';
      tr.appendChild(cell);
    }
    table.appendChild(tr);
  });
  return table;
}

async function buildFallbackSidecar(api, file, destDir) {
  let output;
  try {
    output = await api.load_output_text(file.path, destDir || '');
  } catch (e) {
    console.warn('load_output_text failed:', e);
    return null;
  }
  if (!output || !output.ok || !String(output.text || '').trim()) {
    return null;
  }

  let pageCount = 1;
  try {
    pageCount = Math.max(1, await api.get_pdf_page_count(file.path));
  } catch (e) {
    console.warn('fallback get_pdf_page_count failed:', e);
  }

  const paragraphs = splitTextParagraphs(output.text);
  const perPage = Math.max(1, Math.ceil(Math.max(1, paragraphs.length) / pageCount));
  const pages = Array.from({ length: pageCount }, (_, i) => {
    const pageNo = i + 1;
    const slice = paragraphs.slice(i * perPage, (i + 1) * perPage);
    return {
      page: pageNo,
      original_page: pageNo,
      rotation_applied: 0,
      width_px: 1,
      height_px: 1,
      paragraphs: slice.map((text, j) => ({
        id: `fallback_${pageNo}_${j}`,
        bbox: [0, j, 1, 1],
        text,
      })),
      words: [],
    };
  });

  return {
    version: 1,
    source_path: file.path,
    engine: `fallback-${output.source || 'text'}`,
    dpi: 150,
    pages,
  };
}

function setImagePaneMessage(text) {
  const wrap = document.querySelector('.preview-image-wrap');
  if (!wrap) return;
  let msg = wrap.querySelector('.preview-image-message');
  if (!msg) {
    msg = document.createElement('div');
    msg.className = 'preview-image-message';
    wrap.appendChild(msg);
  }
  msg.textContent = text || '';
  msg.hidden = !text;
}

// ── Pre-OCR state (module-scoped; only one preview can be open at a time) ──
let apiRef = null;
let currentFile = null;
let thumbs = [];         // [{page, data_uri, w, h}]
let included = new Set();
let rotations = {};      // {page: deg}
let _toolbarWired = false;
let _rangeDebounce = null;

// ── Post-OCR state ──
let postState = null;   // { sidecar, pageIdx, zoom } while open, null otherwise
let _postToolbarWired = false;
let _postEditMode = false;
let _postDirty = false;
let _postEditRevision = 0;
let _postRenderSeq = 0;
let _openSeq = 0;
let _acceptedWords = new Set();
let _ignoredSuspects = new Set();

let preprocState = null; // { file, pageIdx, totalPages, options }
let _preprocToolbarWired = false;
let _preprocRenderSeq = 0;
let _activeRichParagraph = null;

// ── Lazy thumbnail loader (for PDFs with ≥ LAZY_THRESHOLD pages) ──
let _thumbObserver = null;

// Note: in standalone-window mode the preview lives in its own OS window
// (preview.html). Close/backdrop/Escape handlers from the old modal overlay
// have been removed — the native window chrome handles closing.

function resetPreviewMode() {
  _openSeq++;
  _postRenderSeq++;
  _preprocRenderSeq++;
  postState = null;
  preprocState = null;
  _postEditMode = false;
  _postDirty = false;
  _activeRichParagraph = null;
  const preToolbar = $('#preview-preocr-toolbar');
  const postToolbar = $('#preview-postocr-toolbar');
  const preprocessToolbar = $('#preview-preprocess-toolbar');
  const thumbsRoot = $('#preview-thumbs');
  const split = $('#preview-split');
  const compare = $('#preview-compare');
  if (preToolbar) preToolbar.hidden = true;
  if (postToolbar) postToolbar.hidden = true;
  if (preprocessToolbar) preprocessToolbar.hidden = true;
  if (thumbsRoot) {
    thumbsRoot.hidden = true;
    thumbsRoot.textContent = '';
  }
  if (split) split.hidden = true;
  if (compare) compare.hidden = true;
  setImagePaneMessage('');
}

export async function openPreOcr(api, file) {
  if (_postDirty) { await saveCorrections(); if (_postDirty) return; }
  resetPreviewMode();
  const openSeq = _openSeq;
  apiRef = api;
  currentFile = file;
  let state;
  try { state = await loadStateForFile(file.path); }
  catch(error) { showPreviewMessage(file,'eroare selecție pagini',error.message); return; }
  if (openSeq !== _openSeq) return;
  rotations = { ...(state.rotations || {}) };

  // Switch panel into pre-OCR mode
  $('#preview-title').textContent = file.name;
  $('#preview-mode-label').textContent = 'selectare pagini + rotire';
  $('#preview-preocr-toolbar').hidden = false;
  $('#preview-postocr-toolbar').hidden = true;
  $('#preview-preprocess-toolbar').hidden = true;
  $('#preview-thumbs').hidden = false;
  $('#preview-split').hidden = true;
  $('#preview-compare').hidden = true;

  $('#preview-thumbs').textContent = 'Se încarcă…';

  // Determine page count — if ≥ LAZY_THRESHOLD, lazy-load thumbnails per-page.
  let pageCount;
  try {
    pageCount = await api.get_pdf_page_count(file.path);
  } catch (e) {
    console.warn('get_pdf_page_count failed:', e);
    pageCount = 0;
  }

  if (openSeq !== _openSeq) return;
  if (pageCount === 0) {
    $('#preview-thumbs').textContent = 'Eroare la încărcare preview.';
    return;
  }

  if (pageCount < LAZY_THRESHOLD) {
    // Small doc: eager render (current behaviour)
    try {
      thumbs = await api.render_thumbnails(file.path, rotations, THUMB_DPI);
    } catch (e) {
      console.warn('render_thumbnails failed:', e);
      $('#preview-thumbs').textContent = 'Eroare la încărcare preview.';
      return;
    }
  } else {
    // Large doc: placeholder entries that get filled on intersection.
    thumbs = Array.from({ length: pageCount }, (_, i) => ({
      page: i + 1,
      data_uri: '',   // empty = placeholder; renderThumbs treats this as "loading"
      w: 0, h: 0,
    }));
  }

  if (openSeq !== _openSeq) return;
  if (state.includedPages == null) {
    included = new Set(thumbs.map(t => t.page));
  } else {
    included = new Set(state.includedPages);
  }

  wireToolbar();
  renderThumbs(false);
  setupLazyLoader(pageCount >= LAZY_THRESHOLD);
}

export async function openPreprocessPreview(api, file, options = {}) {
  if (_postDirty) { await saveCorrections(); if (_postDirty) return; }
  resetPreviewMode();
  const openSeq = _openSeq;
  apiRef = api;
  currentFile = file;
  let state;
  try { state = await loadStateForFile(file.path); }
  catch(error) { showPreviewMessage(file,'eroare selecție pagini',error.message); return; }
  if (openSeq !== _openSeq) return;
  rotations = { ...(state.rotations || {}) };

  let totalPages = 0;
  try {
    totalPages = await api.get_pdf_page_count(file.path);
  } catch (e) {
    console.warn('get_pdf_page_count failed:', e);
  }
  if (openSeq !== _openSeq) return;
  if (!totalPages) totalPages = 1;
  thumbs = Array.from({ length: totalPages }, (_, i) => ({ page: i + 1, data_uri: '', w: 0, h: 0 }));
  included = state.includedPages == null
    ? new Set(thumbs.map(t => t.page))
    : new Set(state.includedPages);

  $('#preview-title').textContent = file.name;
  $('#preview-mode-label').textContent = 'editare preprocesare';
  $('#preview-preocr-toolbar').hidden = true;
  $('#preview-postocr-toolbar').hidden = true;
  $('#preview-preprocess-toolbar').hidden = false;
  $('#preview-thumbs').hidden = true;
  $('#preview-split').hidden = true;
  $('#preview-compare').hidden = false;

  preprocState = {
    file,
    pageIdx: 0,
    totalPages,
    options: options || {},
  };

  wirePreprocessToolbar();
  $('#preview-preprocess-page-total').textContent = totalPages;
  $('#preview-preprocess-page-input').max = totalPages;
  updatePreprocessSelectionControls();
  await showPreprocessPage(0);
}

function renderThumbs(persistSelection = true) {
  const root = $('#preview-thumbs');
  root.textContent = '';
  for (const t of thumbs) {
    const div = document.createElement('div');
    div.className = 'preview-thumb' + (included.has(t.page) ? '' : ' excluded');
    div.dataset.page = t.page;

    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'thumb-checkbox';
    cb.checked = included.has(t.page);
    cb.addEventListener('click', (e) => e.stopPropagation());
    cb.addEventListener('change', () => toggleInclude(t.page, cb.checked));

    const rot = document.createElement('button');
    rot.className = 'thumb-rotate';
    rot.title = 'Rotește 90°';
    rot.textContent = '↻';
    rot.addEventListener('click', (e) => { e.stopPropagation(); rotateOne(t.page); });

    const img = document.createElement('img');
    if (t.data_uri) {
      img.src = t.data_uri;
    } else {
      img.dataset.placeholder = '1';
      img.style.minHeight = '220px';        // reserve space so IntersectionObserver works
      img.style.background = '#e5e5e5';
    }
    img.alt = `Pagina ${t.page}`;

    const label = document.createElement('div');
    label.className = 'page-num';
    const rotLabel = rotations[t.page] ? ` · ${rotations[t.page]}°` : '';
    label.textContent = `Pagina ${t.page}${rotLabel}`;

    div.appendChild(cb);
    div.appendChild(rot);
    div.appendChild(img);
    div.appendChild(label);
    root.appendChild(div);
  }
  updateCountAndRange(persistSelection);
}

function updateCountAndRange(persistSelection = true) {
  const total = thumbs.length;
  $('#preview-selected-count').textContent = `${included.size} / ${total} selectate`;
  $('#preview-range-input').value = serializeRange(included, total);
  if (persistSelection) persist();
}

function persist() {
  if (!currentFile) return;
  const total = thumbs.length;
  const includedList = [...included].sort((a, b) => a - b);
  const allIncluded =
    includedList.length === total &&
    thumbs.every(t => included.has(t.page));
  setStateForFile(currentFile.path, {
    includedPages: allIncluded ? null : includedList,
    rotations: { ...rotations },
  });
}

function toggleInclude(page, checked) {
  if (checked) included.add(page); else included.delete(page);
  const div = document.querySelector(`.preview-thumb[data-page="${page}"]`);
  if (div) div.classList.toggle('excluded', !checked);
  updateCountAndRange();
}

async function rotateOne(page) {
  if (!currentFile) return;
  const file = currentFile, openSeq = _openSeq;
  const cur = rotations[page] || 0;
  const next = (cur + 90) % 360;
  if (next === 0) delete rotations[page];
  else rotations[page] = next;
  persist();
  try {
    const fresh = await apiRef.render_thumbnail(file.path, page, next, THUMB_DPI);
    if (currentFile !== file || openSeq !== _openSeq || (rotations[page] || 0) !== next) return;
    const idx = thumbs.findIndex(t => t.page === page);
    if (idx >= 0) thumbs[idx] = fresh;
  } catch (e) {
    console.warn('render_thumbnail failed:', e);
  }
  if (currentFile !== file || openSeq !== _openSeq) return;
  renderThumbs(false);
  setupLazyLoader(thumbs.length >= LAZY_THRESHOLD);
}

function setupLazyLoader(isLazy) {
  // Disconnect any prior observer (e.g., previous file opened)
  if (_thumbObserver) {
    _thumbObserver.disconnect();
    _thumbObserver = null;
  }
  if (!isLazy) return;

  const root = $('#preview-thumbs');
  _thumbObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const div = entry.target;
      const img = div.querySelector('img[data-placeholder="1"]');
      if (!img) { _thumbObserver.unobserve(div); continue; }
      const page = parseInt(div.dataset.page, 10);
      if (!Number.isInteger(page)) { _thumbObserver.unobserve(div); continue; }
      _thumbObserver.unobserve(div);  // only load once
      loadThumbnail(page).catch(e => console.warn('lazy thumb failed:', e));
    }
  }, { root, rootMargin: '200px' });   // start fetching 200px before viewport

  // Observe all current placeholders
  root.querySelectorAll('.preview-thumb').forEach(div => {
    const hasPlaceholder = div.querySelector('img[data-placeholder="1"]');
    if (hasPlaceholder) _thumbObserver.observe(div);
  });
}

async function loadThumbnail(page) {
  if (!currentFile) return;
  const file = currentFile, openSeq = _openSeq;
  const rot = rotations[page] || 0;
  let fresh;
  try {
    fresh = await apiRef.render_thumbnail(file.path, page, rot, THUMB_DPI);
  } catch (e) {
    console.warn('render_thumbnail failed for page', page, e);
    return;
  }
  if (currentFile !== file || openSeq !== _openSeq || (rotations[page] || 0) !== rot) return;
  const idx = thumbs.findIndex(t => t.page === page);
  if (idx >= 0) thumbs[idx] = fresh;

  // Update the DOM in-place without full re-render
  const div = document.querySelector(`.preview-thumb[data-page="${page}"]`);
  if (!div) return;
  const img = div.querySelector('img');
  if (!img) return;
  img.src = fresh.data_uri;
  img.removeAttribute('data-placeholder');
  img.style.minHeight = '';
  img.style.background = '';
}

function wireToolbar() {
  if (_toolbarWired) return;
  _toolbarWired = true;

  // Note: close button, backdrop click, and Escape key are wired globally
  // at module load (see initPanelGlobals above) so they work in both
  // pre-OCR and post-OCR modes even if wireToolbar was never invoked.

  $('#preview-btn-all').addEventListener('click', () => {
    included = new Set(thumbs.map(t => t.page));
    renderThumbs();
  });
  $('#preview-btn-none').addEventListener('click', () => {
    included = new Set();
    renderThumbs();
  });
  $('#preview-btn-invert').addEventListener('click', () => {
    const cur = included;
    included = new Set(thumbs.filter(t => !cur.has(t.page)).map(t => t.page));
    renderThumbs();
  });

  $('#preview-range-input').addEventListener('input', () => {
      const total = thumbs.length;
      included = parseRange($('#preview-range-input').value, total);
      // Re-render checkboxes in-place WITHOUT clobbering the input value
      thumbs.forEach(t => {
        const div = document.querySelector(`.preview-thumb[data-page="${t.page}"]`);
        if (!div) return;
        const cb = div.querySelector('.thumb-checkbox');
        cb.checked = included.has(t.page);
        div.classList.toggle('excluded', !included.has(t.page));
      });
      $('#preview-selected-count').textContent = `${included.size} / ${total} selectate`;
      persist();
  });
}

function closePreview() {
  // In standalone-window mode, native OS window chrome handles closing.
  // This helper still runs for cleanup (cache clear, observer disconnect)
  // if invoked by code paths, but the window itself stays visible.
  currentFile = null;
  thumbs = [];
  included = new Set();
  rotations = {};
  postState = null;
  preprocState = null;
  _ignoredSuspects = new Set();
  cacheClear();
  if (_thumbObserver) {
    _thumbObserver.disconnect();
    _thumbObserver = null;
  }
  // Note: closing the OS window is handled natively. Python intercepts
  // the close event and hides the window instead of destroying it, so
  // subsequent opens are instant and don't spawn a new NSApp on macOS.
}

async function showPreprocessPage(idx) {
  if (!preprocState) return;
  const seq = ++_preprocRenderSeq;
  preprocState.pageIdx = idx;
  const pageNo = idx + 1;
  const rotation = rotations[pageNo] || 0;
  $('#preview-preprocess-page-input').value = pageNo;
  const includedLabel = included.has(pageNo) ? 'inclusă' : 'exclusă';
  const rotLabel = rotation ? ` · ${rotation}°` : '';
  $('#preview-preprocess-label').textContent = `Pagina ${pageNo} / ${preprocState.totalPages} · ${includedLabel}${rotLabel} · se actualizează`;
  const left = $('#preview-compare-original');
  const right = $('#preview-compare-processed');
  try {
    const res = await apiRef.render_preprocessing_preview(
      preprocState.file.path,
      pageNo,
      rotation,
      Number(preprocState.options?.dpi) || 150,
      preprocState.options || {},
    );
    if (!res || !res.original || !res.processed) {
      throw new Error(res?.error || 'invalid preprocessing preview');
    }
    if (seq !== _preprocRenderSeq || !preprocState) return;
    left.src = res.original.data_uri;
    right.src = res.processed.data_uri;
    left.style.width = (res.original.w || 0) + 'px';
    left.style.height = (res.original.h || 0) + 'px';
    right.style.width = (res.processed.w || 0) + 'px';
    right.style.height = (res.processed.h || 0) + 'px';
    $('#preview-preprocess-label').textContent = `Pagina ${pageNo} / ${preprocState.totalPages} · ${includedLabel}${rotLabel}`;
    updatePreprocessSelectionControls();
    wirePreprocessAutoScroll();
  } catch (e) {
    if (seq !== _preprocRenderSeq) return;
    console.warn('render_preprocessing_preview failed:', e);
    showPreviewMessage(preprocState.file, 'preprocesare indisponibilă',
      'Nu am putut randa comparația before/after pentru preprocesare.');
  }
}

function wirePreprocessAutoScroll() {
  if (!preprocState) return;
  const frames = Array.from(document.querySelectorAll('.preview-compare-frame'));
  const left = frames[0];
  const right = frames[1];
  if (!left || !right) return;
  attachPaneScrollSync(left, right);
  const go = (idx, edge = 'top') => {
    if (!preprocState) return;
    const max = preprocState.totalPages - 1;
    preprocState.pendingScrollEdge = edge;
    showPreprocessPage(Math.max(0, Math.min(max, idx)));
  };
  const opts = {
    state: () => preprocState,
    current: () => preprocState?.pageIdx || 0,
    max: () => (preprocState?.totalPages || 1) - 1,
    go,
  };
  attachAutoPageScroll(left, opts);
  attachAutoPageScroll(right, opts);
  const edge = preprocState.pendingScrollEdge || 'top';
  delete preprocState.pendingScrollEdge;
  setPaneScrollEdge(left, edge);
  setPaneScrollEdge(right, edge);
}

function updatePreprocessSelectionControls() {
  if (!preprocState) return;
  const total = preprocState.totalPages;
  const range = $('#preview-preprocess-range-input');
  const count = $('#preview-preprocess-selected-count');
  if (range) range.value = serializeRange(included, total);
  if (count) count.textContent = `${included.size} / ${total} selectate`;
}

async function updatePreprocessPreviewOptions(options = {}) {
  if (!preprocState) return false;
  preprocState.options = options || {};
  await showPreprocessPage(preprocState.pageIdx);
  return true;
}

window.__batchocrUpdatePreprocessPreview = updatePreprocessPreviewOptions;

function wirePreprocessToolbar() {
  if (_preprocToolbarWired) return;
  _preprocToolbarWired = true;

  const go = (idx) => {
    if (!preprocState) return;
    const max = preprocState.totalPages - 1;
    const clamped = Math.max(0, Math.min(max, idx));
    showPreprocessPage(clamped);
  };

  $('#preview-preprocess-first').addEventListener('click', () => go(0));
  $('#preview-preprocess-last').addEventListener('click', () => preprocState && go(preprocState.totalPages - 1));
  $('#preview-preprocess-prev').addEventListener('click', () => preprocState && go(preprocState.pageIdx - 1));
  $('#preview-preprocess-next').addEventListener('click', () => preprocState && go(preprocState.pageIdx + 1));
  $('#preview-preprocess-page-input').addEventListener('change', () => {
    const n = parseInt($('#preview-preprocess-page-input').value, 10);
    if (Number.isInteger(n)) go(n - 1);
  });
  $('#preview-preprocess-all').addEventListener('click', () => {
    if (!preprocState) return;
    included = new Set(Array.from({ length: preprocState.totalPages }, (_, i) => i + 1));
    persist();
    updatePreprocessSelectionControls();
    showPreprocessPage(preprocState.pageIdx);
  });
  $('#preview-preprocess-none').addEventListener('click', () => {
    if (!preprocState) return;
    included = new Set();
    persist();
    updatePreprocessSelectionControls();
    showPreprocessPage(preprocState.pageIdx);
  });
  $('#preview-preprocess-invert').addEventListener('click', () => {
    if (!preprocState) return;
    const cur = included;
    included = new Set(
      Array.from({ length: preprocState.totalPages }, (_, i) => i + 1)
        .filter((page) => !cur.has(page))
    );
    persist();
    updatePreprocessSelectionControls();
    showPreprocessPage(preprocState.pageIdx);
  });
  $('#preview-preprocess-range-input').addEventListener('input', () => {
      if (!preprocState) return;
      included = parseRange($('#preview-preprocess-range-input').value, preprocState.totalPages);
      persist();
      $('#preview-preprocess-selected-count').textContent = `${included.size} / ${preprocState.totalPages} selectate`;
  });
  $('#preview-preprocess-range-input').addEventListener('change', () => {
    if (preprocState) showPreprocessPage(preprocState.pageIdx);
  });
  $('#preview-preprocess-rotate').addEventListener('click', () => {
    if (!preprocState) return;
    const page = preprocState.pageIdx + 1;
    const next = ((rotations[page] || 0) + 90) % 360;
    if (next === 0) delete rotations[page];
    else rotations[page] = next;
    persist();
    showPreprocessPage(preprocState.pageIdx);
  });
}

// ── Post-OCR viewer ──────────────────────────────────────────────────────
// Opens the read-only preview for a file that has already been OCR'd.
// Loads the sidecar JSON, renders the first page image + text, wires
// navigation. Click-to-highlight is a Phase 5 concern — not here.

export async function openPostOcr(api, file, destDir) {
  if (_postDirty) { await saveCorrections(); if (_postDirty) return; }
  resetPreviewMode();
  const openSeq = _openSeq;
  apiRef = api;
  currentFile = file;

  // Evităm `alert()` nativ — pe macOS + pywebview modal-ul sincron poate
  // destabiliza event-loop-ul Cocoa și duce la „Python quit unexpectedly".
  // Afișăm erorile in-window, în zona de thumbnails.
  $('#preview-title').textContent = file.name;
  $('#preview-mode-label').textContent = 'se încarcă postprocesarea OCR';
  $('#preview-preocr-toolbar').hidden = true;
  $('#preview-postocr-toolbar').hidden = true;
  $('#preview-preprocess-toolbar').hidden = true;
  $('#preview-thumbs').hidden = true;
  $('#preview-split').hidden = true;
  $('#preview-compare').hidden = true;

  let sidecar;
  try {
    sidecar = await api.load_sidecar(file.path, destDir || '');
  } catch (e) {
    console.warn('load_sidecar failed:', e);
    sidecar = null;
  }
  if (openSeq !== _openSeq) return;
  if (!sidecar) {
    sidecar = await buildFallbackSidecar(api, file, destDir || '');
  }
  if (!sidecar || !Array.isArray(sidecar.pages) || sidecar.pages.length === 0) {
    const fallback = await buildFallbackSidecar(api, file, destDir || '');
    if (fallback) sidecar = fallback;
  }
  if (!sidecar || !Array.isArray(sidecar.pages) || sidecar.pages.length === 0) {
    showPreviewMessage(file, 'preview indisponibil',
      'Nu s-a găsit text OCR pentru afișare. Re-rulează cu .txt sau sidecar activ.');
    return;
  }
  if (openSeq !== _openSeq) return;
  sidecar.source_path = sidecar.source_path || file.path;

  // Switch panel into post-OCR mode
  $('#preview-title').textContent = file.name;
  $('#preview-mode-label').textContent = `editare postprocesare OCR (${sidecar.engine})`;
  $('#preview-preocr-toolbar').hidden = true;
  $('#preview-postocr-toolbar').hidden = false;
  $('#preview-thumbs').hidden = true;
  $('#preview-split').hidden = false;
  $('#preview-compare').hidden = true;

  postState = {
    sidecar,
    pageIdx: 0,
    zoom: 1,
    currentPageIdx: -1,
    destDir: destDir || '',
    pendingEdits: {},
    suspects: [],
  };
  _acceptedWords = new Set();
  _ignoredSuspects = new Set();
  setEditMode(false);
  setDirty(false);
  $('#preview-page-total').textContent = sidecar.pages.length;
  $('#preview-page-input').max = sidecar.pages.length;
  $('#preview-zoom-label').textContent = '100%';
  $('#preview-confidence-threshold').value = loadConfidenceThreshold();

  wirePostToolbar();

  try {
    const outs = await apiRef.list_output_files(file.path, destDir || '');
    $('#preview-open-txt').hidden = !outs.txt;
    $('#preview-open-docx').hidden = !outs.docx;
    $('#preview-open-pdf').hidden = !outs.pdf;
  } catch (e) {
    console.warn('list_output_files failed:', e);
    $('#preview-open-txt').hidden = true;
    $('#preview-open-docx').hidden = true;
    $('#preview-open-pdf').hidden = true;
  }

  if (openSeq !== _openSeq) return;
  postState.needsFit = true;
  await showPostPage(0);
}

async function showPostPage(idx) {
  if (!postState) return;
  captureCurrentPageEdits();
  const state = postState;
  const seq = ++_postRenderSeq;
  postState.pageIdx = idx;
  const page = postState.sidecar.pages[idx];
  $('#preview-page-input').value = idx + 1;

  // Render image
  const img = $('#preview-image');
  const RENDER_DPI = 150;
  setImagePaneMessage('');
  const key = cacheKey(
    postState.sidecar.source_path,
    page.original_page,
    page.rotation_applied || 0,
    RENDER_DPI,
  );
  let rendered = cacheGet(key);
  if (!rendered) {
    try {
      rendered = await apiRef.render_page(
        postState.sidecar.source_path,
        page.original_page,
        page.rotation_applied || 0,
        RENDER_DPI,
      );
      cacheSet(key, rendered);
    } catch (e) {
      console.warn('render_page failed:', e);
      rendered = null;
    }
  }

  if (postState !== state || seq !== _postRenderSeq) return;
  const canvas = $('#preview-overlay-canvas');
  if (rendered) {
    img.hidden = false;
    canvas.hidden = false;
    img.src = rendered.data_uri;

    const wrap = document.querySelector('.preview-image-wrap');
    if (postState.needsFit && wrap) {
      // Inner usable width: clientWidth minus the 12px*2 padding visible padding.
      const usable = Math.max(100, wrap.clientWidth - 24);
      const fitZoom = Math.max(0.25, Math.min(4.0, usable / rendered.w));
      postState.zoom = Math.round(fitZoom * 100) / 100;
      $('#preview-zoom-label').textContent = Math.round(postState.zoom * 100) + '%';
      postState.needsFit = false;
    }
    img.style.width = (rendered.w * postState.zoom) + 'px';
    img.style.height = (rendered.h * postState.zoom) + 'px';

    canvas.width = rendered.w * postState.zoom;
    canvas.height = rendered.h * postState.zoom;
    canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height);

    // Cache render metrics + scale factors for bbox drawing / hit-testing.
    // Source bbox pixels are at sidecar.dpi; rendered image is at render_page's
    // dpi (150 — see openPostOcr) which is independent of sidecar.dpi.
    // displayed_px = source_px * (rendered.w / page.width_px) * zoom
    postState.renderW = rendered.w;
    postState.renderH = rendered.h;
    postState.scaleX = (rendered.w / (page.width_px || rendered.w)) * postState.zoom;
    postState.scaleY = (rendered.h / (page.height_px || rendered.h)) * postState.zoom;
  } else {
    img.removeAttribute('src');
    img.hidden = true;
    img.style.width = '';
    img.style.height = '';
    canvas.width = 0;
    canvas.height = 0;
    canvas.hidden = true;
    postState.renderW = 0;
    postState.renderH = 0;
    postState.scaleX = 1;
    postState.scaleY = 1;
    postState.needsFit = false;
    setImagePaneMessage('Nu pot randa pagina PDF/imagine, dar textul OCR este disponibil în dreapta.');
  }
  postState.currentPage = page;

  // Clear active selection only when the PAGE actually changed, not on zoom.
  if (postState.currentPageIdx !== postState.pageIdx) {
    postState.activeWordId = null;
    postState.activeParaId = null;
  }
  postState.currentPageIdx = postState.pageIdx;

  // Render text: paragraphs with word spans where available
  const textRoot = $('#preview-text');
  textRoot.textContent = '';
  textRoot.classList.toggle('editing', _postEditMode);
  const paragraphs = page.paragraphs || [];
  const words = page.words || [];
  const confidenceThreshold = loadConfidenceThreshold();
  const pendingForPage = new Map(
    (postState.pendingEdits?.[page.page] || []).map((p) => [p.id, p])
  );

  // Index words by para_id for fast lookup
  const wordsByPara = new Map();
  for (const w of words) {
    if (!wordsByPara.has(w.para_id)) wordsByPara.set(w.para_id, []);
    wordsByPara.get(w.para_id).push(w);
  }

  for (const para of paragraphs) {
    const p = document.createElement('p');
    p.dataset.paraId = para.id;
    p.contentEditable = _postEditMode ? 'true' : 'false';
    const paraWords = wordsByPara.get(para.id) || [];
    const pending = pendingForPage.get(para.id);
    const paraText = pending ? pending.text : para.text;
    const paraHtml = pending?.html || para.html || '';
    const paraFormat = pending?.format || para.format || {};
    applyParagraphFormat(p, paraFormat);
    if (_postEditMode || paraWords.length === 0 || paraHtml) {
      if (paraHtml) p.innerHTML = sanitizeEditableHtml(paraHtml);
      else {
        const table = !_postEditMode ? markdownTableElement(paraText) : null;
        if (table) p.appendChild(table);
        else p.textContent = paraText;
      }
    } else {
      for (const w of paraWords) {
        const span = document.createElement('span');
        span.className = 'word';
        span.dataset.wordId = w.id;
        const confidence = wordConfidence(w);
        if (confidence >= 0) {
          span.dataset.confidence = String(confidence);
          span.title = `Confidence OCR: ${Math.round(confidence)}%`;
        }
        if (isSuspectWord(w, confidenceThreshold)) {
          span.classList.add('low-confidence');
        }
        span.textContent = w.text + ' ';
        p.appendChild(span);
      }
    }
    textRoot.appendChild(p);
  }
  if (paragraphs.length === 0) {
    const p = document.createElement('p');
    p.textContent = _postEditMode ? '' : '(pagină goală)';
    if (_postEditMode) {
      p.dataset.paraId = `edit_${crypto.randomUUID()}`;
      p.contentEditable = 'true';
    } else p.className = 'subtle';
    textRoot.appendChild(p);
  }

  const textWrap = $('#preview-text');
  const imgWrap = document.querySelector('.preview-image-wrap');
  const pendingEdge = postState.pendingScrollEdge || 'top';
  delete postState.pendingScrollEdge;
  setPaneScrollEdge(textWrap, pendingEdge);
  setPaneScrollEdge(imgWrap, pendingEdge);

  // Re-apply active highlight if any, using fresh scale (e.g. after zoom).
  if (postState.activeWordId) {
    const w = page.words.find(w => w.id === postState.activeWordId);
    if (w) drawBboxOnCanvas(w.bbox);
  } else if (postState.activeParaId) {
    const p = page.paragraphs.find(p => p.id === postState.activeParaId);
    if (p) drawBboxOnCanvas(p.bbox);
  }

  postState.suspects = collectSuspects();
  updateSuspectSummary();

  // Fire-and-forget prefetch of adjacent pages for instant navigation.
  prefetchAdjacent(idx);
  wirePostAutoScroll();
}

function wirePostAutoScroll() {
  if (!postState) return;
  const imgWrap = document.querySelector('.preview-image-wrap');
  const textWrap = $('#preview-text');
  const go = (idx, edge = 'top') => {
    if (!postState) return;
    captureCurrentPageEdits();
    const max = postState.sidecar.pages.length - 1;
    postState.pendingScrollEdge = edge;
    showPostPage(Math.max(0, Math.min(max, idx)));
  };
  const opts = {
    state: () => postState,
    current: () => postState?.pageIdx || 0,
    max: () => (postState?.sidecar?.pages?.length || 1) - 1,
    go,
  };
  attachAutoPageScroll(imgWrap, opts);
  attachAutoPageScroll(textWrap, opts);
}

function setDirty(value) {
  if (value) _postEditRevision++;
  _postDirty = !!value;
  const btn = $('#preview-save');
  if (btn) btn.disabled = !_postDirty;
}

function applyParagraphFormat(el, format = {}) {
  el.classList.remove('rich-heading1', 'rich-heading2', 'rich-quote');
  const style = format.style || 'body';
  el.dataset.blockStyle = style;
  if (style === 'heading1') el.classList.add('rich-heading1');
  if (style === 'heading2') el.classList.add('rich-heading2');
  if (style === 'quote') el.classList.add('rich-quote');
  el.style.textAlign = format.align || '';
  el.style.fontSize = format.fontSize || '';
}

function setRichControlsEnabled(enabled) {
  document.querySelectorAll('.rich-edit').forEach((el) => {
    el.disabled = !enabled;
  });
}

function setEditMode(value) {
  _postEditMode = !!value;
  const textRoot = $('#preview-text');
  if (textRoot) textRoot.classList.toggle('editing', _postEditMode);
  const editBtn = $('#preview-edit');
  if (editBtn) editBtn.textContent = _postEditMode ? 'Oprește editarea' : 'Editează';
  setRichControlsEnabled(_postEditMode);
  if (!postState) return;
  textRoot?.querySelectorAll('p[data-para-id]').forEach((p) => {
    p.contentEditable = _postEditMode ? 'true' : 'false';
  });
  updateSuspectSummary();
}

function activeEditableParagraph() {
  if (!_postEditMode) return null;
  const sel = window.getSelection();
  if (!sel || sel.rangeCount === 0) return null;
  let node = sel.anchorNode;
  if (node && node.nodeType === Node.TEXT_NODE) node = node.parentElement;
  const selected = node?.closest?.('#preview-text p[data-para-id]') || null;
  if (selected) _activeRichParagraph = selected;
  return selected || _activeRichParagraph;
}

function applyRichCommand(command) {
  if (!_postEditMode) return;
  document.execCommand('styleWithCSS', false, true);
  document.execCommand(command, false, null);
  captureCurrentPageEdits();
  setDirty(true);
}

function applyRichParagraphPatch(patch) {
  const p = activeEditableParagraph();
  if (!p) return;
  const format = {
    style: p.dataset.blockStyle || 'body',
    align: p.style.textAlign || '',
    fontSize: p.style.fontSize || '',
    ...patch,
  };
  applyParagraphFormat(p, format);
  captureCurrentPageEdits();
  setDirty(true);
}

function collectEditedPages() {
  if (!postState) return [];
  captureCurrentPageEdits();
  return Object.entries(postState.pendingEdits).map(([page, paragraphs]) => ({
    page: parseInt(page, 10),
    paragraphs, replace_paragraphs: true,
  }));
}

function captureCurrentPageEdits() {
  if (!postState || !_postEditMode) return;
  const page = postState.currentPage;
  if (!page || (!_postDirty && !(page.paragraphs || []).length)) return;
  const paragraphs = collectEditorParagraphs($('#preview-text'), page.paragraphs || []);
  postState.pendingEdits[page.page] = paragraphs;
}

async function saveCorrections() {
  if (!postState || !_postDirty) return;
  const btn = $('#preview-save');
  const oldText = btn.textContent;
  const state = postState;
  const revision = _postEditRevision;
  btn.disabled = true;
  btn.textContent = 'Salvez...';
  try {
    const payload = collectEditedPages();
    const res = await apiRef.save_ocr_corrections(
      state.sidecar.source_path,
      state.destDir || '',
      payload,
    );
    if (!res || !res.ok) {
      console.warn('save_ocr_corrections failed:', res);
      btn.textContent = 'Eroare';
      setTimeout(() => { btn.textContent = oldText; btn.disabled = !_postDirty; }, 1400);
      return;
    }

    if (postState !== state || revision !== _postEditRevision) {
      btn.textContent = oldText;
      btn.disabled = !_postDirty;
      return;
    }
    // Reload sidecar from disk so the in-memory preview matches saved state.
    const fresh = await apiRef.load_sidecar(postState.sidecar.source_path, postState.destDir || '');
    if (postState !== state || revision !== _postEditRevision) {
      btn.textContent = oldText;
      btn.disabled = !_postDirty;
      return;
    }
    if (fresh && Array.isArray(fresh.pages)) {
      postState.sidecar = fresh;
      postState.pendingEdits = {};
      const current = Math.min(postState.pageIdx, fresh.pages.length - 1);
      postState.currentPageIdx = -1;
      postState.currentPage = null;
      await showPostPage(current);
    }
    if (postState !== state || revision !== _postEditRevision) {
      btn.textContent = oldText;
      btn.disabled = !_postDirty;
      return;
    }
    setDirty(false);
    btn.textContent = 'Salvat';
    setTimeout(() => { btn.textContent = oldText; }, 1200);
  } catch (e) {
    console.warn('save corrections failed:', e);
    btn.textContent = 'Eroare';
    setTimeout(() => { btn.textContent = oldText; btn.disabled = !_postDirty; }, 1400);
  }
}

function prefetchAdjacent(centerIdx) {
  if (!postState) return;
  const pages = postState.sidecar.pages;
  const source = postState.sidecar.source_path;
  const deltas = [-2, -1, 1, 2];
  for (const d of deltas) {
    const j = centerIdx + d;
    if (j < 0 || j >= pages.length) continue;
    const page = pages[j];
    const rot = page.rotation_applied || 0;
    const key = cacheKey(source, page.original_page, rot, 150);
    if (pageCache.has(key)) continue;
    // Kick off — ignore result, trust cacheSet to populate.
    apiRef.render_page(source, page.original_page, rot, 150)
      .then(r => cacheSet(key, r))
      .catch(() => { /* silent — prefetch is best-effort */ });
  }
}

function normalizedWord(text) {
  return String(text || '').trim().toLowerCase();
}

function suspectKey(pageIdx, wordId) {
  return `${pageIdx}:${wordId}`;
}

function wordConfidence(word) {
  const raw = word?.confidence;
  const value = typeof raw === 'number' ? raw : parseFloat(raw);
  return Number.isFinite(value) ? value : -1;
}

function isSuspectWord(word, threshold = loadConfidenceThreshold()) {
  const text = normalizedWord(word?.text);
  if (!text || _acceptedWords.has(text)) return false;
  const conf = wordConfidence(word);
  return conf >= 0 && conf < threshold;
}

function collectSuspects() {
  if (!postState?.sidecar?.pages) return [];
  const out = [];
  const threshold = loadConfidenceThreshold();
  postState.sidecar.pages.forEach((page, pageIdx) => {
    (page.words || []).forEach((word) => {
      if (_ignoredSuspects.has(suspectKey(pageIdx, word.id))) return;
      if (isSuspectWord(word, threshold)) {
        out.push({
          pageIdx,
          wordId: word.id,
          text: word.text,
          confidence: wordConfidence(word),
        });
      }
    });
  });
  return out;
}

function updateSuspectSummary() {
  const countEl = $('#preview-suspect-count');
  const prevBtn = $('#preview-suspect-prev');
  const nextBtn = $('#preview-suspect-next');
  const addBtn = $('#preview-add-word');
  const acceptBtn = $('#preview-accept-suspect');
  const ignoreBtn = $('#preview-ignore-suspect');
  if (!postState) {
    if (countEl) countEl.textContent = '';
    return;
  }
  postState.suspects = collectSuspects();
  const count = postState.suspects.length;
  if (countEl) {
    const threshold = loadConfidenceThreshold();
    countEl.textContent = count ? `${count} suspecte < ${threshold}%` : '0 suspecte';
  }
  if (prevBtn) prevBtn.disabled = count === 0 || _postEditMode;
  if (nextBtn) nextBtn.disabled = count === 0 || _postEditMode;
  if (addBtn) addBtn.disabled = _postEditMode || !getActiveWord();
  if (acceptBtn) acceptBtn.disabled = _postEditMode || !getActiveWord();
  if (ignoreBtn) ignoreBtn.disabled = _postEditMode || !getActiveWord();
}

function getActiveWord() {
  if (!postState?.currentPage || !postState.activeWordId) return null;
  return (postState.currentPage.words || []).find(w => w.id === postState.activeWordId) || null;
}

function currentSuspectIndex() {
  if (!postState?.suspects?.length) return -1;
  return postState.suspects.findIndex((s) =>
    s.pageIdx === postState.pageIdx && s.wordId === postState.activeWordId
  );
}

async function goToSuspect(delta) {
  if (!postState) return;
  postState.suspects = collectSuspects();
  if (postState.suspects.length === 0) return;
  captureCurrentPageEdits();
  let idx = currentSuspectIndex();
  if (idx < 0 && delta > 0) {
    const firstAtOrAfter = postState.suspects.findIndex((s) => s.pageIdx >= postState.pageIdx);
    idx = firstAtOrAfter >= 0 ? firstAtOrAfter - 1 : -1;
  }
  if (idx < 0 && delta < 0) {
    idx = postState.suspects.findIndex((s) => s.pageIdx > postState.pageIdx);
    if (idx < 0) idx = postState.suspects.length;
  }
  const nextIdx = (idx + delta + postState.suspects.length) % postState.suspects.length;
  const target = postState.suspects[nextIdx];
  await showPostPage(target.pageIdx);
  const page = postState.currentPage;
  const word = (page.words || []).find(w => w.id === target.wordId);
  if (!word) return;
  highlightForWord(page, word.id);
  const span = $(`.preview-text-wrap .word[data-word-id="${word.id}"]`);
  setActiveSpan(span);
  updateSuspectSummary();
}

async function addActiveWordToDictionary() {
  if (!postState || !apiRef) return;
  let word = getActiveWord()?.text || '';
  const selected = window.getSelection()?.toString()?.trim();
  if (!word && selected) word = selected.split(/\s+/)[0] || '';
  word = word.replace(/^[^\p{L}]+|[^\p{L}]+$/gu, '');
  if (!word) return;
  const btn = $('#preview-add-word');
  const oldText = btn?.textContent || '+ Dicționar';
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Adaug...';
  }
  try {
    const res = await apiRef.add_user_dictionary_word(word);
    if (res?.ok) {
      _acceptedWords.add(normalizedWord(word));
      document.querySelectorAll('.preview-text-wrap .word.low-confidence').forEach((span) => {
        if (normalizedWord(span.textContent) === normalizedWord(word)) {
          span.classList.remove('low-confidence');
          span.classList.add('accepted-word');
        }
      });
      updateSuspectSummary();
      if (btn) {
        btn.textContent = 'Adăugat';
        setTimeout(() => { btn.textContent = oldText; updateSuspectSummary(); }, 1000);
      }
    } else if (btn) {
      btn.textContent = 'Eroare';
      setTimeout(() => { btn.textContent = oldText; updateSuspectSummary(); }, 1200);
    }
  } catch (e) {
    console.warn('add_user_dictionary_word failed:', e);
    if (btn) {
      btn.textContent = 'Eroare';
      setTimeout(() => { btn.textContent = oldText; updateSuspectSummary(); }, 1200);
    }
  }
}

async function acceptActiveSuspect() {
  if (!postState) return;
  const word = getActiveWord();
  if (!word) return;
  _acceptedWords.add(normalizedWord(word.text));
  document.querySelectorAll('.preview-text-wrap .word.low-confidence').forEach((span) => {
    if (normalizedWord(span.textContent) === normalizedWord(word.text)) {
      span.classList.remove('low-confidence');
      span.classList.add('accepted-word');
    }
  });
  updateSuspectSummary();
  await goToSuspect(1);
}

async function ignoreActiveSuspect() {
  if (!postState) return;
  const word = getActiveWord();
  if (!word) return;
  _ignoredSuspects.add(suspectKey(postState.pageIdx, word.id));
  const span = $(`.preview-text-wrap .word[data-word-id="${word.id}"]`);
  if (span) {
    span.classList.remove('low-confidence');
    span.classList.add('ignored-word');
  }
  updateSuspectSummary();
  await goToSuspect(1);
}

// ── Highlight helpers (Phase 5) ─────────────────────────────────────────
function drawBboxOnCanvas(bbox) {
  const canvas = $('#preview-overlay-canvas');
  const ctx = canvas.getContext('2d');
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const [x, y, w, h] = bbox;
  const X = x * postState.scaleX;
  const Y = y * postState.scaleY;
  const W = w * postState.scaleX;
  const H = h * postState.scaleY;
  ctx.fillStyle = 'rgba(250, 204, 21, 0.25)';
  ctx.strokeStyle = 'rgba(202, 138, 4, 0.95)';
  ctx.lineWidth = 2;
  ctx.fillRect(X, Y, W, H);
  ctx.strokeRect(X, Y, W, H);
}

function scrollImageToBbox(bbox) {
  const wrap = document.querySelector('.preview-image-wrap');
  if (!wrap) return;
  const [x, y, , h] = bbox;
  const centerY = (y + h / 2) * postState.scaleY;
  const targetTop = Math.max(0, centerY - wrap.clientHeight / 2);
  wrap.scrollTo({ top: targetTop, behavior: 'smooth' });
}

function setActiveSpan(span) {
  document.querySelectorAll('.preview-text-wrap .word.active').forEach(n => n.classList.remove('active'));
  document.querySelectorAll('.preview-text-wrap p.active-linked').forEach(n => n.classList.remove('active-linked'));
  if (!span) return;
  span.classList.add('active');
  // Only scroll into view when span is off-screen — otherwise a click on an
  // already-visible word would disrupt the user's position and any selection.
  const wrap = document.querySelector('.preview-text-wrap');
  if (!wrap) return;
  const wrapRect = wrap.getBoundingClientRect();
  const spanRect = span.getBoundingClientRect();
  const isVisible =
    spanRect.top >= wrapRect.top && spanRect.bottom <= wrapRect.bottom;
  if (!isVisible) {
    span.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
}

function setActiveParagraph(paraEl, shouldScroll = true) {
  document.querySelectorAll('.preview-text-wrap .word.active').forEach(n => n.classList.remove('active'));
  document.querySelectorAll('.preview-text-wrap p.active-linked').forEach(n => n.classList.remove('active-linked'));
  if (!paraEl) return;
  paraEl.classList.add('active-linked');
  if (shouldScroll) paraEl.scrollIntoView({ block: 'center', behavior: 'smooth' });
}

function highlightForWord(page, wordId) {
  const word = page.words.find(w => w.id === wordId);
  if (!word) return;
  drawBboxOnCanvas(word.bbox);
  scrollImageToBbox(word.bbox);
  postState.activeWordId = wordId;
  postState.activeParaId = null;
  updateSuspectSummary();
}

function highlightForParagraph(page, paraId) {
  const para = page.paragraphs.find(p => p.id === paraId);
  if (!para) return;
  drawBboxOnCanvas(para.bbox);
  scrollImageToBbox(para.bbox);
  postState.activeParaId = paraId;
  postState.activeWordId = null;
  setActiveParagraph($(`.preview-text-wrap p[data-para-id="${CSS.escape(String(paraId))}"]`), false);
  updateSuspectSummary();
}

function wirePostToolbar() {
  if (_postToolbarWired) return;
  _postToolbarWired = true;
  document.querySelectorAll('button.rich-edit').forEach(button => {
    button.addEventListener('mousedown', event => event.preventDefault());
  });

  const go = (idx) => {
    if (!postState) return;
    captureCurrentPageEdits();
    const max = postState.sidecar.pages.length - 1;
    const clamped = Math.max(0, Math.min(max, idx));
    showPostPage(clamped);
  };

  $('#preview-first').addEventListener('click', () => go(0));
  $('#preview-last').addEventListener('click', () => postState && go(postState.sidecar.pages.length - 1));
  $('#preview-prev').addEventListener('click', () => postState && go(postState.pageIdx - 1));
  $('#preview-next').addEventListener('click', () => postState && go(postState.pageIdx + 1));
  $('#preview-page-input').addEventListener('change', () => {
    const n = parseInt($('#preview-page-input').value, 10);
    if (Number.isInteger(n)) go(n - 1);
  });

  // Zoom — continuous, clamped. Buttons step by 0.25; wheel+Ctrl steps by 0.1.
  const ZOOM_MIN = 0.25;
  const ZOOM_MAX = 4.0;
  const setZoom = (newZoom) => {
    if (!postState) return;
    captureCurrentPageEdits();
    const clamped = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, newZoom));
    // Snap to nearest 0.01 to avoid float drift in the label
    postState.zoom = Math.round(clamped * 100) / 100;
    $('#preview-zoom-label').textContent = Math.round(postState.zoom * 100) + '%';
    showPostPage(postState.pageIdx);
  };
  $('#preview-zoom-out').addEventListener('click', () => setZoom(postState.zoom - 0.25));
  $('#preview-zoom-in').addEventListener('click', () => setZoom(postState.zoom + 0.25));
  $('#preview-zoom-fit').addEventListener('click', () => {
    if (!postState) return;
    captureCurrentPageEdits();
    postState.needsFit = true;
    showPostPage(postState.pageIdx);
  });

  $('#preview-open-txt').addEventListener('click', async () => {
    if (!postState) return;
    const state = postState;
    if (_postDirty) await saveCorrections();
    if (_postDirty || postState !== state) return;
    try {
      const ok = await apiRef.open_output_file(
        postState.sidecar.source_path, postState.destDir || '', 'txt');
      if (!ok) console.warn('open_output_file txt returned false');
    } catch (e) {
      console.warn('open_output_file failed:', e);
    }
  });

  $('#preview-edit').addEventListener('click', () => {
    if (!postState) return;
    if (_postEditMode) captureCurrentPageEdits();
    setEditMode(!_postEditMode);
    showPostPage(postState.pageIdx);
  });

  $('#preview-save').addEventListener('click', saveCorrections);
  $('#preview-bold').addEventListener('click', () => applyRichCommand('bold'));
  $('#preview-italic').addEventListener('click', () => applyRichCommand('italic'));
  $('#preview-underline').addEventListener('click', () => applyRichCommand('underline'));
  $('#preview-style-select').addEventListener('change', () => {
    applyRichParagraphPatch({ style: $('#preview-style-select').value || 'body' });
  });
  $('#preview-size-select').addEventListener('change', () => {
    applyRichParagraphPatch({ fontSize: $('#preview-size-select').value || '' });
  });
  $('#preview-align-left').addEventListener('click', () => applyRichParagraphPatch({ align: 'left' }));
  $('#preview-align-center').addEventListener('click', () => applyRichParagraphPatch({ align: 'center' }));
  $('#preview-align-right').addEventListener('click', () => applyRichParagraphPatch({ align: 'right' }));
  $('#preview-align-justify').addEventListener('click', () => applyRichParagraphPatch({ align: 'justify' }));
  $('#preview-suspect-prev').addEventListener('click', () => {
    goToSuspect(-1).catch(e => console.warn('goToSuspect prev failed:', e));
  });
  $('#preview-suspect-next').addEventListener('click', () => {
    goToSuspect(1).catch(e => console.warn('goToSuspect next failed:', e));
  });
  $('#preview-add-word').addEventListener('click', () => {
    addActiveWordToDictionary().catch(e => console.warn('add word failed:', e));
  });
  $('#preview-accept-suspect').addEventListener('click', () => {
    acceptActiveSuspect().catch(e => console.warn('accept suspect failed:', e));
  });
  $('#preview-ignore-suspect').addEventListener('click', () => {
    ignoreActiveSuspect().catch(e => console.warn('ignore suspect failed:', e));
  });
  $('#preview-confidence-threshold').addEventListener('change', () => {
    saveConfidenceThreshold($('#preview-confidence-threshold').value);
    if (postState) showPostPage(postState.pageIdx);
  });

  $('#preview-text').addEventListener('input', () => {
    if (_postEditMode) setDirty(true);
  });
  $('#preview-text').addEventListener('keyup', (e) => {
    const p = e.target?.closest?.('p[data-para-id]');
    if (p) _activeRichParagraph = p;
  });
  $('#preview-text').addEventListener('mouseup', (e) => {
    const p = e.target?.closest?.('p[data-para-id]');
    if (p) _activeRichParagraph = p;
  });

  $('#preview-open-docx').addEventListener('click', async () => {
    if (!postState) return;
    const state = postState;
    if (_postDirty) await saveCorrections();
    if (_postDirty || postState !== state) return;
    try {
      const ok = await apiRef.open_output_file(
        postState.sidecar.source_path, postState.destDir || '', 'docx');
      if (!ok) console.warn('open_output_file docx returned false');
    } catch (e) {
      console.warn('open_output_file failed:', e);
    }
  });

  $('#preview-open-pdf').addEventListener('click', async () => {
    if (!postState) return;
    const state = postState;
    if (_postDirty) await saveCorrections();
    if (_postDirty || postState !== state) return;
    try {
      const ok = await apiRef.open_output_file(
        postState.sidecar.source_path, postState.destDir || '', 'pdf');
      if (!ok) console.warn('open_output_file pdf returned false');
    } catch (e) {
      console.warn('open_output_file failed:', e);
    }
  });

  // Ctrl+wheel over image → fine-grained zoom. Also works on macOS with the
  // pinch gesture which browsers translate to Ctrl+wheel events.
  document.querySelector('.preview-image-wrap').addEventListener('wheel', (e) => {
    if (!postState) return;
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    const step = e.deltaY < 0 ? 0.1 : -0.1;
    setZoom(postState.zoom + step);
  }, { passive: false });

  // Copy button: copies user selection if present, else whole page text.
  $('#preview-copy').addEventListener('click', async () => {
    if (!postState) return;
    const sel = window.getSelection();
    let text = '';
    if (sel && sel.toString().trim().length > 0) {
      text = sel.toString();
    } else {
      const page = postState.currentPage;
      if (page && Array.isArray(page.paragraphs)) {
        captureCurrentPageEdits();
        const paragraphs = postState.pendingEdits[page.page] || page.paragraphs;
        text = paragraphs.map(p => p.text).join('\n\n');
      }
    }
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      // Brief visual feedback
      const btn = $('#preview-copy');
      const orig = btn.textContent;
      btn.textContent = '✓ Copiat';
      setTimeout(() => { btn.textContent = orig; }, 1200);
    } catch (e) {
      console.warn('copy failed:', e);
      // Fallback: legacy exec command
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); } catch {}
      document.body.removeChild(ta);
    }
  });

  // Cmd/Ctrl+C keyboard shortcut: let the browser handle native selection copy.
  // If there's no selection and user presses Cmd+A followed by Cmd+C, that's
  // their own business — we don't hook Cmd+C (would interfere with native copy).
  // Explicit shortcut Cmd+Shift+C → copy whole page (handy when no selection).
  document.addEventListener('keydown', (e) => {
    if (!postState) return;
    const isCmdOrCtrl = e.metaKey || e.ctrlKey;
    if (isCmdOrCtrl && e.shiftKey && (e.key === 'c' || e.key === 'C')) {
      e.preventDefault();
      $('#preview-copy').click();
    }
  });

  document.addEventListener('keydown', (e) => {
    if (!postState) return;   // Only handle post-OCR keys while in post-OCR mode
    if (e.target?.isContentEditable || e.target?.closest?.('input,textarea,select,[contenteditable=true]')) return;
    if (e.key === 'ArrowLeft') go(postState.pageIdx - 1);
    else if (e.key === 'ArrowRight') go(postState.pageIdx + 1);
    else if (e.key === 'Home') go(0);
    else if (e.key === 'End') go(postState.sidecar.pages.length - 1);
  });

  // Text pane click delegation: highlight corresponding bbox on image.
  $('#preview-text').addEventListener('click', (e) => {
    if (!postState) return;
    if (_postEditMode) return;
    // If the user just drag-selected text, preserve the selection — no highlight.
    const sel = window.getSelection();
    if (sel && sel.toString().trim().length > 0) return;
    const wordSpan = e.target.closest('.word');
    const paraEl = e.target.closest('p[data-para-id]');
    const page = postState.currentPage;
    if (!page) return;
    if (wordSpan && wordSpan.dataset.wordId) {
      highlightForWord(page, wordSpan.dataset.wordId);
      setActiveSpan(wordSpan);
    } else if (paraEl && paraEl.dataset.paraId) {
      highlightForParagraph(page, paraEl.dataset.paraId);
      setActiveSpan(null);
    }
  });

  // Image pane click → hit-test → highlight word span
  document.querySelector('.preview-image-wrap').addEventListener('click', (e) => {
    if (!postState) return;
    const img = $('#preview-image');
    if (!img.src) return;
    const rect = img.getBoundingClientRect();
    const clickX = e.clientX - rect.left;
    const clickY = e.clientY - rect.top;
    if (clickX < 0 || clickY < 0 || clickX > rect.width || clickY > rect.height) return;
    // Un-scale to source px
    const srcX = clickX / postState.scaleX;
    const srcY = clickY / postState.scaleY;
    const page = postState.currentPage;
    if (!page) return;

    const inside = (bbox) => {
      const [bx, by, bw, bh] = bbox;
      return srcX >= bx && srcX <= bx + bw && srcY >= by && srcY <= by + bh;
    };

    const hitWord = (page.words || []).find(w => inside(w.bbox));
    if (hitWord) {
      drawBboxOnCanvas(hitWord.bbox);
      postState.activeWordId = hitWord.id;
      postState.activeParaId = null;
      const span = $(`.preview-text-wrap .word[data-word-id="${hitWord.id}"]`);
      setActiveSpan(span);
      updateSuspectSummary();
      return;
    }
    const hitPara = (page.paragraphs || []).find(p => inside(p.bbox));
    if (hitPara) {
      drawBboxOnCanvas(hitPara.bbox);
      postState.activeParaId = hitPara.id;
      postState.activeWordId = null;
      // Scroll the paragraph into view in text pane
      const paraEl = $(`.preview-text-wrap p[data-para-id="${hitPara.id}"]`);
      setActiveParagraph(paraEl);
      updateSuspectSummary();
    }
  });
}
