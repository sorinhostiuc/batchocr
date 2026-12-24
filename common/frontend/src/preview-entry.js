// Entry point for the preview window. Bootstraps the preview controller
// using the payload that Python stashed before creating this window.

import { openPreOcr, openPostOcr, openPreprocessPreview } from './preview.js';

function waitForApi() {
  return new Promise((resolve) => {
    if (window.pywebview && window.pywebview.api) {
      resolve(window.pywebview.api);
      return;
    }
    window.addEventListener('pywebviewready', () => resolve(window.pywebview.api));
  });
}

async function openPayload(api, payload) {
  if (!payload || !payload.path) {
    document.body.textContent = 'Preview: niciun fișier de afișat.';
    return;
  }

  const file = { path: payload.path, name: payload.name, kind: payload.kind };
  if (payload.mode === 'post-ocr') {
    await openPostOcr(api, file, payload.destDir || '');
  } else if (payload.mode === 'preprocess') {
    await openPreprocessPreview(api, file, payload.preprocess || {});
  } else {
    await openPreOcr(api, file);
  }
}

(async function init() {
  const api = await waitForApi();
  window.__batchocrOpenPreviewPayload = (payload) => openPayload(api, payload);

  let payload;
  try {
    payload = await api.get_pending_preview_payload();
  } catch (e) {
    console.warn('get_pending_preview_payload failed:', e);
    return;
  }
  if (!payload || !payload.path) {
    document.body.textContent = 'Preview: niciun fișier de afișat.';
    return;
  }

  await openPayload(api, payload);
})();
