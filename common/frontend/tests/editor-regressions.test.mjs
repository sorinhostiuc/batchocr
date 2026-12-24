import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { webcrypto } from 'node:crypto';
import { parseHTML } from 'linkedom';

const source = name => readFileSync(new URL(`../src/${name}`, import.meta.url), 'utf8');
const stripModules = code => code.replace(/^import[\s\S]*?from ['"][^'"]+['"];\s*/gm, '').replace(/^export /gm, '');
function harness(file = 'main.js') {
  const { document, window } = parseHTML('<html><body><div id="main-preview-result-body"></div><button id="preview-save"></button><div id="warning"></div></body></html>');
  const context = vm.createContext({
    document, window, console, crypto: webcrypto, setTimeout: () => 1, clearTimeout: () => {},
    localStorage: { getItem: () => null, setItem: () => {} },
  });
  vm.runInContext(stripModules(source('editor-utils.mjs')), context);
  vm.runInContext(stripModules(source(file)).replace(/\ninit\(\);\s*$/, ''), context);
  return { context, document, run: code => vm.runInContext(code, context) };
}
function state(path = 'source.pdf') {
  return {
    path, destDir: '', pageIdx: 0, dirty: true, pendingEdits: {},
    sidecar: { pages: [
      { page: 1, paragraphs: [{ id: 'a', text: 'old one', bbox: [1, 2, 3, 4] }] },
      { page: 2, paragraphs: [{ id: 'b', text: 'old two' }] },
    ] },
  };
}
function installEditor(h, editorState, text = 'corrected one') {
  h.context.editorState = editorState;
  h.run('inlinePostState = editorState; workbenchMode = "post";');
  const root = h.document.createElement('div');
  root.className = 'inline-ocr-page';
  root.dataset.pageIndex = '0';
  root.__editorState = editorState;
  const p = h.document.createElement('p');
  p.dataset.paraId = 'a';
  p.textContent = text;
  root.appendChild(p);
  h.document.querySelector('#main-preview-result-body').replaceChildren(root);
  return p;
}
const deferred = () => {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return { promise, resolve };
};

test('navigation captures the displayed page before changing page index', async () => {
  const h = harness();
  const s = state();
  installEditor(h, s);
  const calls = [];
  h.context.bridge = { save_ocr_corrections: async (...args) => { calls.push(args); return { ok: true }; } };
  h.run('api = bridge; renderInlinePostPage = async () => {};');
  await h.run('navigateInlinePostPage(1)');
  await s.saveQueue;
  assert.equal(s.sidecar.pages[0].paragraphs[0].text, 'corrected one');
  assert.equal(s.sidecar.pages[1].paragraphs[0].text, 'old two');
  assert.equal(calls[0][2][0].page, 1);
  assert.equal(calls[0][2][0].replace_paragraphs, true);
});

test('save completion cannot clear newer edits or mutate another file state', async () => {
  const h = harness();
  const s = state();
  const paragraph = installEditor(h, s);
  const first = deferred();
  const calls = [];
  h.context.bridge = { save_ocr_corrections: async (...args) => { calls.push(args); return first.promise; } };
  h.run('api = bridge;');
  const saving = h.run('saveInlineOcrEdits({ silent: true })');
  await Promise.resolve();
  paragraph.textContent = 'newer edit';
  h.run('scheduleInlineOcrAutosave();');
  const other = state('other.pdf');
  h.context.other = other;
  h.run('inlinePostState = other;');
  first.resolve({ ok: true });
  await saving;
  assert.equal(s.dirty, true);
  assert.equal(s.pendingEdits[1][0].text, 'newer edit');
  assert.equal(other.dirty, true);
  assert.equal(calls[0][0], 'source.pdf');
});

test('overlapping saves reach backend in edit order', async () => {
  const h = harness();
  const s = state();
  const paragraph = installEditor(h, s);
  const first = deferred();
  const calls = [];
  h.context.bridge = { save_ocr_corrections: async (...args) => {
    calls.push(args);
    return calls.length === 1 ? first.promise : { ok: true };
  } };
  h.run('api = bridge;');
  const one = h.run('saveInlineOcrEdits({ silent: true })');
  await Promise.resolve();
  paragraph.textContent = 'second edit';
  const two = h.run('saveInlineOcrEdits({ silent: true })');
  await Promise.resolve();
  assert.equal(calls.length, 1);
  first.resolve({ ok: true });
  await Promise.all([one, two]);
  assert.equal(calls[1][2][0].paragraphs[0].text, 'second edit');
  assert.equal(s.dirty, false);
});

test('failed saves retain pending changes for retry', async () => {
  const h = harness();
  const s = state();
  installEditor(h, s);
  h.context.bridge = { save_ocr_corrections: async () => ({ ok: false, error: 'disk full' }) };
  h.run('api = bridge;');
  assert.equal(await h.run('saveInlineOcrEdits({ silent: true })'), false);
  assert.equal(s.pendingEdits[1][0].text, 'corrected one');
  assert.equal(s.dirty, true);
  assert.match(h.document.querySelector('#warning').textContent, /disk full/);
});

test('HTML sanitization covers descendants of rejected wrapper elements', () => {
  const h = harness();
  h.context.unsafe = '<div><span onclick="bad()" style="font-size:12pt;background:url(x)">safe</span><img src="x" onerror="bad()"><script>bad()</script></div>';
  const result = h.run('sanitizeEditableHtml(unsafe)');
  assert.match(result, /safe/);
  assert.match(result, /font-size: 12pt/);
  assert.doesNotMatch(result, /onclick|onerror|script|img|background|bad\(/);
});

test('new paragraphs, list items and duplicate split IDs retain all text and unique IDs', () => {
  const h = harness();
  const root = h.document.createElement('div');
  root.innerHTML = '<p data-para-id="a">first</p><p data-para-id="a">second</p><div>new block</div><ul><li>item one</li><li>item two</li></ul>';
  h.context.root = root;
  const result = h.run('collectEditorParagraphs(root, [])');
  assert.deepEqual(Array.from(result, p => p.text), ['first', 'second', 'new block', '• item one', '• item two']);
  assert.equal(new Set(result.map(p => p.id)).size, 5);
});

test('table text survives editing another paragraph on the same page', () => {
  const h = harness();
  const root = h.document.createElement('div');
  const paragraph = h.document.createElement('p');
  paragraph.dataset.paraId = 'a';
  paragraph.innerHTML = '<table><tr><th>Name</th><th>Value</th></tr><tr><td>A</td><td>12</td></tr></table>';
  root.appendChild(paragraph);
  h.context.root = root;
  const result = h.run('collectEditorParagraphs(root, [])');
  assert.equal(result[0].text, '| Name | Value |\n| --- | --- |\n| A | 12 |');
});

test('an obsolete source image request cannot overwrite the selected page', async () => {
  const h = harness();
  const pending = deferred();
  h.context.bridge = { render_page: async () => pending.promise };
  h.context.target = { innerHTML: 'new page' };
  h.run('api = bridge;');
  const result = h.run('renderSourcePageInline("old.pdf", target, 1, 0, 120, () => false)');
  pending.resolve({ data_uri: 'old image' });
  assert.equal(await result, null);
  assert.equal(h.context.target.innerHTML, 'new page');
});

test('zero is a valid confidence threshold', () => {
  const h = harness('preview.js');
  assert.equal(h.run('saveConfidenceThreshold(0)'), 0);
  assert.equal(h.run('saveConfidenceThreshold("bad")'), 70);
});

test('text editor arrow keys do not navigate the document', () => {
  const h = harness('preview.js');
  const handlers = [];
  const element = { addEventListener: () => {} };
  h.context.document = {
    querySelector: () => element,
    querySelectorAll: () => [],
    addEventListener: (name, handler) => { if (name === 'keydown') handlers.push(handler); },
  };
  h.run('postState = {pageIdx: 0, sidecar: {pages: [{}, {}]}}; wirePostToolbar();');
  for (const handler of handlers) handler({ key: 'ArrowRight', target: { isContentEditable: true } });
  assert.equal(h.run('postState.pageIdx'), 0);
});

test('standalone save cannot replace edits typed while the bridge request is pending', async () => {
  const h = harness('preview.js');
  const pending = deferred();
  let reloads = 0;
  h.context.bridge = {
    save_ocr_corrections: async () => pending.promise,
    load_sidecar: async () => { reloads++; return {}; },
  };
  h.run('apiRef = bridge; postState = { sidecar: {source_path: "x.pdf"}, pendingEdits: {} }; _postDirty = true; collectEditedPages = () => [];');
  const saving = h.run('saveCorrections()');
  h.run('setDirty(true);');
  pending.resolve({ ok: true });
  await saving;
  assert.equal(reloads, 0);
  assert.equal(h.run('_postDirty'), true);
});

test('standalone image response from a previous document cannot mutate the current document', async () => {
  const h = harness('preview.js');
  const pending = deferred();
  h.context.bridge = { render_page: async () => pending.promise };
  h.context.document.querySelector = () => ({ value: '', querySelector: () => null, appendChild: () => {} });
  h.run('apiRef = bridge; setImagePaneMessage = () => {}; postState = { sidecar: {source_path: "old.pdf", pages: [{page:1, original_page:1}]}, pendingEdits: {} };');
  const rendering = h.run('showPostPage(0)');
  const current = { sidecar: { source_path: 'new.pdf' } };
  h.context.current = current;
  h.run('postState = current;');
  pending.resolve({ data_uri: 'old image', w: 10, h: 10 });
  await rendering;
  assert.equal(current.currentPage, undefined);
});

test('slow status polls cannot overlap and consume updates out of order', async () => {
  const h = harness();
  const pending = deferred();
  let calls = 0;
  h.context.poll = async () => { calls++; return pending.promise; };
  h.run('pollStatusOnce = poll;');
  const first = h.run('pollStatus()');
  const second = h.run('pollStatus()');
  assert.equal(calls, 1);
  pending.resolve();
  await Promise.all([first, second]);
  assert.equal(h.run('pollInFlight'), false);
});

test('double Start click runs one preflight/start sequence', async () => {
  const h = harness();
  const pending = deferred();
  let calls = 0;
  h.context.start = async () => { calls++; return pending.promise; };
  h.run('startProcessing = start;');
  const first = h.run('toggleProcessing()');
  const second = h.run('toggleProcessing()');
  assert.equal(calls, 1);
  pending.resolve();
  await Promise.all([first, second]);
  assert.equal(h.run('isStarting'), false);
});
