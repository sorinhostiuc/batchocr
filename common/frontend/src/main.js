import { sanitizeEditableHtml, collectEditorParagraphs } from './editor-utils.mjs';
import { mapNormalizedRegion, updateRegionBounds, tableGridSegment, tableGridPercentAtPoint } from './geometry-utils.mjs';
import {
  buildNextPrefs,
  chooseStartupPrefs,
  clonePrefs,
  normalizePrefs,
  stripSensitiveSettings,
} from './prefs-store.mjs';

const V4_ENGINE_ORDER = ['os_native', 'tesseract', 'rapidocr', 'docling'];
const V4_DEFAULT_ENGINE_LABELS = {
  os_native: 'OS Native',
  tesseract: 'Tesseract',
  rapidocr: 'RapidOCR',
  docling: 'Docling',
};

function normalizeProductInfo(raw) {
  const src = raw && typeof raw === 'object' ? raw : {};
  const allowed = Array.isArray(src.allowedEngines) && src.allowedEngines.length
    ? src.allowedEngines.filter((id) => V4_ENGINE_ORDER.includes(id))
    : [...V4_ENGINE_ORDER];
  const labels = {
    ...V4_DEFAULT_ENGINE_LABELS,
    ...(src.engineLabels && typeof src.engineLabels === 'object' ? src.engineLabels : {}),
  };
  if (src.osNativeLabel) labels.os_native = String(src.osNativeLabel);
  return {
    id: src.id || 'v4',
    name: src.name || 'BatchOCR',
    version: src.version || '4.0.0',
    allowedEngines: allowed.length ? allowed : [...V4_ENGINE_ORDER],
    engineLabels: labels,
    osNativeLabel: labels.os_native,
    doclingBackend: src.doclingBackend || 'auto',
  };
}

function visibleEngineDefinitions(info) {
  const normalized = normalizeProductInfo(info);
  return normalized.allowedEngines.map((id) => ({
    id,
    label: normalized.engineLabels[id] || V4_DEFAULT_ENGINE_LABELS[id] || id,
  }));
}

// Preview is now a separate native window — opened via api.open_preview_window.

function openPreviewWindow(payload) {
  try {
    api.open_preview_window(payload);
  } catch (e) {
    console.warn('open_preview_window failed:', e);
  }
}

// Așteaptă pywebview API
function waitForApi() {
  return new Promise((resolve) => {
    if (window.pywebview && window.pywebview.api) {
      resolve(window.pywebview.api);
      return;
    }
    window.addEventListener('pywebviewready', () => {
      resolve(window.pywebview.api);
    });
  });
}

const $ = (sel) => document.querySelector(sel);
const STATUS_ICONS = {
  pending: '○', processing: '⟳', completed: '✓',
  skipped: '→', empty: '○', failed: '✗',
};
const STATUS_LABELS = {
  pending: 'așteptare', processing: 'procesare...',
  skipped: 'există deja', empty: 'gol',
};
const PROFILE_PLACEHOLDER = 'Profil nesalvat';
const PREPROCESS_CONTROL_SELECTORS = [
  '#prep-enabled', '#prep-autorotate', '#prep-autocrop', '#prep-punch-holes', '#prep-deskew', '#prep-denoise',
  '#prep-denoise-h', '#prep-denoise-h-num', '#prep-denoise-method',
  '#prep-binarize', '#prep-binarize-method',
  '#prep-adaptive-block', '#prep-adaptive-c', '#prep-skipblank',
  '#prep-duplex-rotate', '#prep-splitblank', '#prep-split-ranges', '#prep-dpi',
  '#prep-clahe', '#prep-clahe-clip', '#prep-clahe-clip-num',
  '#prep-sharpen', '#prep-sharpen-strength', '#prep-sharpen-strength-num',
  '#prep-illum-norm',
  '#prep-morph-open', '#prep-morph-open-kernel',
  '#prep-morph-repair', '#prep-morph-repair-kernel',
  '#prep-upscale', '#prep-table-detect', '#prep-figure-detect',
  '#prep-stamp-detect', '#prep-remove-stamps',
];
const SCANNER_CONTROL_SELECTORS = new Set([
  '#prep-dpi', '#prep-skipblank', '#prep-duplex-rotate', '#prep-splitblank', '#prep-split-ranges',
  '#prep-table-detect', '#prep-figure-detect', '#prep-stamp-detect', '#prep-remove-stamps',
]);
const ANONYMIZE_CONTROL_SELECTORS = [
  '#anon-enabled', '#anon-name', '#anon-cnp', '#anon-address',
  '#anon-phone', '#anon-email', '#anon-id-series', '#anon-name-mode',
];
const LANGUAGE_CODE_RE = /^[a-z0-9_]+$/i;
const INLINE_HELP = {
  'Motor OCR': 'Alege unul dintre cele 4 motoare din BatchOCR v4: OS Native (Apple Vision / Windows OCR), Tesseract (paralelizat pe CPU), RapidOCR (ONNX, model ales după alfabet) sau Docling (structură și tabele).',
  'Export': 'Alege formatele generate după OCR: TXT pentru text simplu, DOCX pentru Word cu formatare, PDF căutabil pentru păstrarea documentului original cu strat text invizibil.',
  'Profiluri': 'Încarcă, salvează sau șterge seturi complete de opțiuni: motor OCR, limbi, export, preprocesare, anonimizare și setările avansate.',
  'Alte setări': 'Setări generale care nu țin direct de imagine: tipuri de fișiere acceptate, hot folder automat, istoric joburi, reluare și retry pentru procesări eșuate.',
  'Pagini': 'Controlează pagina afișată, include/exclude pagini din procesare, rotește pagina curentă și verifică selecția înainte de OCR.',
  'Preprocesare': 'Curăță imaginea înainte de OCR: denoise, binarizare, contrast, sharpen, normalizare iluminare, operații morfologice, upscale și DPI de randare.',
  'Tabel': 'Controlează detectarea și editarea tabelelor. Poți adăuga manual un tabel, seta numărul de rânduri/coloane și apoi regla liniile direct pe document.',
  'Imagini': 'Controlează zonele care nu trebuie OCR-izate ca text: figuri, poze, ștampile sau scris de mână. Zonele confirmate pot fi excluse sau curățate înainte de OCR.',
  'Header/Footer': 'Exclude zonele de sus și de jos ale paginii din OCR, util pentru anteturi, subsoluri, numere de pagină sau texte repetitive.',
  'Avansat': 'Opțiuni pentru cazuri speciale: pagini goale, rotație duplex, împărțire PDF pe pagini goale sau intervale și DPI de randare.',
  'Anonimizare': 'Controlează redactarea datelor personale după OCR: nume, CNP, adresă, telefon, email și serii de acte. Verificarea manuală rămâne necesară.',
  'OS Native': 'Motorul OCR integrat al sistemului (Apple Vision pe macOS / Windows OCR pe Windows). Ultra-rapid și fără descărcare de modele.',
  'Apple Vision': 'Motorul nativ macOS pe Apple Neural Engine. Instant, 0 MB modele, recunoaștere excelentă pentru română.',
  'Windows OCR': 'Motorul nativ Windows (WinRT) folosește prima limbă cerută care are pachet OCR instalat. O singură limbă este activă pe pagină; pentru limbi simultane folosește Tesseract.',
  'Tesseract': 'Motor OCR clasic paralelizat pe nuclee. Excelent pentru cărți și scanuri curate cu dicționar dedicat pentru limba română (ron).',
  'RapidOCR': 'Folosește modelul ONNX pentru alfabetul limbilor selectate: latin, chirilic sau grec. Combinațiile de alfabete neacceptate sunt raportate; pentru acestea folosește Tesseract. Modelul latin poate omite ă/ș/ț.',
  'Docling': 'Motor orientat pe structură, tabele și liste complexe, accelerat în v4 cu backend OCR rapid (Apple Vision / RapidOCR / Tesseract).',
  'TXT': 'Generează fișier .txt cu text simplu, fără formatare. Este cel mai rapid și cel mai ușor de verificat.',
  'DOCX': 'Generează document Word. Nivelurile DOCX controlează câtă formatare se reconstruiește: paragrafe, liste, titluri, mărimi și layout.',
  'PDF căutabil': 'Generează PDF cu imaginea originală și un strat text OCR invizibil, ca documentul să poată fi căutat și copiat.',
  'Corecție text': 'Aplică corecție automată după OCR folosind dicționare locale. Ajută la greșeli uzuale, dar poate modifica termeni speciali.',
  'Suprascrie': 'Dacă output-ul există deja, îl înlocuiește. Debifează dacă vrei să eviți modificarea fișierelor generate anterior.',
  'DOCX sigur': 'DOCX cu text simplu din TXT. Cel mai stabil când OCR-ul sau layout-ul este nesigur.',
  'Liste/tabele': 'DOCX cu paragrafe, liste și tabele detectate din același text ca TXT-ul.',
  'Titluri prudente': 'DOCX cu titluri doar când structura OCR trece verificarea față de TXT.',
  'Layout experimental': 'Păstrează layout-ul unui PDF cu text nativ numai dacă textul rezultat corespunde textului corectat. Pentru scanuri, text modificat, anonimizare sau excludere header/footer, folosește DOCX sigur și raportează motivul.',
  'Profil:': 'Selectează profilul salvat. Profilul conține setările complete ale aplicației, nu doar motorul OCR.',
  'Încarcă': 'Aplică profilul selectat peste setările curente.',
  'Adaugă profil': 'Importă un profil BatchOCR din JSON. Sunt acceptate și profilurile layout JSON, care creează automat un profil nou.',
  'Exportă profil': 'Exportă setările curente într-un profil JSON portabil, care poate fi importat pe alt calculator.',
  'Salvează': 'Salvează setările curente într-un profil nou sau peste numele ales.',
  'Șterge': 'Șterge profilul selectat din lista de profiluri salvate.',
  'Tip fișiere:': 'Alege ce intrări acceptă lista: PDF-uri, imagini sau ambele. Schimbarea declanșează rescannarea surselor.',
  'La surse noi:': 'Alege dacă fișierele/folderele adăugate peste lista curentă înlocuiesc lista sau declanșează o rescannare cu sursele existente păstrate.',
  '+ Hot folder': 'Adaugă un folder monitorizat. Fișierele noi apărute acolo pot fi procesate automat după ce se stabilizează.',
  'Hot folder activ': 'Pornește sau oprește monitorizarea automată a folderelor configurate.',
  'Verifică la:': 'Intervalul, în secunde, la care aplicația verifică hot folderele pentru fișiere noi.',
  'Stabil:': 'Câte secunde trebuie să nu se mai modifice un fișier înainte să fie considerat gata de OCR.',
  'Salvează hot': 'Salvează configurația curentă pentru hot folder: foldere, interval, timp de stabilizare și setările OCR.',
  'Pornește hot acum': 'Activează imediat monitorizarea hot folder cu setările curente.',
  'Istoric refresh': 'Reîncarcă starea istoricului de joburi din fișierul local.',
  'Resume job': 'Reia jobul activ salvat, util după întrerupere sau închidere accidentală.',
  'Retry eșuate': 'Reprocesează fișierele care au eșuat în ultimul job salvat.',
  'Export istoric CSV': 'Exportă istoricul joburilor în CSV pentru Excel sau analiză tabelară.',
  'Pagina:': 'Scrie manual pagina de afișat în preview. Câmpul nu schimbă selecția de procesare, doar pagina curentă.',
  'Include pagina': 'Include sau exclude pagina curentă din procesarea finală.',
  'Rotește': 'Rotește pagina curentă cu 90 de grade în preview și salvează rotația pentru procesare.',
  'Setări optimizate': 'Aplică un profil conservator pentru scanuri administrative: fără auto-rotire, deskew fin, denoise ușor, binarizare adaptivă, CLAHE și sharpen moderat, fără upscale automat.',
  'Aplică': 'Activează filtrele imaginii: orientare, deskew, denoise, binarizare, contrast și scalare. Selecția paginilor, opțiunile Scanner și zonele Tabel/Imagini rămân active separat.',
  'Auto-rotire': 'Detectează orientarea paginii (0/90/180/270°) folosind ONNX PP-LCNet rapid sau Tesseract OSD.',
  'Auto-crop': 'Decupează automat benzile negre de la capacul scannerului de pe marginile paginii (conservator, max 12%/latură).',
  'Perforații': 'Elimină găurile negre circulare de biblioraft din marginile paginilor scanate.',
  'Deskew': 'Corectează înclinarea fină a scanului. Limitat la unghiuri mici ca să nu întoarcă pagina greșit.',
  'Denoise': 'Reduce zgomotul de fundal și petele mici înainte de OCR. Valori prea mari pot șterge puncte sau diacritice.',
  'Intensitate denoise:': 'Cât de agresiv este filtrul de denoise. Valori mici păstrează literele fine; valori mari curăță mai mult dar pot strica textul.',
  'Metodă denoise:': 'Alege algoritmul de reducere a zgomotului: bilateral păstrează muchiile, median e rapid, NLM e puternic dar lent.',
  'Binarizare': 'Transformă imaginea în alb-negru. Ajută mult la scanuri gri/umbrite, dar poate strica fotografii sau ștampile color.',
  'Metodă binarizare:': 'Adaptive calculează prag local și e bună la iluminare neuniformă; Otsu alege un prag global; global folosește prag fix.',
  'Bloc binarizare:': 'Dimensiunea ferestrei locale pentru binarizare adaptivă. Mai mare înseamnă mai stabil, mai mic înseamnă mai sensibil la detalii.',
  'Prag C:': 'Offset pentru binarizarea adaptivă. Valori mai mari fac fundalul mai alb; valori prea mari pot subția literele.',
  'CLAHE': 'Îmbunătățește contrastul local fără să ardă complet imaginea. Util pentru scanuri palide sau cu iluminare neuniformă.',
  'Contrast CLAHE:': 'Limitează cât de puternic crește contrastul local. Prea mult poate accentua zgomotul.',
  'Sharpen': 'Accentuează muchiile literelor. Ajută la text neclar, dar valori mari pot crea halouri.',
  'Intensitate sharpen:': 'Forța filtrului sharpen. 1 este moderat; peste 2 poate introduce artefacte.',
  'Normalizare iluminare': 'Compensează umbrele și fundalul neuniform. Bun pentru poze de documente, dar poate schimba tonurile în scanuri deja curate.',
  'Morph open': 'Curăță pete mici după binarizare. Kernel prea mare poate șterge diacritice sau puncte.',
  'Kernel morph open:': 'Dimensiunea operației de curățare morfologică. 2 este prudent; valori mai mari sunt agresive.',
  'Morph repair': 'Repară litere subțiate sau întrerupte după binarizare printr-o dilatare foarte ușoară. Este bună când textul apare fragmentat, punctele de pe i/diacriticele sunt rupte sau literele au găuri. Nu e bună pentru scanuri deja groase: poate lipi literele, poate uni diacriticele de corpul literei și poate strica tabelele fine.',
  'Kernel morph repair:': 'Dimensiunea operației de reparare. Interval permis: 2-3. Valoarea 2 este recomandată fiindcă repară întreruperi mici fără să îngroașe agresiv textul. Valoarea 3 se folosește doar pe scanuri foarte subțiri sau rupte; poate lipi caracterele și diacriticele.',
  'Upscale 2x': 'Mărește imaginea de două ori înainte de OCR. Poate ajuta textul mic, dar încetinește mult și consumă mai multă memorie.',
  'DPI:': 'Rezoluția la care se randează PDF-ul înainte de preprocesare/OCR. 300 este echilibrat; 600 e lent; 120-150 e rapid dar poate pierde text mic.',
  'Detectare automată tabele': 'Caută automat tabele în pagină. După detectare poți confirma, schimba tipul zonei și ajusta manual grila.',
  'Număr rânduri:': 'Numărul inițial de rânduri pentru tabelul desenat manual. Liniile pot fi ajustate apoi pe document.',
  'Număr coloane:': 'Numărul inițial de coloane pentru tabelul desenat manual. Conținutul va fi OCR-izat pe celule.',
  'Adaugă tabel': 'Desenează manual o zonă de tabel pe document, cu grila inițială setată prin rânduri și coloane.',
  'Șterge zone': 'Șterge zonele confirmate de pe pagina curentă: tabele, figuri, ștampile sau alte regiuni manuale.',
  'Detectare figuri': 'Caută automat zone care par imagini/figuri și nu text. Zonele pot fi confirmate sau schimbate manual.',
  'Adaugă figură': 'Desenează manual o zonă de figură care nu va fi OCR-izată ca text.',
  'Detectare ștampile/scris': 'Caută zone colorate sau neregulate care pot fi ștampile ori scris de mână.',
  'Elimină ștampile/scris': 'Curăță zonele confirmate ca ștampilă/scris înainte de OCR, încercând să lase vizibil textul de dedesubt.',
  'Adaugă zonă': 'Desenează manual o zonă de ștampilă/scris de mână sau alt conținut care trebuie tratat separat.',
  'Zone detectate': 'Arată sau ascunde overlay-ul cu zonele detectate/manuale ca să le poți verifica.',
  'Ignoră Header/Footer': 'Exclude antetul și subsolul din OCR, util pentru texte repetitive care poluează rezultatul.',
  'Elimină header/footer repetitiv': 'Detectează antete/subsoluri care se repetă între pagini și le scoate automat din TXT/DOCX.',
  'Header top %:': 'Procentul din partea de sus a paginii ignorat ca header.',
  'Footer bottom %:': 'Procentul din partea de jos a paginii ignorat ca footer.',
  'Header doar prima pagină': 'Aplică excluderea de header doar pe prima pagină, util la documente cu antet doar pe copertă.',
  'Footer doar prima pagină': 'Aplică excluderea de footer doar pe prima pagină.',
  'Sari pagini goale': 'Nu procesează paginile detectate ca goale, util la scanări duplex.',
  'Rotație duplex:': 'Corectează scanerele duplex care întorc verso-ul invers. Poți roti paginile pare sau impare cu 180 grade.',
  'Split la pagini goale': 'Împarte automat un PDF mare în mai multe documente folosind paginile goale ca delimitatori.',
  'Intervale split:': 'Împarte manual PDF-ul în intervale. Exemplu: 1-3;4-8 produce două output-uri separate.',
  'DPI randare:': 'DPI-ul folosit la randarea PDF-ului. Crește calitatea pentru text mic, dar încetinește OCR-ul și consumă RAM.',
  'Nume': 'Anonimizează nume de persoane detectate în text.',
  'CNP': 'Anonimizează coduri numerice personale detectate prin model regex.',
  'Adresă': 'Anonimizează adrese poștale detectate în text.',
  'Telefon': 'Anonimizează numere de telefon.',
  'Email': 'Anonimizează adrese de email.',
  'Serie act': 'Anonimizează serii și numere de acte de identitate.',
  'Adaugă box pe document': 'Adaugă manual o zonă de anonimizare pe documentul original, vizibilă ca overlay.',
};

// ── Persistență setări în localStorage + Python prefs.json ──────────
// localStorage = copia de lucru (rapidă, sincronă)
// prefs.json   = copia durabilă (supraviețuiește WebView data wipe)
const PREFS_KEY = 'batchocr.prefs.v1';
let activePrefs = null;

function readLocalPrefs() {
  try {
    return normalizePrefs(JSON.parse(localStorage.getItem(PREFS_KEY) || '{}'));
  } catch {
    return normalizePrefs({});
  }
}


function cachePrefs(prefs) {
  activePrefs = normalizePrefs(stripSensitiveSettings(prefs));
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(activePrefs));
  } catch (e) {
    console.warn('prefs cache localStorage failed:', e);
  }
}

function loadPrefs() {
  if (!activePrefs) cachePrefs(readLocalPrefs());
  return clonePrefs(activePrefs);
}

// Mirror-ul către prefs.json e permis doar după ce restaurarea a reușit.
// Altfel, dacă get_prefs eșuează la pornire, prima modificare din sesiune ar
// suprascrie prefs.json cu starea aproape goală din localStorage și ar pierde
// toate setările salvate (exact bug-ul "opțiunile revin la default").
let prefsMirrorReady = false;
let prefsSaveQueue = Promise.resolve();
let lastPrefsSaveError = '';

function reportPrefsSaveError(error) {
  const detail = error?.message || String(error || 'eroare necunoscută');
  console.warn('savePrefs durable mirror failed:', error);
  if (detail === lastPrefsSaveError) return;
  lastPrefsSaveError = detail;
  setStatus(`Setările nu au putut fi salvate: ${detail}`);
  showWarning(`⚠ Setările nu au putut fi salvate pe disc. ${detail}`);
}

function queueDurablePrefsSave(snapshot) {
  const payload = clonePrefs(snapshot);
  prefsSaveQueue = prefsSaveQueue.then(async () => {
    const res = await api.save_prefs(payload);
    if (!res?.ok) throw new Error(res?.error || 'salvare respinsă de backend');
    lastPrefsSaveError = '';
    return res;
  }).catch((error) => {
    reportPrefsSaveError(error);
    return null;
  });
  return prefsSaveQueue;
}

async function initPrefs() {
  // Restore from durable Python-side prefs.json if available
  try {
    if (api && typeof api.get_prefs === 'function') {
      const res = await api.get_prefs();
      if (res?.ok) {
        const durable = res.prefs && typeof res.prefs === 'object' ? res.prefs : {};
        const local = readLocalPrefs();
        const selected = chooseStartupPrefs(durable, local);
        cachePrefs(selected);
        prefsMirrorReady = true;
        if (JSON.stringify(selected) !== JSON.stringify(durable)) {
          await queueDurablePrefsSave(selected);
        }
      } else {
        throw new Error(res?.error || 'prefs.json nu a putut fi citit');
      }
    }
  } catch (e) {
    console.warn('initPrefs failed — prefs.json rămâne neatins în această sesiune:', e);
    const detail = e?.message || String(e || 'eroare necunoscută');
    setStatus(`Preferințele salvate nu au putut fi citite: ${detail}`);
    showWarning(`⚠ Preferințele de pe disc nu au putut fi citite; nu vor fi suprascrise în această sesiune. ${detail}`);
  }
}

function savePrefs(patch) {
  if (suppressPreferencePersistence) return;
  // Controalele din drawer reprezintă atât valorile implicite, cât și alegerea
  // curentă. Dacă draftul jobului există deja, ține-l sincron cu modificarea
  // vizibilă; controalele job-only folosesc suppressPreferencePersistence.
  if (jobSettingsDraft && patch && typeof patch === 'object') {
    Object.assign(jobSettingsDraft, cloneSettingsObject(patch));
  }
  const cur = loadPrefs();
  const safePatch = stripSensitiveSettings(patch || {});
  const next = buildNextPrefs(cur, safePatch);
  cachePrefs(next);
  // Salvările sunt serializate; o cerere veche nu poate termina după una nouă
  // și readuce pe disc o stare anterioară.
  if (prefsMirrorReady && api && typeof api.save_prefs === 'function') {
    void queueDurablePrefsSave(next);
  }
}

function applyPrefsToUI() {
  const p = loadPrefs();
  if (typeof p.headerPct === 'number') $('#header-pct').value = p.headerPct;
  if (typeof p.footerPct === 'number') $('#footer-pct').value = p.footerPct;
  if (typeof p.excludeHF === 'boolean') $('#exclude-hf').checked = p.excludeHF;
  if (typeof p.removeDetectedHF === 'boolean' && $('#remove-detected-hf')) $('#remove-detected-hf').checked = p.removeDetectedHF;
  if (typeof p.hfHeaderFirstOnly === 'boolean' && $('#hf-header-first-only')) $('#hf-header-first-only').checked = p.hfHeaderFirstOnly;
  if (typeof p.hfFooterFirstOnly === 'boolean' && $('#hf-footer-first-only')) $('#hf-footer-first-only').checked = p.hfFooterFirstOnly;
  if (typeof p.overwrite === 'boolean') $('#overwrite').checked = p.overwrite;
  if (typeof p.docxLevel === 'number') {
    const radio = document.querySelector(`input[name="docx-level"][value="${p.docxLevel}"]`);
    if (radio) radio.checked = true;
  }
  if (Array.isArray(p.formats)) {
    applyFormatsToUI(p.formats);
  } else {
    if (typeof p.fmtTxt === 'boolean') $('#fmt-txt').checked = p.fmtTxt;
    if (typeof p.fmtDocx === 'boolean') $('#fmt-docx').checked = p.fmtDocx;
    if (typeof p.fmtHtml === 'boolean' && $('#fmt-html')) $('#fmt-html').checked = p.fmtHtml;
    if (typeof p.fmtMd === 'boolean' && $('#fmt-md')) $('#fmt-md').checked = p.fmtMd;
    if (typeof p.fmtJson === 'boolean' && $('#fmt-json')) $('#fmt-json').checked = p.fmtJson;
    if (typeof p.fmtPdf === 'boolean') $('#fmt-pdf').checked = p.fmtPdf;
    selectedOutputFormats = getSelectedFormatsFromUI();
  }
  if (typeof p.inputKind === 'string') {
    const sel = $('#input-kind-select');
    if (sel && ['both', 'pdf', 'image'].includes(p.inputKind)) {
      sel.value = p.inputKind;
    }
  }
  if (typeof p.scanAddPolicy === 'string') {
    const sel = $('#scan-add-policy');
    if (sel && ['rescan', 'replace'].includes(p.scanAddPolicy)) {
      sel.value = p.scanAddPolicy;
    }
  }
  if (typeof p.engine === 'string') {
    const opt = document.querySelector(`#engine-select option[value="${p.engine}"]`);
    if (opt && !opt.disabled) $('#engine-select').value = p.engine;
  }
  if (typeof p.ocrLanguages === 'string') {
    const opt = document.querySelector(`#language-select option[value="${p.ocrLanguages}"]`);
    if (opt) {
      $('#language-select').value = p.ocrLanguages;
      if ($('#language-custom-input')) $('#language-custom-input').value = '';
    } else if ($('#language-custom-input')) {
      $('#language-custom-input').value = p.ocrLanguages;
    }
  }
  if (typeof p.ocrLanguagesCustom === 'string' && $('#language-custom-input')) {
    $('#language-custom-input').value = p.ocrLanguagesCustom;
  }
  if (typeof p.doclingOcrBackend === 'string' && $('#docling-ocr-backend')) {
    $('#docling-ocr-backend').value = p.doclingOcrBackend;
  }
  updateEngineHint();
  if (typeof p.spell === 'boolean') $('#spell-check').checked = p.spell;
  if (typeof p.restoreDiacritics === 'boolean' && $('#restore-diacritics')) {
    $('#restore-diacritics').checked = p.restoreDiacritics;
  }
  if (typeof p.joinHyphenatedLineBreaks === 'boolean' && $('#join-hyphenated-lines')) {
    $('#join-hyphenated-lines').checked = p.joinHyphenatedLineBreaks;
  }
  if (typeof p.pdfMode === 'string') $('#pdf-mode-select').value = p.pdfMode;
  if (typeof p.pdfTextPolicy === 'string') $('#pdf-text-policy-select').value = p.pdfTextPolicy;
  if (typeof p.pdfOptimize === 'string') $('#pdf-optimize-select').value = p.pdfOptimize;
  if (typeof p.layoutTemplateId === 'string') {
    selectedLayoutTemplateId = p.layoutTemplateId;
    updateLayoutTemplateStatus();
  }
  if (p.preprocess && typeof p.preprocess === 'object') {
    applyPreprocessToUI(p.preprocess);
  }
  if (p.anonymize && typeof p.anonymize === 'object') {
    applyAnonymizeToUI(p.anonymize);
  }
  if (typeof p.hotInterval === 'number') $('#hot-interval').value = p.hotInterval;
  if (typeof p.hotSettle === 'number') $('#hot-settle').value = p.hotSettle;
}

function wirePersistence() {
  // Fiecare input/checkbox relevant își salvează valoarea la change.
  $('#header-pct').addEventListener('change', () => {
    saveHeaderFooterSettings();
  });
  $('#footer-pct').addEventListener('change', () => {
    saveHeaderFooterSettings();
  });
  $('#exclude-hf').addEventListener('change', () => {
    saveHeaderFooterSettings();
  });
  var removeDetectedHF = $('#remove-detected-hf');
  if (removeDetectedHF) removeDetectedHF.addEventListener('change', saveHeaderFooterSettings);
  var hfHdrFirst = $('#hf-header-first-only');
  if (hfHdrFirst) hfHdrFirst.addEventListener('change', saveHeaderFooterSettings);
  var hfFtrFirst = $('#hf-footer-first-only');
  if (hfFtrFirst) hfFtrFirst.addEventListener('change', saveHeaderFooterSettings);
  $('#overwrite').addEventListener('change', () => {
    savePrefs({ overwrite: $('#overwrite').checked });
  });
  $('#fmt-txt').addEventListener('change', () => {
    savePrefs({ fmtTxt: $('#fmt-txt').checked, formats: getSelectedFormatsFromUI() });
  });
  $('#fmt-docx').addEventListener('change', () => {
    savePrefs({ fmtDocx: $('#fmt-docx').checked, formats: getSelectedFormatsFromUI() });
  });
  $('#fmt-html')?.addEventListener('change', () => {
    savePrefs({ fmtHtml: $('#fmt-html').checked, formats: getSelectedFormatsFromUI() });
  });
  $('#fmt-md')?.addEventListener('change', () => {
    savePrefs({ fmtMd: $('#fmt-md').checked, formats: getSelectedFormatsFromUI() });
  });
  $('#fmt-json')?.addEventListener('change', () => {
    savePrefs({ fmtJson: $('#fmt-json').checked, formats: getSelectedFormatsFromUI() });
  });
  $('#fmt-pdf').addEventListener('change', () => {
    savePrefs({ fmtPdf: $('#fmt-pdf').checked, formats: getSelectedFormatsFromUI() });
    togglePdfOptionsRow();
  });
  $('#input-kind-select').addEventListener('change', () => {
    savePrefs({ inputKind: $('#input-kind-select').value });
    rescan();
  });
  $('#scan-add-policy')?.addEventListener('change', () => {
    savePrefs({ scanAddPolicy: getScanAddPolicy() });
  });
  $('#engine-select').addEventListener('change', () => {
    savePrefs({ engine: $('#engine-select').value });
  });
  $('#docling-ocr-backend')?.addEventListener('change', () => {
    savePrefs({ doclingOcrBackend: $('#docling-ocr-backend').value });
  });
  $('#language-select').addEventListener('change', () => {
    if ($('#language-custom-input')) $('#language-custom-input').value = '';
    savePrefs({ ocrLanguages: getOcrLanguagesFromUI(), ocrLanguagesCustom: '' });
    ensureSelectedLanguageData();
  });
  $('#language-custom-input')?.addEventListener('change', () => {
    const value = getOcrLanguagesFromUI();
    savePrefs({ ocrLanguages: value, ocrLanguagesCustom: $('#language-custom-input').value.trim() });
    ensureSelectedLanguageData();
  });
  $('#spell-check').addEventListener('change', () => {
    savePrefs({ spell: $('#spell-check').checked });
  });
  $('#restore-diacritics')?.addEventListener('change', () => {
    savePrefs({ restoreDiacritics: $('#restore-diacritics').checked });
  });
  $('#join-hyphenated-lines').addEventListener('change', () => {
    savePrefs({ joinHyphenatedLineBreaks: $('#join-hyphenated-lines').checked });
  });
  ANONYMIZE_CONTROL_SELECTORS.forEach((sel) => {
    $(sel).addEventListener('change', () => {
      savePrefs({ anonymize: getAnonymizeOptionsFromUI() });
      toggleAnonymizeControls();
    });
  });
  $('#btn-preproc-preview').addEventListener('click', openPreprocessPreview);
  $('#btn-page-selection').addEventListener('click', openPageSelectionPreview);
  $('#pdf-mode-select').addEventListener('change', () => {
    savePrefs({ pdfMode: $('#pdf-mode-select').value });
  });
  $('#pdf-text-policy-select').addEventListener('change', () => {
    savePrefs({ pdfTextPolicy: $('#pdf-text-policy-select').value });
  });
  $('#pdf-optimize-select').addEventListener('change', () => {
    savePrefs({ pdfOptimize: $('#pdf-optimize-select').value });
  });
  PREPROCESS_CONTROL_SELECTORS.forEach((sel) => {
    const el = $(sel);
    const onPreprocessChange = () => {
      if (['#prep-table-detect','#prep-figure-detect','#prep-stamp-detect'].includes(sel) && inlinePreprocState) {
        inlinePreprocState.refreshDetectedRegions = true;
      }
      const pairs = ['#prep-denoise-h', '#prep-clahe-clip', '#prep-sharpen-strength'];
      const base = pairs.find(id => sel === id || sel === id+'-num');
      if (base) {
        const value = Number(el.value);
        if (!Number.isFinite(value) || el.value.trim() === '') return;
        const normalized = clamp(value, Number(el.getAttribute('min')), Number(el.getAttribute('max')));
        $(base).value = String(normalized);
        $(base+'-num').value = String(normalized);
      }
      savePrefs({ preprocess: getPreprocessOptionsFromUI() });
      togglePreprocessControls();
      scheduleLivePreprocessPreview();
    };
    el.addEventListener('input', onPreprocessChange);
    el.addEventListener('change', onPreprocessChange);
  });
  $('#prep-enabled').addEventListener('change', togglePreprocessControls);
  $('#hot-interval').addEventListener('change', () => {
    savePrefs({ hotInterval: parseInt($('#hot-interval').value, 10) || 10 });
  });
  $('#hot-settle').addEventListener('change', () => {
    savePrefs({ hotSettle: parseInt($('#hot-settle').value, 10) || 8 });
  });
  document.querySelectorAll('input[name="docx-level"]').forEach((r) => {
    r.addEventListener('change', () => {
      savePrefs({ docxLevel: parseInt(r.value, 10) });
    });
  });
  document.querySelectorAll('.help-dot').forEach((btn) => {
    btn.title = btn.dataset.help || '';
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      const text = btn.dataset.help || '';
      if (text) setStatus(text);
    });
  });
}

let api;
let productInfo;
let coreActionsWired = false;
let sourceDirs = [];
let isProcessing = false;
let isStarting = false;
let pollInFlight = false;
let statusRunRevision = 0;
let cancelRequested = false;
let pollTimer = null;
let pollFailureCount = 0;
let fileNames = [];
let filePaths = [];        // absolute paths, indexed same as fileNames
let fileStatuses = [];     // latest status string per index, for row-click routing
let fileStatusLogKeys = [];
let statusLogEntries = [];
let latestBackendLog = '';
const lastStatusLogBySource = new Map();
let selectedOutputFormats = ['txt'];
let scannedFiles = [];   // [{path, name, rel, kind, selected}]
let manuallyExcludedScanPaths = new Set();
let livePreprocessTimer = null;
let tesseractAvailable = true;  // set at init from check_tesseract
let profiles = {};
let selectedLayoutTemplateId = '';
let layoutTemplates = {};
let hotPollTimer = null;
let lastHistoryJobId = '';

function applyProductToUI(product) {
  productInfo = normalizeProductInfo(product);
  document.title = `${productInfo.name} v4`;
  const titleEl = $('.app-title');
  if (titleEl) titleEl.textContent = `${productInfo.name} v4`;
  const select = $('#engine-select');
  if (!select) return;

  const previous = select.value;
  select.replaceChildren(
    ...visibleEngineDefinitions(productInfo).map(({ id, label }) => {
      const option = document.createElement('option');
      option.value = id;
      option.textContent = label;
      return option;
    }),
  );
  const fallback = productInfo.allowedEngines.includes('tesseract')
    ? 'tesseract'
    : (productInfo.allowedEngines[0] || '');
  select.value = productInfo.allowedEngines.includes(previous)
    ? previous
    : fallback;
}
let lastDiagnosticsReport = null;
let scanSeq = 0;
let activeWorkbenchFile = null;
let workbenchMode = 'preview';
let inlinePreprocState = null;
let preprocessProgressByPath = new Map();
let inlinePostState = null;
const inlinePostStates = new Map();
let workbenchRenderSeq = 0;
let inlineOcrAutoSaveTimer = null;
let inlineOcrAutoSaveErrorShown = false;
let paragraphSensitivity = 50; // 0-100: 0=agresiv, 100=conservator
let inlinePreprocessActiveCategory = null;
let inlineTableDefaults = { rows: 3, cols: 3 };
let jobSettingsDraft = null;
let suppressPreferencePersistence = false;
const JOB_DRAFT_ONLY_SETTING_KEYS = [
  'excludeHF',
  'removeDetectedHF',
  'headerPct',
  'footerPct',
  'hfHeaderFirstOnly',
  'hfFooterFirstOnly',
  'joinHyphenatedLineBreaks',
];

function scanPathKey(path) {
  return String(path || '').replace(/\//g, '\\').toLowerCase();
}

function pctInputValue(selector, fallback = 4) {
  const raw = parseFloat($(selector)?.value);
  const value = Number.isFinite(raw) ? raw : fallback;
  return clamp(value, 0, 30);
}

function pctSettingValue(value, fallback = 4) {
  const n = Number(value);
  return clamp(Number.isFinite(n) ? n : fallback, 0, 30);
}

function getHeaderFooterSettingsFromUI() {
  return {
    excludeHF: !!$('#exclude-hf')?.checked,
    removeDetectedHF: !!$('#remove-detected-hf')?.checked,
    headerPct: pctInputValue('#header-pct', 4),
    footerPct: pctInputValue('#footer-pct', 4),
    hfHeaderFirstOnly: !!$('#hf-header-first-only')?.checked,
    hfFooterFirstOnly: !!$('#hf-footer-first-only')?.checked,
  };
}

function headerFooterSettingsFromObject(settings = {}) {
  return {
    excludeHF: !!settings.excludeHF,
    removeDetectedHF: !!settings.removeDetectedHF,
    headerPct: pctSettingValue(settings.headerPct, 4),
    footerPct: pctSettingValue(settings.footerPct, 4),
    hfHeaderFirstOnly: !!settings.hfHeaderFirstOnly,
    hfFooterFirstOnly: !!settings.hfFooterFirstOnly,
  };
}

function getActiveHeaderFooterSettings() {
  if (workbenchMode === 'preprocess' && jobSettingsDraft) {
    return headerFooterSettingsFromObject(jobSettingsDraft);
  }
  return getHeaderFooterSettingsFromUI();
}

function getActiveJoinHyphenatedLineBreaks() {
  if (workbenchMode === 'preprocess' && jobSettingsDraft && typeof jobSettingsDraft.joinHyphenatedLineBreaks === 'boolean') {
    return jobSettingsDraft.joinHyphenatedLineBreaks;
  }
  return $('#join-hyphenated-lines')?.checked !== false;
}

function headerFooterStatusText(settings) {
  return settings.excludeHF
    ? `Header/Footer activ: top ${settings.headerPct}%, bottom ${settings.footerPct}%.`
    : settings.removeDetectedHF
      ? 'Header/Footer repetitiv va fi eliminat automat din TXT/DOCX.'
      : 'Header/Footer dezactivat.';
}

function refreshHeaderFooterPreview() {
  toggleHFRatios();
  if (workbenchMode === 'preprocess' && activeWorkbenchFile) {
    renderWorkbenchPreprocess();
  }
}

function saveHeaderFooterSettings() {
  const settings = getHeaderFooterSettingsFromUI();
  savePrefs(settings);
  refreshHeaderFooterPreview();
  setStatus(headerFooterStatusText(settings));
}

function updateJobHeaderFooterDraft(patch) {
  const draft = ensureJobSettingsDraft();
  const next = headerFooterSettingsFromObject({ ...draft, ...(patch || {}) });
  Object.assign(draft, next);
  refreshHeaderFooterPreview();
  setStatus(headerFooterStatusText(next));
  return next;
}

function updateJobDraftSetting(key, value) {
  const draft = ensureJobSettingsDraft();
  draft[key] = value;
  return draft;
}

function getScanAddPolicy() {
  const value = $('#scan-add-policy')?.value || 'rescan';
  return value === 'replace' ? 'replace' : 'rescan';
}

function sourcePathExists(path) {
  const key = scanPathKey(path);
  return sourceDirs.some((p) => scanPathKey(p) === key);
}

function resetSourcesForReplacement() {
  sourceDirs = [];
  scannedFiles = [];
  manuallyExcludedScanPaths = new Set();
  scanSeq++;
  clearRunResults();
  activeWorkbenchFile = null;
  inlinePreprocState = null;
  inlinePostState = null;
}

async function addSourcePaths(paths, label = 'surse') {
  const clean = (Array.isArray(paths) ? paths : [paths]).filter(Boolean);
  if (!clean.length) return false;

  // Dacă utilizatorul adaugă/trage explicit o imagine când filtrul e „Doar PDF”
  // (sau un PDF când filtrul e „Doar imagini”), comutăm automat pe „PDF + imagini”
  // ca fișierul să nu dispară tăcut.
  const kindSel = $('#input-kind-select');
  if (kindSel) {
    const hasPdf = clean.some((p) => /\.pdf$/i.test(String(p)));
    const hasImg = clean.some((p) => /\.(?:png|jpe?g|tiff?|bmp|webp|gif)$/i.test(String(p)));
    if ((kindSel.value === 'pdf' && hasImg) || (kindSel.value === 'image' && hasPdf)) {
      kindSel.value = 'both';
      savePrefs({ inputKind: 'both' });
    }
  }

  const shouldReplace = getScanAddPolicy() === 'replace' && (sourceDirs.length > 0 || scannedFiles.length > 0);
  if (shouldReplace) resetSourcesForReplacement();

  let added = 0;
  let restored = 0;
  for (const path of clean) {
    const before = manuallyExcludedScanPaths.size;
    restoreManuallyExcludedPath(path);
    if (manuallyExcludedScanPaths.size !== before) restored++;
    if (!sourcePathExists(path)) {
      sourceDirs.push(path);
      added++;
    }
  }

  if (added > 0 || restored > 0 || shouldReplace) {
    await rescan();
    if (shouldReplace) {
      setStatus(`Lista de scanare a fost înlocuită cu ${label}.`);
    } else {
      setStatus('Lista de scanare a fost rescanată.');
    }
    return true;
  }

  setStatus('Sursa este deja în lista de scanare.');
  return false;
}

function removeExactSourcePath(path) {
  const key = scanPathKey(path);
  sourceDirs = sourceDirs.filter((p) => scanPathKey(p) !== key);
}

function restoreManuallyExcludedPath(path) {
  manuallyExcludedScanPaths.delete(scanPathKey(path));
}

function clearRunResults() {
  fileNames = [];
  filePaths = [];
  fileStatuses = [];
  fileStatusLogKeys = [];
  lastStatusLogBySource.clear();
  $('#file-list').textContent = '';
  $('#summary').textContent = '';
  $('#progress-bar').style.width = '0%';
  $('#progress-count').textContent = '';
  $('#progress-current').textContent = '';
  updateBatchStatsFromSelection();
}

function openSettingsDrawer() {
  document.body.classList.add('settings-open');
}

function closeSettingsDrawer() {
  document.body.classList.remove('settings-open');
}

async function toggleLogPanel() {
  var panel = $('#log-panel');
  if (!panel) return;
  if (panel.style.display === 'none') {
    panel.style.display = 'flex';
    ensureLogPanelHeight();
    await refreshLogPanel();
  } else {
    panel.style.display = 'none';
  }
}

function ensureLogPanelHeight() {
  const panel = $('#log-panel');
  if (!panel || panel.dataset.sized === '1') return;
  const btn = $('#btn-log-expand');
  const height = Math.min(Math.max(window.innerHeight * 0.45, 280), window.innerHeight * 0.7);
  panel.style.height = `${Math.round(height)}px`;
  panel.classList.add('expanded');
  if (btn) btn.textContent = '▾';
  panel.dataset.sized = '1';
}

function setLogPanelExpanded(expanded) {
  const panel = $('#log-panel');
  const btn = $('#btn-log-expand');
  if (!panel) return;
  const minH = 96;
  const maxH = Math.max(window.innerHeight * 0.7, minH);
  const expandedH = Math.min(maxH, Math.max(320, window.innerHeight * 0.5));
  panel.style.height = `${expanded ? expandedH : minH}px`;
  panel.classList.toggle('expanded', expanded);
  if (btn) btn.textContent = expanded ? '▾' : '▴';
}

function initLogPanelResize() {
  const panel = $('#log-panel');
  const handle = $('#log-resize-handle');
  if (!panel || !handle) return;
  let start = null;
  handle.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    ensureLogPanelHeight();
    start = {
      y: e.clientY,
      top: panel.getBoundingClientRect().top,
      height: panel.getBoundingClientRect().height,
    };
    handle.setPointerCapture(e.pointerId);
    document.body.classList.add('resizing-log');
  });
  handle.addEventListener('pointermove', (e) => {
    if (!start) return;
    const minH = 96;
    const maxH = Math.max(window.innerHeight * 0.7, minH);
    const nextHeight = clamp(start.height + (start.y - e.clientY), minH, maxH);
    const bottom = start.top + start.height;
    panel.style.height = `${nextHeight}px`;
    panel.style.top = `${Math.max(8, bottom - nextHeight)}px`;
  });
  handle.addEventListener('pointerup', () => {
    start = null;
    document.body.classList.remove('resizing-log');
  });
  $('#btn-log-expand')?.addEventListener('click', () => {
    setLogPanelExpanded(!panel.classList.contains('expanded'));
  });
}

function statusLogTime() {
  return new Date().toLocaleTimeString('ro-RO', { hour12: false });
}

function composeLogPanelText() {
  const sections = [];
  if (statusLogEntries.length) {
    sections.push(['=== Status complet ===', ...statusLogEntries].join('\n'));
  }
  const backend = String(latestBackendLog || '').trim();
  if (backend) {
    sections.push(['=== Erori / traceback ===', backend].join('\n'));
  } else if (!statusLogEntries.length) {
    sections.push('(log gol)');
  }
  return sections.join('\n\n');
}

function renderLogPanelText() {
  const content = $('#log-content');
  if (!content) return;
  content.textContent = composeLogPanelText();
  content.scrollTop = content.scrollHeight;
}

function appendStatusLog(text, source = 'status') {
  const message = String(text || '').trim();
  if (!message) return;
  if (lastStatusLogBySource.get(source) === message) return;
  lastStatusLogBySource.set(source, message);
  statusLogEntries.push(`[${statusLogTime()}] ${source}: ${message}`);
  if (statusLogEntries.length > 500) {
    statusLogEntries = statusLogEntries.slice(-500);
  }
  const panel = $('#log-panel');
  if (panel && panel.style.display !== 'none') renderLogPanelText();
}

async function refreshLogPanel() {
  var content = $('#log-content');
  if (!content) return;
  content.textContent = 'Se încarcă...';
  try {
    var res = await api.get_logs(200);
    if (res && res.ok) {
      latestBackendLog = res.log || '';
      renderLogPanelText();
    } else {
      latestBackendLog = 'Eroare: ' + ((res && res.error) || 'necunoscută');
      renderLogPanelText();
    }
  } catch (e) {
    latestBackendLog = 'Eroare la încărcare: ' + (e.message || e);
    renderLogPanelText();
  }
}

async function openLogsFolder() {
  try {
    const res = await api.open_logs_dir();
    if (!res?.ok) setStatus(res?.error || 'Nu am putut deschide folderul de loguri');
  } catch (e) {
    reportActionError('Deschidere folder loguri', e);
  }
}

async function checkStartupCapabilities() {
  // Dependențele opționale lipsă dezactivează tăcut funcționalități
  // (cv2 → preprocesare/tabele, spylls → corecție ortografică). Anunțăm
  // utilizatorul la pornire în loc să-l lăsăm să descopere singur.
  try {
    if (!api.get_capabilities) return;
    const res = await api.get_capabilities();
    const issues = res?.ok ? (res.issues || []) : [];
    if (!issues.length) return;
    showWarning(`⚠ ${issues.map((i) => i.title).join(' • ')} — detalii în Setări → Diagnostic.`);
  } catch (e) {
    console.warn('get_capabilities failed:', e);
  }
}

function updateBatchStats({ total = 0, done = 0, queued = 0, failed = 0, current = '' } = {}) {
  // Status strip removed — compact UI. Stats visible in file list.
}

function updateBatchStatsFromSelection() {
  const total = scannedFiles.length;
  const selected = scannedFiles.filter(f => f.selected).length;
  updateBatchStats({
    total,
    done: selected,
    queued: selected,
    failed: 0,
    current: selected
      ? `${selected} fișier${selected > 1 ? 'e' : ''} selectat${selected > 1 ? 'e' : ''}`
      : 'niciun job activ',
  });
}

function updateBatchStatsFromStatus(state) {
  const total = Number(state?.total || fileNames.length || 0);
  const done = Number(state?.done || 0);
  const failed = Number(state?.counts?.failed || 0);
  const current = state?.current_file || (
    state?.phase === 'complete' ? 'procesare finalizată' : 'scanare / pregătire'
  );
  updateBatchStats({
    total,
    done,
    queued: total ? Math.max(0, total - done) : 0,
    failed,
    current,
  });
}

function selectWorkbenchFile({ path = '', name = '', status = 'pending' } = {}) {
  if (inlinePostState?.dirty) void saveInlineOcrEdits({ silent: true });
  workbenchRenderSeq++;
  activeWorkbenchFile = path ? { path, name, status } : null;
  const title = $('#main-preview-title');
  const srcMeta = $('#main-preview-source-meta');
  const ocrMeta = $('#main-preview-ocr-meta');
  const sourceBody = $('#main-preview-source-body');
  const resultBody = $('#main-preview-result-body');
  if (!title || !srcMeta || !ocrMeta || !sourceBody || !resultBody) return;
  if (!path) {
    title.textContent = 'Selectează un fișier din coadă';
    srcMeta.textContent = 'PDF / imagine';
    ocrMeta.textContent = 'postprocesare OCR';
    hideInlineModeToolbar();
    sourceBody.innerHTML = defaultPaperPreviewMarkup();
    resultBody.innerHTML = '<div class="ocr-preview-text" id="main-preview-text">Selectează un fișier. Preprocesarea și postprocesarea OCR se afișează aici, în acest workbench.</div>';
    return;
  }
  title.textContent = name || path.split(/[\\/]/).pop() || 'Selectează un fișier din coadă';
  srcMeta.textContent = /\.pdf$/i.test(path) ? 'PDF sursă' : 'imagine sursă';
  const isResult = status === 'completed' || status === 'empty' || status === 'skipped';
  ocrMeta.textContent = isResult ? 'rezultat disponibil pentru editare OCR' : 'în așteptare / pre-OCR';
  if (workbenchMode === 'preprocess') renderWorkbenchPreprocess();
  else if (workbenchMode === 'post') renderWorkbenchPostprocess();
  else {
    sourceBody.innerHTML = defaultPaperPreviewMarkup();
    resultBody.innerHTML = `<div class="ocr-preview-text" id="main-preview-text">${
      isResult
        ? 'Rezultatul OCR este disponibil. Apasă OCR pentru editare postprocesare aici.'
        : 'Fișierul nu are încă rezultat OCR. Apasă Preprocesare pentru verificarea imaginii înainte de OCR.'
    }</div>`;
  }
}

function hideInlineModeToolbar() {
  const toolbar = $('#inline-mode-toolbar');
  if (!toolbar) return;
  toolbar.hidden = true;
  toolbar.textContent = '';
  const badge = $('#preview-mode-badge');
  if (badge) badge.textContent = '';
}

function setInlineModeToolbar(nodes) {
  const toolbar = $('#inline-mode-toolbar');
  if (!toolbar) return;
  toolbar.textContent = '';
  nodes.forEach((node) => toolbar.appendChild(node));
  toolbar.hidden = false;
}

function makeToolbarRow(nodes) {
  const row = document.createElement('div');
  row.className = 'toolbar-row';
  nodes.forEach((node) => row.appendChild(node));
  return row;
}

function makeInlineButton(label, onClick, title = '') {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'btn';
  btn.textContent = label;
  const help = title || INLINE_HELP[label] || '';
  if (help) btn.title = help;
  btn.addEventListener('mousedown', (event) => {
    if (workbenchMode === 'post') event.preventDefault();
  });
  btn.addEventListener('click', onClick);
  return btn;
}

function makeInlineLabel(text) {
  const span = document.createElement('span');
  span.className = 'subtle';
  span.textContent = text;
  return span;
}

function makeInlineCheckbox(label, checked, onChange, title = '') {
  const wrap = document.createElement('label');
  wrap.className = 'checkbox-label';
  const help = title || INLINE_HELP[label] || '';
  if (help) wrap.title = help;
  const input = document.createElement('input');
  input.type = 'checkbox';
  input.checked = checked;
  input.addEventListener('change', () => onChange(input.checked));
  const span = document.createElement('span');
  span.textContent = label;
  wrap.appendChild(input);
  wrap.appendChild(span);
  return wrap;
}

function makeInlineNumber(label, value, min, max, onChange, width = 68, title = '') {
  const wrap = document.createElement('label');
  wrap.className = 'inline-label compact-number-label';
  const baseHelp = title || INLINE_HELP[label] || '';
  const rangeHelp = `Interval permis: ${min}${max == null ? '+' : `-${max}`}. Valoare curentă: ${value}.`;
  wrap.title = baseHelp ? `${baseHelp}\n${rangeHelp}` : rangeHelp;
  const span = document.createElement('span');
  span.textContent = label;
  const input = document.createElement('input');
  input.type = 'number';
  input.min = String(min);
  if (max != null) input.max = String(max);
  input.step = '1';
  input.value = String(value);
  input.style.width = `${width}px`;
  input.addEventListener('change', () => onChange(parseInt(input.value, 10), input));
  wrap.appendChild(span);
  wrap.appendChild(input);
  return wrap;
}

function makeContextControl(label, control, title = '') {
  const wrap = document.createElement('label');
  wrap.className = 'context-control';
  const help = title || INLINE_HELP[label] || '';
  if (help) wrap.title = help;
  const span = document.createElement('span');
  span.className = 'context-control-label';
  span.textContent = label;
  wrap.appendChild(span);
  wrap.appendChild(control);
  return wrap;
}

function makeAlignButton(align, title) {
  const box = document.createElement('span');
  box.style.cssText = 'display:inline-flex;flex-direction:column;width:18px;height:14px;justify-content:space-between;vertical-align:middle;';
  if (align === 'right') box.style.alignItems = 'flex-end';
  else if (align === 'center') box.style.alignItems = 'center';
  else if (align === 'justify') box.style.alignItems = 'stretch';
  else box.style.alignItems = 'flex-start';
  const widths = {left:['100%','78%','89%','56%'],center:['72%','89%','56%','78%'],right:['67%','89%','78%','56%'],justify:['100%','100%','100%','100%']};
  (widths[align]||widths.left).forEach(w => {
    const line = document.createElement('span');
    line.style.cssText = 'display:block;height:2px;min-width:4px;width:' + w + ';background:#555;border-radius:1px;';
    box.appendChild(line);
  });
  const node = makeInlineButton('', () => applyInlineRichCommand(align), title);
  node.classList.add('tool-btn','inline-tbar-btn');
  node.style.padding = '0 6px'; node.style.minWidth = '28px';
  node.style.display = 'inline-flex'; node.style.alignItems = 'center'; node.style.justifyContent = 'center';
  node.innerHTML = ''; node.appendChild(box);
  return node;
}

function _miniSlider(min, max, value, step, onChange, title, width) {
  width = width || '70px';
  const wrap = document.createElement('span');
  wrap.style.display = 'inline-flex'; wrap.style.alignItems = 'center'; wrap.style.gap = '3px';
  if (title) wrap.title = title;
  const range = document.createElement('input'); range.type = 'range';
  range.min = String(min); range.max = String(max); range.step = String(step); range.value = String(value);
  range.style.width = width; range.style.cursor = 'pointer';
  const num = document.createElement('input'); num.type = 'number';
  num.min = String(min); num.max = String(max); num.step = String(step); num.value = String(value);
  num.style.width = '48px'; num.className = 'compact-num';
  var sync = function() { var v = parseFloat(num.value); if (!isNaN(v) && v >= min && v <= max) { range.value = String(v); onChange(v); } };
  range.addEventListener('input', function() { num.value = range.value; sync(); });
  num.addEventListener('input', sync); num.addEventListener('change', sync);
  wrap.appendChild(range); wrap.appendChild(num);
  return wrap;
}

function _parseDenoiseH(value) {
  if (typeof value === 'number') return Math.max(3, Math.min(30, Math.round(value)));
  if (typeof value === 'string') { var n = parseInt(value, 10); if (!isNaN(n) && n >= 3 && n <= 30) return n; var m = {light:5,medium:12,strong:22}; return m[value.toLowerCase()] || 5; }
  return 5;
}

function setPreviewModeBadge(text) {
  const badge = $('#preview-mode-badge');
  if (badge) badge.textContent = text || '';
  $('#btn-mode-preprocess')?.classList.toggle('active', text === 'preprocesare');
  $('#btn-mode-postprocess')?.classList.toggle('active', text === 'OCR / postprocesare');
}

function appendInlineImage(targetEl, src, alt = '') {
  targetEl.innerHTML = '';
  const stage = document.createElement('div');
  stage.className = 'inline-preview-stage';
  const img = document.createElement('img');
  img.className = 'inline-preview-image';
  img.src = src;
  img.alt = alt;
  stage.appendChild(img);
  targetEl.appendChild(stage);
  return stage;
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

function attachInlineAutoPageScroll(container, opts = {}) {
  if (!container) return;
  if (container.__inlineAutoPageHandler) {
    container.removeEventListener('scroll', container.__inlineAutoPageHandler);
  }
  let ready = false;
  let lastTop = container.scrollTop;
  setTimeout(() => { ready = true; }, 450);
  const handler = () => {
    const top = container.scrollTop;
    const delta = top - lastTop;
    lastTop = top;
    if (!ready || !isScrollablePane(container)) return;
    const state = opts.getState?.();
    if (!state) return;
    if (Number(state.autoScrollBusyUntil || 0) > Date.now()) return;
    const current = Number(opts.currentIndex?.(state) || 0);
    const max = Number(opts.maxIndex?.(state) || 0);
    const nearBottom = top + container.clientHeight >= container.scrollHeight - 60;
    const nearTop = top <= 8;
    if (delta > 0 && nearBottom && current < max) {
      ready = false;
      state.autoScrollBusyUntil = Date.now() + 900;
      opts.go?.(1, 'top');
    } else if (delta < 0 && nearTop && current > 0) {
      ready = false;
      state.autoScrollBusyUntil = Date.now() + 900;
      opts.go?.(-1, 'bottom');
    }
  };
  container.__inlineAutoPageHandler = handler;
  container.addEventListener('scroll', handler, { passive: true });
}

function wireInlinePreprocessScroll(sourceBody, resultBody) {
  attachPaneScrollSync(sourceBody, resultBody);
  const go = (delta, edge) => {
    if (!inlinePreprocState) return;
    inlinePreprocState.page = clamp(inlinePreprocState.page + delta, 1, inlinePreprocState.totalPages);
    inlinePreprocState.pendingScrollEdge = edge || 'top';
    renderWorkbenchPreprocess();
  };
  const opts = {
    getState: () => (workbenchMode === 'preprocess' ? inlinePreprocState : null),
    currentIndex: (state) => Number(state.page || 1) - 1,
    maxIndex: (state) => Number(state.totalPages || 1) - 1,
    go,
  };
  attachInlineAutoPageScroll(sourceBody, opts);
  attachInlineAutoPageScroll(resultBody, opts);
  const edge = inlinePreprocState?.pendingScrollEdge || 'top';
  delete inlinePreprocState?.pendingScrollEdge;
  setPaneScrollEdge(sourceBody, edge);
  setPaneScrollEdge(resultBody, edge);
}

function wireInlinePostScroll(sourceBody, resultBody) {
  const go = (delta, edge) => {
    if (!inlinePostState?.sidecar?.pages?.length) return;
    const max = inlinePostState.sidecar.pages.length - 1;
    inlinePostState.pendingScrollEdge = edge || 'top';
    void navigateInlinePostPage(clamp(inlinePostState.pageIdx + delta, 0, max));
  };
  const opts = {
    getState: () => (workbenchMode === 'post' ? inlinePostState : null),
    currentIndex: (state) => Number(state.pageIdx || 0),
    maxIndex: (state) => Number(state.sidecar?.pages?.length || 1) - 1,
    go,
  };
  attachInlineAutoPageScroll(sourceBody, opts);
  attachInlineAutoPageScroll(resultBody, opts);
  const edge = inlinePostState?.pendingScrollEdge || 'top';
  delete inlinePostState?.pendingScrollEdge;
  setPaneScrollEdge(sourceBody, edge);
  setPaneScrollEdge(resultBody, edge);
}

function addAnonymizationPreviewOverlay(stage, page) {
  if (!stage || !page) return;
  const pageW = Number(page.width_px || 0);
  const pageH = Number(page.height_px || 0);
  if (!pageW || !pageH) return;
  const anonMarkers = /\[(?:NUME|CNP|ADRESA|EMAIL|TELEFON|ACT IDENTITATE)\]/i;
  const boxes = [];
  for (const para of page.paragraphs || []) {
    const txt = String(para.text || '');
    if (!anonMarkers.test(txt)) continue;
    const b = para.bbox || [];
    if (b.length < 4) continue;
    boxes.push({
      x: (Number(b[0]) / pageW) * 100,
      y: (Number(b[1]) / pageH) * 100,
      w: (Number(b[2]) / pageW) * 100,
      h: (Number(b[3]) / pageH) * 100,
    });
  }
  if (!boxes.length) return;
  const overlay = document.createElement('div');
  overlay.className = 'anonymization-overlay';
  boxes.forEach(box => {
    const el = document.createElement('div');
    el.className = 'anon-preview-box';
    el.style.left = `${box.x}%`;
    el.style.top = `${box.y}%`;
    el.style.width = `${box.w}%`;
    el.style.height = `${box.h}%`;
    el.title = 'Text anonimizat automat';
    overlay.appendChild(el);
  });
  stage.appendChild(overlay);
}

function addOcrLinkOverlay(stage, page) {
  if (!stage || !page) return;
  const pageW = Number(page.width_px || 0);
  const pageH = Number(page.height_px || 0);
  if (!pageW || !pageH) return;
  const overlay = document.createElement('div');
  overlay.className = 'anonymization-overlay';
  stage.appendChild(overlay);
  (page.paragraphs || []).forEach((para, idx) => {
    const b = para.bbox || [];
    if (b.length < 4) return;
    const id = String(para.id || `p${page.page || 1}_${idx}`);
    const box = document.createElement('div');
    box.className = 'ocr-link-box';
    box.dataset.paraId = id;
    box.title = 'Click pentru paragraful OCR corespunzător';
    box.style.left = `${(Number(b[0]) / pageW) * 100}%`;
    box.style.top = `${(Number(b[1]) / pageH) * 100}%`;
    box.style.width = `${(Number(b[2]) / pageW) * 100}%`;
    box.style.height = `${(Number(b[3]) / pageH) * 100}%`;
    box.addEventListener('click', () => {
      const paraEl = findLinkedOcrParagraph(id);
      if (paraEl) {
        paraEl.scrollIntoView({ block: 'center', behavior: 'smooth' });
        activateInlineLinkFromElement(paraEl);
      } else {
        activateInlineLink(id);
      }
    });
    overlay.appendChild(box);
  });
}

function parseLinkIds(node) {
  if (!node) return [];
  try {
    const ids = JSON.parse(node.dataset.linkIds || '[]');
    if (Array.isArray(ids)) return ids.map(String).filter(Boolean);
  } catch {}
  const id = node.dataset.paraId;
  return id ? [String(id)] : [];
}

function findLinkedOcrParagraph(sourceId) {
  const exact = document.querySelector(`.inline-ocr-page p[data-para-id="${CSS.escape(String(sourceId))}"]`);
  if (exact) return exact;
  for (const p of document.querySelectorAll('.inline-ocr-page p[data-link-ids]')) {
    if (parseLinkIds(p).includes(String(sourceId))) return p;
  }
  return null;
}

function activateInlineLink(paraId) {
  document.querySelectorAll('.ocr-link-box.active').forEach(el => el.classList.remove('active'));
  document.querySelectorAll('.inline-ocr-page p.active-linked').forEach(el => el.classList.remove('active-linked'));
  const para = findLinkedOcrParagraph(paraId);
  const ids = para ? parseLinkIds(para) : [String(paraId)];
  let firstBox = null;
  ids.forEach((id) => {
    const box = document.querySelector(`.ocr-link-box[data-para-id="${CSS.escape(String(id))}"]`);
    if (box) {
      box.classList.add('active');
      if (!firstBox) firstBox = box;
    }
  });
  if (firstBox) {
    firstBox.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  if (para) para.classList.add('active-linked');
}

function activateInlineLinkFromElement(para) {
  if (!para) return;
  document.querySelectorAll('.ocr-link-box.active').forEach(el => el.classList.remove('active'));
  document.querySelectorAll('.inline-ocr-page p.active-linked').forEach(el => el.classList.remove('active-linked'));
  let firstBox = null;
  for (const id of parseLinkIds(para)) {
    const box = document.querySelector(`.ocr-link-box[data-para-id="${CSS.escape(String(id))}"]`);
    if (!box) continue;
    box.classList.add('active');
    if (!firstBox) firstBox = box;
  }
  para.classList.add('active-linked');
  if (firstBox) firstBox.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}

function unionBbox(a, b) {
  if (!Array.isArray(a) || a.length < 4) return Array.isArray(b) ? b.slice(0, 4) : null;
  if (!Array.isArray(b) || b.length < 4) return a.slice(0, 4);
  const ax2 = Number(a[0] || 0) + Number(a[2] || 0);
  const ay2 = Number(a[1] || 0) + Number(a[3] || 0);
  const bx2 = Number(b[0] || 0) + Number(b[2] || 0);
  const by2 = Number(b[1] || 0) + Number(b[3] || 0);
  const x1 = Math.min(Number(a[0] || 0), Number(b[0] || 0));
  const y1 = Math.min(Number(a[1] || 0), Number(b[1] || 0));
  const x2 = Math.max(ax2, bx2);
  const y2 = Math.max(ay2, by2);
  return [x1, y1, Math.max(0, x2 - x1), Math.max(0, y2 - y1)];
}

function preprocessRegionsKey(path, page) {
  return `batchocr.prepregions.${path}.${page}`;
}

const manualSidecarSaveStates = new Map();
let lastManualSidecarError = '';

function reportManualSidecarError(label, error) {
  const detail = error?.message || String(error || 'eroare necunoscută');
  const message = `${label} nu au putut fi salvate: ${detail}`;
  console.warn(message, error);
  if (message === lastManualSidecarError) return;
  lastManualSidecarError = message;
  setStatus(message);
  showWarning(`⚠ ${message}`);
}

function runManualSidecarSave(state) {
  if (state.running) return state.promise;
  state.running = true;
  state.promise = (async () => {
    while (state.savedRevision < state.revision) {
      const targetRevision = state.revision;
      const snapshot = cloneSettingsObject(state.latest);
      const res = await state.write(snapshot);
      if (!res?.ok) throw new Error(res?.error || 'salvare respinsă de backend');
      state.savedRevision = targetRevision;
      state.error = null;
      lastManualSidecarError = '';
    }
  })().catch((error) => {
    state.error = error;
    reportManualSidecarError(state.label, error);
  }).finally(() => {
    state.running = false;
  });
  return state.promise;
}

function queueLatestManualSidecarSave(key, payload, write, label) {
  let state = manualSidecarSaveStates.get(key);
  if (!state) {
    state = {
      revision: 0,
      savedRevision: 0,
      latest: [],
      write,
      label,
      running: false,
      promise: Promise.resolve(),
      error: null,
    };
    manualSidecarSaveStates.set(key, state);
  }
  state.revision += 1;
  state.latest = cloneSettingsObject(payload);
  state.write = write;
  state.label = label;
  return runManualSidecarSave(state);
}

async function flushManualSidecarSaves() {
  const pending = [];
  for (const state of manualSidecarSaveStates.values()) {
    if (!state.running && state.savedRevision < state.revision) {
      runManualSidecarSave(state);
    }
    pending.push(state.promise);
  }
  await Promise.all(pending);
  const failed = [...manualSidecarSaveStates.values()].find(
    (state) => state.error || state.savedRevision < state.revision,
  );
  if (failed) {
    return {
      ok: false,
      error: failed.error?.message || `${failed.label} nu sunt încă salvate`,
    };
  }
  return { ok: true };
}

function loadManualPreprocessRegions(path, page) {
  try {
    const regions = JSON.parse(localStorage.getItem(preprocessRegionsKey(path, page)) || '[]');
    return Array.isArray(regions) ? regions.filter((r) => r && r.source !== 'detected') : [];
  }
  catch { return []; }
}

function hasStoredManualPreprocessRegions(path, page) {
  try { return localStorage.getItem(preprocessRegionsKey(path, page)) !== null; }
  catch { return false; }
}

function saveManualPreprocessRegions(path, page, regions) {
  const manual = (regions || []).filter((r) => r && r.source !== 'detected');
  try { localStorage.setItem(preprocessRegionsKey(path, page), JSON.stringify(manual)); }
  catch (e) { reportManualSidecarError('Regiunile de preprocesare', e); }
  if (!api?.save_preprocess_regions) return Promise.resolve();
  return queueLatestManualSidecarSave(
    `preprocess:${path}:${page}`,
    manual,
    (snapshot) => api.save_preprocess_regions(path, page, snapshot),
    'Regiunile de preprocesare',
  );
}

function persistActivePreprocessRegions() {
  const stage = document.querySelector('#main-preview-result-body .inline-preview-stage');
  if (stage && typeof stage.__persistPreprocessRegions === 'function') {
    stage.__persistPreprocessRegions();
  }
}

function markPreprocessUserInteraction() {
  if (inlinePreprocState) inlinePreprocState.followProgress = false;
}

function _detectedRegionsToEditable(detected) {
  const out = [];
  const push = (list, type) => (list || []).filter(r => Number(r.w) > 0 && Number(r.h) > 0).forEach((r) => out.push({
    type,
    x: Number(r.x || 0), y: Number(r.y || 0),
    w: Number(r.w), h: Number(r.h),
    ...(Array.isArray(r.quad) ? {quad: r.quad.map(point => [...point])} : {}),
    rows: type === 'table' ? 2 : undefined,
    cols: type === 'table' ? 2 : undefined,
    action: type === 'stamp' ? 'remove' : (type === 'figure' ? 'skip' : (type === 'column' ? 'reading_order' : 'ocr')),
    source: 'detected',
  }));
  push(detected?.tables, 'table');
  push(detected?.columns, 'column');
  push(detected?.figures, 'figure');
  push(detected?.stamps, 'stamp');
  return out;
}

function addPreprocessRegionsOverlay(stage, path, page, detectedRegions, manualFromApi, geometry, refreshDetected = false) {
  if (!stage) return;
  const overlay = document.createElement('div');
  overlay.className = 'region-management-overlay preprocess-regions-overlay';
  stage.appendChild(overlay);

  const stored = loadManualPreprocessRegions(path, page);
  const hasStored = hasStoredManualPreprocessRegions(path, page);
  const apiManual = Array.isArray(manualFromApi) ? manualFromApi.filter((r) => r && r.source !== 'detected') : [];
  const initialManual = hasStored ? stored : (apiManual.length ? apiManual : null);
  const regions = Array.isArray(initialManual) ? initialManual.map(r => mapNormalizedRegion(r, geometry)) : _detectedRegionsToEditable(detectedRegions);
  if (Array.isArray(initialManual) && refreshDetected) {
    for (const candidate of _detectedRegionsToEditable(detectedRegions)) {
      const covered = regions.some(region => {
        const intersection = Math.max(0,Math.min(region.x+region.w,candidate.x+candidate.w)-Math.max(region.x,candidate.x))
          *Math.max(0,Math.min(region.y+region.h,candidate.y+candidate.h)-Math.max(region.y,candidate.y));
        return intersection >= 0.8*Math.min(region.w*region.h,candidate.w*candidate.h);
      });
      if (!covered) regions.push(candidate);
    }
  }

  const meta = {
    table: { label: 'Tabel', color: 'var(--accent,#3b82f6)', bg: 'rgba(59,130,246,0.16)' },
    column: { label: 'Coloană text', color: '#7c3aed', bg: 'rgba(124,58,237,0.12)' },
    figure: { label: 'Figură', color: 'var(--good,#22c55e)', bg: 'rgba(34,197,94,0.14)' },
    stamp: { label: 'Ștampilă / scris', color: 'var(--bad,#ef4444)', bg: 'rgba(239,68,68,0.14)' },
  };

  function normalizeTableGrid(region) {
    const rows = clamp(parseInt(region.rows || 2, 10) || 2, 1, 50);
    const cols = clamp(parseInt(region.cols || 2, 10) || 2, 1, 20);
    region.rows = rows; region.cols = cols;
    if (!Array.isArray(region.rowLines) || region.rowLines.length !== rows + 1) {
      region.rowLines = Array.from({ length: rows + 1 }, (_, i) => (i / rows) * 100);
    }
    if (!Array.isArray(region.colLines) || region.colLines.length !== cols + 1) {
      region.colLines = Array.from({ length: cols + 1 }, (_, i) => (i / cols) * 100);
    }
    region.rowLines[0] = 0; region.rowLines[region.rowLines.length - 1] = 100;
    region.colLines[0] = 0; region.colLines[region.colLines.length - 1] = 100;
  }

  function persist() {
    saveManualPreprocessRegions(path, page, regions.map(r => mapNormalizedRegion(r, geometry, true)));
  }

  function markManual(region) {
    region.source = 'manual';
  }

  function draw() {
    overlay.textContent = '';
    if (!regions.length) {
      const empty = document.createElement('div');
      empty.className = 'region-empty-note';
      empty.textContent = 'Nu există zone confirmate pe pagina curentă.';
      overlay.appendChild(empty);
    }
    regions.forEach((region, idx) => {
      const type = meta[region.type] ? region.type : 'figure';
      region.type = type;
      const m = meta[type];
      const box = document.createElement('div');
      box.className = `region-box editable-region region-${type}`;
      box.style.left = `${region.x}%`;
      box.style.top = `${region.y}%`;
      box.style.width = `${region.w}%`;
      box.style.height = `${region.h}%`;
      box.style.borderColor = m.color;
      box.style.background = m.bg;

      let start = null;
      box.addEventListener('pointerdown', (e) => {
        if (e.target !== box) return;
        e.preventDefault();
        markPreprocessUserInteraction();
        markManual(region);
        start = { x: e.clientX, y: e.clientY, ox: region.x, oy: region.y };
        box.setPointerCapture(e.pointerId);
      });
      box.addEventListener('pointermove', (e) => {
        if (!start) return;
        const rect = stage.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return;
        updateRegionBounds(region, {
          x: clamp(start.ox + ((e.clientX - start.x) / rect.width) * 100, 0, 100 - region.w),
          y: clamp(start.oy + ((e.clientY - start.y) / rect.height) * 100, 0, 100 - region.h),
        });
        box.style.left = `${region.x}%`;
        box.style.top = `${region.y}%`;
      });
      box.addEventListener('pointerup', () => { if (start) { markManual(region); start = null; persist(); draw(); } });

      const label = document.createElement('div');
      label.className = 'region-label region-editor-label region-type-toolbar';
      [['table','Tabel'], ['column','Coloană'], ['figure','Figură'], ['stamp','Ștampilă']].forEach(([value, text]) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = text;
        btn.className = 'region-type-button';
        if (value === type) btn.classList.add('active');
        btn.title = value === type ? 'Confirmă zona ca ' + text : 'Schimbă zona în ' + text;
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          e.stopPropagation();
          markPreprocessUserInteraction();
          markManual(region);
          region.type = value;
          if (region.type === 'table') { region.action = 'ocr'; normalizeTableGrid(region); }
          if (region.type === 'column') region.action = 'reading_order';
          if (region.type === 'stamp') region.action = 'remove';
          if (region.type === 'figure') region.action = 'skip';
          persist();
          draw();
        });
        label.appendChild(btn);
      });
      box.appendChild(label);

      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'anon-del';
      del.textContent = '×';
      del.title = 'Șterge zona';
      del.addEventListener('click', (e) => {
        e.stopPropagation();
        markPreprocessUserInteraction();
        if (inlinePreprocState) inlinePreprocState.refreshDetectedRegions = false;
        regions.splice(idx, 1);
        persist(); draw();
      });
      box.appendChild(del);

      ['bottom-right','bottom-left','top-right','top-left'].forEach((corner) => {
        const h = document.createElement('div');
        h.className = `anon-resize ${corner}`;
        let rs = null;
        h.addEventListener('pointerdown', (e) => {
          e.preventDefault(); e.stopPropagation();
          markPreprocessUserInteraction();
          markManual(region);
          rs = { x: e.clientX, y: e.clientY, ox: region.x, oy: region.y, ow: region.w, oh: region.h };
          h.setPointerCapture(e.pointerId);
        });
        h.addEventListener('pointermove', (e) => {
          if (!rs) return;
          const rect = stage.getBoundingClientRect();
          if (rect.width <= 0 || rect.height <= 0) return;
          const dx = ((e.clientX - rs.x) / rect.width) * 100;
          const dy = ((e.clientY - rs.y) / rect.height) * 100;
          const bounds = {x: region.x, y: region.y, w: region.w, h: region.h};
          if (corner.includes('right')) bounds.w = clamp(rs.ow + dx, 2, 100 - region.x);
          if (corner.includes('left')) { bounds.x = clamp(rs.ox + dx, 0, rs.ox + rs.ow - 2); bounds.w = rs.ow + rs.ox - bounds.x; }
          if (corner.includes('bottom')) bounds.h = clamp(rs.oh + dy, 2, 100 - region.y);
          if (corner.includes('top')) { bounds.y = clamp(rs.oy + dy, 0, rs.oy + rs.oh - 2); bounds.h = rs.oh + rs.oy - bounds.y; }
          updateRegionBounds(region, bounds);
          box.style.left = `${region.x}%`; box.style.top = `${region.y}%`;
          box.style.width = `${region.w}%`; box.style.height = `${region.h}%`;
        });
        h.addEventListener('pointerup', () => { if (rs) markManual(region); rs = null; persist(); draw(); });
        box.appendChild(h);
      });

      if (type === 'table') {
        normalizeTableGrid(region);
        const controls = document.createElement('div');
        controls.className = 'table-region-controls';
        [['rows','Rânduri',1,50], ['cols','Coloane',1,20]].forEach(([key, text, min, max]) => {
          const input = document.createElement('input');
          input.type = 'number'; input.min = String(min); input.max = String(max);
          input.value = String(region[key]);
          input.title = text;
          input.addEventListener('change', () => {
            markManual(region);
            region[key] = clamp(parseInt(input.value || '2', 10), min, max);
            region.rowLines = null; region.colLines = null;
            normalizeTableGrid(region);
            persist(); draw();
          });
          controls.appendChild(document.createTextNode(text + ':'));
          controls.appendChild(input);
        });
        box.appendChild(controls);
        const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        svg.setAttribute('viewBox', '0 0 100 100');
        svg.setAttribute('preserveAspectRatio', 'none');
        svg.style.cssText = 'position:absolute;left:0;top:0;width:100%;height:100%;overflow:visible;pointer-events:none';
        const addGridLines = (axis, key) => region[key].slice(1, -1).forEach((pos, lineIdx) => {
          const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
          line.setAttribute('class', `table-grid-line ${axis}`);
          line.setAttribute('stroke', 'rgba(30,64,175,0.9)');
          line.setAttribute('stroke-width', '3');
          line.setAttribute('vector-effect', 'non-scaling-stroke');
          line.style.cssText = 'pointer-events:stroke;cursor:move';
          const positionLine = (pct) => {
            const [start, end] = tableGridSegment(region, axis, pct);
            for (const [suffix, point] of [['1',start],['2',end]]) {
              line.setAttribute('x'+suffix, String((point[0]-region.x)*100/region.w));
              line.setAttribute('y'+suffix, String((point[1]-region.y)*100/region.h));
            }
          };
          positionLine(pos);
          let drag = false;
          line.addEventListener('pointerdown', (e) => { e.preventDefault(); e.stopPropagation(); drag = true; line.setPointerCapture(e.pointerId); });
          line.addEventListener('pointermove', (e) => {
            if (!drag) return;
            const rect = stage.getBoundingClientRect();
            if (rect.width <= 0 || rect.height <= 0) return;
            const pct = tableGridPercentAtPoint(region, axis, [
              (e.clientX-rect.left)*100/rect.width, (e.clientY-rect.top)*100/rect.height,
            ]);
            if (pct === null) return;
            region[key][lineIdx+1] = clamp(pct, 2, 98);
            positionLine(region[key][lineIdx+1]);
          });
          line.addEventListener('pointerup', () => { if (drag) markManual(region); drag = false; region[key].sort((a,b) => a-b); persist(); draw(); });
          svg.appendChild(line);
        });
        if (region.w > 0 && region.h > 0) {
          addGridLines('col', 'colLines');
          addGridLines('row', 'rowLines');
          box.appendChild(svg);
        }
      }

      overlay.appendChild(box);
    });
  }

  stage.__addPreprocessRegion = (type, options = {}) => {
    markPreprocessUserInteraction();
    const rows = clamp(parseInt(options.rows || 3, 10) || 3, 1, 50);
    const cols = clamp(parseInt(options.cols || 3, 10) || 3, 1, 20);
    const region = {
      type,
      x: type === 'column' ? 16 : 28,
      y: type === 'column' ? 16 : 24,
      w: type === 'table' ? 38 : (type === 'column' ? 30 : 18),
      h: type === 'table' ? 18 : (type === 'column' ? 62 : 10),
      action: type === 'stamp' ? 'remove' : (type === 'figure' ? 'skip' : (type === 'column' ? 'reading_order' : 'ocr')),
      rows: type === 'table' ? rows : undefined,
      cols: type === 'table' ? cols : undefined,
      source: 'manual',
    };
    if (type === 'table') normalizeTableGrid(region);
    regions.push(region);
    persist(); draw();
  };
  stage.__clearPreprocessRegions = () => {
    markPreprocessUserInteraction();
    if (inlinePreprocState) inlinePreprocState.refreshDetectedRegions = false;
    regions.splice(0, regions.length);
    persist(); draw();
  };
  stage.__persistPreprocessRegions = () => {
    persist();
  };
  draw();
}

function anonBoxesKey(path, page) {
  return `batchocr.anonboxes.${path}.${page}`;
}

function loadManualAnonBoxes(path, page) {
  try {
    const boxes = JSON.parse(localStorage.getItem(anonBoxesKey(path, page)) || '[]');
    return Array.isArray(boxes) ? boxes : [];
  }
  catch { return []; }
}

function hasStoredManualAnonBoxes(path, page) {
  try { return localStorage.getItem(anonBoxesKey(path, page)) !== null; }
  catch { return false; }
}

async function loadManualAnonBoxesDurable(path, page) {
  const local = loadManualAnonBoxes(path, page);
  if (hasStoredManualAnonBoxes(path, page) || !api?.load_anon_boxes) return local;
  try {
    const res = await api.load_anon_boxes(path, page);
    if (!res?.ok) throw new Error(res?.error || 'citire respinsă de backend');
    const boxes = Array.isArray(res.boxes) ? res.boxes : [];
    localStorage.setItem(anonBoxesKey(path, page), JSON.stringify(boxes));
    return boxes;
  } catch (error) {
    reportManualSidecarError('Zonele de anonimizare', error);
    return local;
  }
}

function saveManualAnonBoxes(path, page, boxes) {
  try { localStorage.setItem(anonBoxesKey(path, page), JSON.stringify(boxes || [])); }
  catch (e) { reportManualSidecarError('Zonele de anonimizare', e); }
  // Also save to Python side for backend anonymization
  if (!api?.save_anon_boxes) return Promise.resolve();
  return queueLatestManualSidecarSave(
    `anonymize:${path}:${page}`,
    boxes || [],
    (snapshot) => api.save_anon_boxes(path, page, snapshot),
    'Zonele de anonimizare',
  );
}

function addHfExclusionOverlay(stageEl, pageNumber = 1) {
  const hfSettings = getActiveHeaderFooterSettings();
  if (!hfSettings.excludeHF || !stageEl) return;
  const hfOverlay = document.createElement('div');
  hfOverlay.className = 'anonymization-overlay';
  const hdrPct = hfSettings.headerPct;
  const ftrPct = hfSettings.footerPct;
  const hdr = document.createElement('div');
  hdr.className = 'hf-exclude-band';
  hdr.style.top = '0'; hdr.style.left = '0';
  hdr.style.width = '100%'; hdr.style.height = `${hdrPct}%`;
  hdr.title = `Header ${hdrPct}% — exclus din OCR`;
  if (!hfSettings.hfHeaderFirstOnly || pageNumber === 1) hfOverlay.appendChild(hdr);
  const ftr = document.createElement('div');
  ftr.className = 'hf-exclude-band';
  ftr.style.bottom = '0'; ftr.style.left = '0';
  ftr.style.width = '100%'; ftr.style.height = `${ftrPct}%`;
  ftr.title = `Footer ${ftrPct}% — exclus din OCR`;
  if (!hfSettings.hfFooterFirstOnly || pageNumber === 1) hfOverlay.appendChild(ftr);
  stageEl.appendChild(hfOverlay);
}

async function addAnonymizationOverlay(stage, path, page, geometry) {
  if (!stage) return;
  const overlay = document.createElement('div');
  overlay.className = 'anonymization-overlay';
  stage.appendChild(overlay);
  const boxes = (await loadManualAnonBoxesDurable(path, page)).map(box => mapNormalizedRegion(box, geometry));
  const persistBoxes = () => saveManualAnonBoxes(path, page,
    boxes.map(box => mapNormalizedRegion(box, geometry, true)));

  function makeResizeHandle(el, box, corner) {
    const h = document.createElement('div');
    h.className = `anon-resize ${corner}`;
    let rstart = null;
    h.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      e.stopPropagation();
      rstart = { x: e.clientX, y: e.clientY, ox: box.x, oy: box.y, ow: box.w, oh: box.h };
      h.setPointerCapture(e.pointerId);
    });
    h.addEventListener('pointermove', (e) => {
      if (!rstart) return;
      const rect = stage.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      const dx = ((e.clientX - rstart.x) / rect.width) * 100;
      const dy = ((e.clientY - rstart.y) / rect.height) * 100;
      const bounds = {x: box.x, y: box.y, w: box.w, h: box.h};
      if (corner.includes('right')) { bounds.w = clamp(rstart.ow + dx, 3, 100 - box.x); }
      if (corner.includes('left'))  { bounds.x = clamp(rstart.ox + dx, 0, rstart.ox + rstart.ow - 3); bounds.w = rstart.ow + rstart.ox - bounds.x; }
      if (corner.includes('bottom')) { bounds.h = clamp(rstart.oh + dy, 2, 100 - box.y); }
      if (corner.includes('top'))   { bounds.y = clamp(rstart.oy + dy, 0, rstart.oy + rstart.oh - 2); bounds.h = rstart.oh + rstart.oy - bounds.y; }
      updateRegionBounds(box, bounds);
      el.style.left = `${box.x}%`;
      el.style.top = `${box.y}%`;
      el.style.width = `${box.w}%`;
      el.style.height = `${box.h}%`;
    });
    h.addEventListener('pointerup', () => {
      rstart = null;
      persistBoxes();
    });
    el.appendChild(h);
  }

  function makeDeleteBtn(el, idx) {
    const d = document.createElement('button');
    d.className = 'anon-del';
    d.textContent = '×';
    d.title = 'Șterge zona';
    d.addEventListener('click', (e) => {
      e.stopPropagation();
      boxes.splice(idx, 1);
      persistBoxes();
      draw();
    });
    el.appendChild(d);
  }

  const draw = () => {
    overlay.textContent = '';
    boxes.forEach((box, idx) => {
      const el = document.createElement('div');
      el.className = 'anon-box';
      el.style.left = `${box.x}%`;
      el.style.top = `${box.y}%`;
      el.style.width = `${box.w}%`;
      el.style.height = `${box.h}%`;

      // Drag to move
      let start = null;
      el.addEventListener('pointerdown', (e) => {
        if (e.target !== el) return; // only drag from the box itself, not handles
        e.preventDefault();
        start = { x: e.clientX, y: e.clientY, ox: box.x, oy: box.y };
        el.setPointerCapture(e.pointerId);
      });
      el.addEventListener('pointermove', (e) => {
        if (!start) return;
        const rect = stage.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return;
        updateRegionBounds(box, {
          x: clamp(start.ox + ((e.clientX - start.x) / rect.width) * 100, 0, 100 - box.w),
          y: clamp(start.oy + ((e.clientY - start.y) / rect.height) * 100, 0, 100 - box.h),
        });
        el.style.left = `${box.x}%`;
        el.style.top = `${box.y}%`;
      });
      el.addEventListener('pointerup', () => {
        if (start) { start = null; persistBoxes(); }
      });

      makeDeleteBtn(el, idx);
      makeResizeHandle(el, box, 'bottom-right');
      makeResizeHandle(el, box, 'bottom-left');
      makeResizeHandle(el, box, 'top-right');
      makeResizeHandle(el, box, 'top-left');

      // Text label for manual replacement
      const labelInput = document.createElement('input');
      labelInput.className = 'anon-label-input';
      labelInput.placeholder = 'text de anonimizat';
      labelInput.value = box.label || '';
      labelInput.addEventListener('input', () => {
        box.label = labelInput.value.trim();
        persistBoxes();
      });
      labelInput.addEventListener('pointerdown', (e) => e.stopPropagation());
      el.appendChild(labelInput);

      overlay.appendChild(el);
    });
  };
  stage.__addAnonBox = () => {
    boxes.push({ x: 30, y: 25, w: 12, h: 4, label: '' });
    persistBoxes();
    draw();
  };
  draw();
}

function defaultPaperPreviewMarkup() {
  return `
    <div class="paper-preview">
      <div class="paper-line title"></div>
      <div class="paper-line wide"></div>
      <div class="paper-line"></div>
      <div class="paper-line short"></div>
      <div class="paper-box"></div>
      <div class="paper-line wide"></div>
      <div class="paper-line"></div>
      <div class="paper-line short"></div>
    </div>
  `;
}

function ensureWorkbenchTarget() {
  if (!activeWorkbenchFile?.path) {
    const target = getPreviewTargetFile();
    if (target) {
      selectWorkbenchFile({ path: target.path, name: target.rel || target.name, status: 'pending' });
    }
  }
  return !!activeWorkbenchFile?.path;
}

function clamp(n, min, max) {
  return Math.max(min, Math.min(max, n));
}

function parsePageRange(value, total) {
  const included = new Set();
  const txt = String(value || '').trim();
  if (!txt) return included;
  for (const part of txt.split(/[;,]/)) {
    const p = part.trim();
    if (!p) continue;
    const m = p.match(/^(\d+)\s*-\s*(\d+)$/);
    if (m) {
      const a = clamp(parseInt(m[1], 10), 1, total);
      const b = clamp(parseInt(m[2], 10), 1, total);
      for (let i = Math.min(a, b); i <= Math.max(a, b); i++) included.add(i);
    } else {
      const n = parseInt(p, 10);
      if (Number.isFinite(n) && n >= 1 && n <= total) included.add(n);
    }
  }
  return included;
}

function serializePageRange(included, total) {
  const pages = Array.from(included || []).filter(n => n >= 1 && n <= total).sort((a, b) => a - b);
  if (!pages.length) return '';
  const ranges = [];
  let start = pages[0];
  let prev = pages[0];
  for (let i = 1; i < pages.length; i++) {
    const cur = pages[i];
    if (cur === prev + 1) {
      prev = cur;
      continue;
    }
    ranges.push(start === prev ? String(start) : `${start}-${prev}`);
    start = prev = cur;
  }
  ranges.push(start === prev ? String(start) : `${start}-${prev}`);
  return ranges.join(';');
}

function loadInlinePreviewPrefs(path, total) {
  let all = {};
  try { all = JSON.parse(localStorage.getItem('batchocr.preview.v1') || '{}'); } catch { all = {}; }
  const entry = all[path] || {};
  const included = Array.isArray(entry.includedPages)
    ? new Set(entry.includedPages.filter(n => n >= 1 && n <= total))
    : new Set(Array.from({ length: total }, (_, i) => i + 1));
  return { included, rotations: entry.rotations || {} };
}

async function loadDurablePreviewState(path) {
  let all = {};
  try { all = JSON.parse(localStorage.getItem('batchocr.preview.v1') || '{}'); } catch { /* migrate an empty cache */ }
  const local = all[path];
  if (!api?.load_preview_state) return local;
  const result = await api.load_preview_state(path);
  if (!result?.ok) throw new Error(result?.error || 'Selecția paginilor nu poate fi citită');
  if (!result.found && local && api.save_preview_state) {
    const saved = await api.save_preview_state(path,local);
    if (!saved?.ok) throw new Error(saved?.error || 'Selecția paginilor nu poate fi salvată');
  }
  const state = result.found ? result.state : local;
  if (state) { all[path] = state; localStorage.setItem('batchocr.preview.v1',JSON.stringify(all)); }
  return state;
}

window.__batchocrPreviewStateChanged = (path, state) => {
  let all = {};
  try { all = JSON.parse(localStorage.getItem('batchocr.preview.v1') || '{}'); } catch { /* refresh cache */ }
  if (JSON.stringify(all[path]) === JSON.stringify(state)) return;
  all[path] = state;
  localStorage.setItem('batchocr.preview.v1',JSON.stringify(all));
  if (inlinePreprocState?.path === path) {
    const selected = loadInlinePreviewPrefs(path,inlinePreprocState.totalPages);
    Object.assign(inlinePreprocState,selected);
    if (workbenchMode === 'preprocess') void renderWorkbenchPreprocess();
  }
};

function intOrNull(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return null;
  return Math.trunc(n);
}

function pageSequenceFromPreprocessState(state) {
  const total = Math.max(1, intOrNull(state?.totalPages) || 1);
  const included = state?.included instanceof Set
    ? state.included
    : new Set(Array.from({ length: total }, (_, i) => i + 1));
  const pages = [];
  for (let pageNo = 1; pageNo <= total; pageNo++) {
    if (included.has(pageNo)) pages.push(pageNo);
  }
  return pages.length ? pages : Array.from({ length: total }, (_, i) => i + 1);
}

function pageFromPreprocessProgress(update, state) {
  if (!update || !state) return null;
  const total = Math.max(1, intOrNull(state.totalPages) || 1);
  const currentPage = intOrNull(update.currentPage);
  if (currentPage !== null) return clamp(currentPage, 1, total);
  const processedUnits = intOrNull(update.processedUnits);
  const totalUnits = intOrNull(update.totalUnits);
  if (processedUnits === null || totalUnits === null || totalUnits < 1) return null;
  const pages = pageSequenceFromPreprocessState(state);
  const targetIndex = clamp(processedUnits, 0, pages.length - 1);
  return pages[targetIndex] || null;
}

function applyPreprocessProgressUpdate(u, rowPath) {
  if (!rowPath || !u || u.status !== 'processing') return false;
  const processedUnits = intOrNull(u.processedUnits);
  const totalUnits = intOrNull(u.totalUnits);
  const currentPage = intOrNull(u.currentPage);
  if (processedUnits === null && currentPage === null) return false;
  const progressUpdate = { processedUnits, totalUnits, currentPage };
  preprocessProgressByPath.set(rowPath, progressUpdate);

  if (workbenchMode !== 'preprocess' || !inlinePreprocState || inlinePreprocState.path !== rowPath) {
    return false;
  }
  if (inlinePreprocState.followProgress === false) return false;
  const nextPage = pageFromPreprocessProgress(progressUpdate, inlinePreprocState);
  if (!nextPage || nextPage === inlinePreprocState.page) return false;
  inlinePreprocState.page = nextPage;
  inlinePreprocState.pendingScrollEdge = 'top';
  renderWorkbenchPreprocess();
  return true;
}

function saveInlinePreviewPrefs(path, included, rotations) {
  let all = {};
  try { all = JSON.parse(localStorage.getItem('batchocr.preview.v1') || '{}'); } catch { all = {}; }
  all[path] = {
    ...(all[path] || {}),
    includedPages: Array.from(included || []).sort((a, b) => a - b),
    rotations: rotations || {},
  };
  try { localStorage.setItem('batchocr.preview.v1', JSON.stringify(all)); } catch (e) {
    console.warn('save inline preview prefs failed:', e);
  }
  if (api?.save_preview_state) {
    void queueLatestManualSidecarSave(`preview:${path}`,all[path],snapshot=>api.save_preview_state(path,snapshot),'Selecția paginilor');
  }
}

function setWorkbenchLoading(modeLabel) {
  const sourceBody = $('#main-preview-source-body');
  const resultBody = $('#main-preview-result-body');
  if (sourceBody) sourceBody.innerHTML = '<div class="inline-preview-message">Se încarcă documentul sursă...</div>';
  if (resultBody) resultBody.innerHTML = `<div class="inline-preview-message">Se încarcă ${modeLabel}...</div>`;
}

async function renderSourcePageInline(path, targetEl, page = 1, rotation = 0, dpi = 120, isCurrent = () => true) {
  if (!targetEl) return null;
  try {
    const rendered = await api.render_page(path, page, rotation, dpi);
    if (!isCurrent()) return null;
    if (!rendered?.data_uri) throw new Error('render_page returned no image');
    const stage = appendInlineImage(targetEl, rendered.data_uri, 'Document sursă');
    return { ...rendered, stage };
  } catch (e) {
    console.warn('inline render_page failed:', e);
    if (!isCurrent()) return null;
    targetEl.innerHTML = '<div class="inline-preview-message">Nu pot randa pagina sursă aici. Deschide preview-ul dedicat dacă ai nevoie de control complet.</div>';
    return null;
  }
}

async function renderWorkbenchPreprocess() {
  if (inlinePostState?.dirty) void saveInlineOcrEdits({ silent: true });
  const seq = ++workbenchRenderSeq;
  const isCurrent = () => seq === workbenchRenderSeq;
  workbenchMode = 'preprocess';
  if (!ensureWorkbenchTarget()) {
    ensureJobSettingsDraft();
    inlinePreprocState = null;
    setPreviewModeBadge('preprocesare');
    $('#main-preview-title').textContent = 'Pregătire job';
    $('#main-preview-source-meta').textContent = 'fără fișier selectat';
    $('#main-preview-ocr-meta').textContent = 'setări pentru rularea curentă';
    $('#main-preview-source-body').innerHTML = defaultPaperPreviewMarkup();
    $('#main-preview-result-body').innerHTML = '<div class="inline-preview-message">Alege motorul, exportul, header/footer, anonimizarea și preprocesarea pentru următorul job. Selectează un fișier ca să vezi previzualizarea pe pagină.</div>';
    renderInlinePreprocessToolbar();
    setStatus('Preprocesare deschisă ca panou de job. Setările de aici nu rescriu default-urile generale.');
    return;
  }
  ensureJobSettingsDraft();
  const { path, name } = activeWorkbenchFile;
  const previous = inlinePreprocState?.path === path ? inlinePreprocState : null;
  $('#main-preview-title').textContent = name || path.split(/[\\/]/).pop();
  $('#main-preview-source-meta').textContent = 'Original';
  $('#main-preview-ocr-meta').textContent = 'Procesat cu setările curente';
  setWorkbenchLoading('preprocesarea');
  const sourceBody = $('#main-preview-source-body');
  const resultBody = $('#main-preview-result-body');
  const kind = /\.pdf$/i.test(path) ? 'pdf' : 'image';
  try {
    const pendingScrollEdge = previous?.pendingScrollEdge || 'top';
    let totalPages = previous?.totalPages || 1;
    if (!previous) {
      await loadDurablePreviewState(path);
      if (!isCurrent()) return;
      try {
        const count = await api.get_pdf_page_count(path);
        if (!isCurrent()) return;
        if (Number.isInteger(count) && count > 0) totalPages = count;
      } catch (e) {
        console.warn('inline render_thumbnails failed:', e);
      }
    }
    if (!isCurrent()) return;
    const prefs = previous || loadInlinePreviewPrefs(path, totalPages);
    const includedForState = prefs.included || new Set(Array.from({ length: totalPages }, (_, i) => i + 1));
    const progressPage = isProcessing
      ? pageFromPreprocessProgress(preprocessProgressByPath.get(path), { totalPages, included: includedForState })
      : null;
    const page = clamp(progressPage || previous?.page || 1, 1, totalPages);
    inlinePreprocState = {
      path,
      totalPages,
      page,
      included: includedForState,
      rotations: prefs.rotations || {},
      pendingScrollEdge,
      followProgress: previous?.followProgress === false ? false : true,
      refreshDetectedRegions: !!previous?.refreshDetectedRegions,
    };
    renderInlinePreprocessToolbar();
    const rotation = Number(inlinePreprocState.rotations[String(page)] || 0);
    const res = await api.render_preprocessing_preview(
      path, page, rotation, getPreprocessOptionsFromUI().dpi || 150, getPreprocessOptionsFromUI(),
    );
    if (!isCurrent()) return;
    if (!res?.original || !res?.processed) throw new Error(res?.error || 'render_preprocessing_preview failed');
    const origStage = appendInlineImage(sourceBody, res.original.data_uri, 'Original');
    addHfExclusionOverlay(origStage, page);
    const processedStage = appendInlineImage(resultBody, res.processed.data_uri, 'Procesat');
    await addAnonymizationOverlay(processedStage, path, page, res.geometry);
    if (!isCurrent()) return;
    // Regiuni detectate (tabele, coloane, figuri, ștampile)
    var pw = res.processed.w, ph = res.processed.h;
    if (pw && ph) {
      var regions = { tables: [], columns: [], figures: [], stamps: [] };
      const percentages = r => ({
        x: (r.x/pw)*100, y: (r.y/ph)*100, w: (r.w/pw)*100, h: (r.h/ph)*100,
        ...(Array.isArray(r.quad) ? {quad: r.quad.map(([x,y]) => [(x/pw)*100,(y/ph)*100])} : {}),
      });
      (res.table_regions || []).forEach(r => regions.tables.push(percentages(r)));
      (res.column_regions || []).forEach(r => regions.columns.push(percentages(r)));
      (res.figure_regions || []).forEach(r => regions.figures.push(percentages(r)));
      (res.stamp_regions || []).forEach(r => regions.stamps.push(percentages(r)));
      addPreprocessRegionsOverlay(processedStage, path, page, regions, res.manual_regions || [], res.geometry, inlinePreprocState.refreshDetectedRegions);
    }
    wireInlinePreprocessScroll(sourceBody, resultBody);
  } catch (e) {
    console.warn('inline preprocessing preview failed:', e);
    if (!isCurrent()) return;
    await renderSourcePageInline(path, sourceBody, inlinePreprocState?.page || 1, 0, 120, isCurrent);
    if (!isCurrent()) return;
    resultBody.innerHTML = `<div class="inline-preview-message">Nu pot genera preprocesarea inline pentru acest ${kind}. Verifică fișierul sau setările de preprocesare.</div>`;
  }
}

function renderInlinePreprocessToolbar() {
  ensureJobSettingsDraft();
  const hasPreviewTarget = !!inlinePreprocState;
  const {
    path = '',
    page = 1,
    totalPages = 1,
    included = new Set([1]),
    rotations = {},
  } = inlinePreprocState || {};
  setPreviewModeBadge('preprocesare');
  const rerenderAfterOptionChange = (selector, value) => {
    const el = $(selector);
    if (!el) return;
    withoutPreferencePersistence(() => {
      if (el.type === 'checkbox') el.checked = !!value;
      else el.value = String(value);
      el.dispatchEvent(new Event('change', { bubbles: true }));
    });
    saveJobDraftFromUI();
    togglePreprocessControls();
    renderWorkbenchPreprocess();
  };
  const go = (delta) => {
    if (!inlinePreprocState) return;
    markPreprocessUserInteraction();
    inlinePreprocState.page = clamp(inlinePreprocState.page + delta, 1, totalPages);
    renderWorkbenchPreprocess();
  };

  var syncPreprocess = function() { saveJobDraftFromUI(); renderWorkbenchPreprocess(); };
  var applyOptimizedPreprocess = function() {
    const values = {
      '#prep-enabled': true,
      '#prep-autorotate': false,
      '#prep-autocrop': false,
      '#prep-punch-holes': false,
      '#prep-deskew': true,
      '#prep-denoise': true,
      '#prep-binarize': true,
      '#prep-clahe': true,
      '#prep-sharpen': true,
      '#prep-illum-norm': false,
      '#prep-morph-open': false,
      '#prep-morph-repair': false,
      '#prep-upscale': false,
    };
    Object.entries(values).forEach(([sel, checked]) => { const el = $(sel); if (el) el.checked = checked; });
    if ($('#prep-denoise-h')) $('#prep-denoise-h').value = '5';
    if ($('#prep-denoise-h-num')) $('#prep-denoise-h-num').value = '5';
    if ($('#prep-denoise-method')) $('#prep-denoise-method').value = 'bilateral';
    if ($('#prep-binarize-method')) $('#prep-binarize-method').value = 'adaptive';
    if ($('#prep-adaptive-block')) $('#prep-adaptive-block').value = '31';
    if ($('#prep-adaptive-c')) $('#prep-adaptive-c').value = '15';
    if ($('#prep-clahe-clip')) $('#prep-clahe-clip').value = '2';
    if ($('#prep-clahe-clip-num')) $('#prep-clahe-clip-num').value = '2';
    if ($('#prep-sharpen-strength')) $('#prep-sharpen-strength').value = '1';
    if ($('#prep-sharpen-strength-num')) $('#prep-sharpen-strength-num').value = '1';
    if ($('#prep-morph-open-kernel')) $('#prep-morph-open-kernel').value = '2';
    if ($('#prep-morph-repair-kernel')) $('#prep-morph-repair-kernel').value = '2';
    saveJobDraftFromUI();
    renderWorkbenchPreprocess();
  };

  function cloneSettingsSelect(selector, onChange, extraClass = '') {
    const source = $(selector);
    const select = document.createElement('select');
    select.className = `select compact-select ${extraClass}`.trim();
    if (source) {
      select.innerHTML = source.innerHTML;
      select.value = source.value;
      select.disabled = source.disabled;
    }
    select.addEventListener('change', function() {
      if (source) {
        source.value = select.value;
        withoutPreferencePersistence(() => {
          source.dispatchEvent(new Event('change', { bubbles: true }));
        });
      }
      saveJobDraftFromUI();
      if (onChange) onChange(select.value, select);
    });
    return select;
  }

  function setHiddenCheckbox(selector, checked, afterChange) {
    const el = $(selector);
    if (!el) return;
    el.checked = checked;
    withoutPreferencePersistence(() => {
      el.dispatchEvent(new Event('change', { bubbles: true }));
    });
    saveJobDraftFromUI();
    if (afterChange) afterChange();
  }

  function setHiddenSelect(selector, value, afterChange) {
    const el = $(selector);
    if (!el) return;
    el.value = value;
    withoutPreferencePersistence(() => {
      el.dispatchEvent(new Event('change', { bubbles: true }));
    });
    saveJobDraftFromUI();
    if (afterChange) afterChange();
  }

  const categoryOrder = [
    ['engine', 'Motor OCR'],
    ['export', 'Export'],
    ['hf', 'Header/Footer'],
    ['pages', 'Pagini'],
    ['preprocess', 'Preprocesare'],
    ['table', 'Tabel'],
    ['images', 'Imagini'],
    ['anonymize', 'Anonimizare'],
    ['scanner', 'Scanner'],
  ];

  const activateCategory = (key) => {
    inlinePreprocessActiveCategory = inlinePreprocessActiveCategory === key ? null : key;
    renderInlinePreprocessToolbar();
  };
  const categoryButtons = categoryOrder.map(([key, label]) => {
    const btn = makeInlineButton(label, () => activateCategory(key));
    btn.classList.add('context-tab');
    if (inlinePreprocessActiveCategory === key) btn.classList.add('active');
    return btn;
  });

  function buildEngineRow() {
    const engineButtons = visibleEngineDefinitions(productInfo).map(({ id: value, label }) => {
      const btn = makeInlineButton(label, () => {
        const sel = $('#engine-select');
        if (!sel) return;
        sel.value = value;
        withoutPreferencePersistence(() => {
          sel.dispatchEvent(new Event('change', { bubbles: true }));
        });
        saveJobDraftFromUI();
        updateEngineHint();
        renderInlinePreprocessToolbar();
      });
      const opt = document.querySelector(`#engine-select option[value="${value}"]`);
      btn.classList.add('engine-tab');
      if ($('#engine-select')?.value === value) btn.classList.add('active');
      if (opt?.disabled || isProcessing) btn.disabled = true;
      return btn;
    });
    const items = [
      makeInlineLabel('Motor OCR'),
      ...engineButtons,
      makeInlineButton('Compară 1 pagină', () => openEngineCompareModal()),
      makeInlineLabel($('#engine-hint')?.textContent || ''),
    ];
    if ($('#engine-select')?.value === 'docling' && $('#docling-ocr-backend')) {
      items.push(
        makeContextControl(
          'Backend OCR:',
          cloneSettingsSelect('#docling-ocr-backend'),
          'Backend-ul OCR folosit de Docling pentru scanuri. Apple Vision este disponibil numai pe macOS; Auto alege backend-ul disponibil pe platformă.',
        ),
      );
    }
    return makeToolbarRow(items);
  }

  function buildExportRow() {
    const syncFormats = function() {
      enforceOneFormat({ target: $('#fmt-txt') });
      saveJobDraftFromUI();
      selectedOutputFormats = getSelectedFormatsFromUI();
      toggleDocxLevelRow();
      togglePdfOptionsRow();
      renderInlinePreprocessToolbar();
    };
    const items = [
      makeInlineCheckbox('TXT', $('#fmt-txt').checked, function(checked) {
        setHiddenCheckbox('#fmt-txt', checked, syncFormats);
      }, 'Export text simplu'),
      makeInlineCheckbox('DOCX', $('#fmt-docx').checked, function(checked) {
        setHiddenCheckbox('#fmt-docx', checked, syncFormats);
      }, 'Export Word'),
      makeInlineCheckbox('HTML', !!$('#fmt-html')?.checked, function(checked) {
        setHiddenCheckbox('#fmt-html', checked, syncFormats);
      }, 'Export pagină HTML cu tabele reale'),
      makeInlineCheckbox('MD', !!$('#fmt-md')?.checked, function(checked) {
        setHiddenCheckbox('#fmt-md', checked, syncFormats);
      }, 'Export Markdown curat cu titluri și tabele'),
      makeInlineCheckbox('JSON', !!$('#fmt-json')?.checked, function(checked) {
        setHiddenCheckbox('#fmt-json', checked, syncFormats);
      }, 'Export JSON structurat (.structured.json)'),
      makeInlineCheckbox('PDF căutabil', $('#fmt-pdf').checked, function(checked) {
        setHiddenCheckbox('#fmt-pdf', checked, syncFormats);
      }, 'PDF original cu strat text OCR'),
      makeInlineCheckbox('Corecție text', $('#spell-check').checked, function(checked) {
        setHiddenCheckbox('#spell-check', checked);
      }),
      makeInlineCheckbox('Diacritice RO', !!$('#restore-diacritics')?.checked, function(checked) {
        setHiddenCheckbox('#restore-diacritics', checked);
      }, 'Restaurează automat diacriticele românești (ă, â, î, ș, ț) după OCR, 100% offline'),
      makeInlineCheckbox('Unește despărțiri', getActiveJoinHyphenatedLineBreaks(), function(checked) {
        updateJobDraftSetting('joinHyphenatedLineBreaks', !!checked);
        renderInlinePreprocessToolbar();
      }, 'Lipește cuvintele rupte la capăt de rând, de tip pre- / ședinte'),
      makeInlineCheckbox('Suprascrie', $('#overwrite').checked, function(checked) {
        setHiddenCheckbox('#overwrite', checked);
      }),
    ];
    if ($('#fmt-docx').checked) {
      const level = getDocxLevel();
      [
        [0, 'DOCX sigur'],
        [1, 'Liste/tabele'],
        [2, 'Titluri prudente'],
        [3, 'Layout experimental'],
      ].forEach(function(item) {
        const btn = makeInlineButton(item[1], function() {
          const radio = document.querySelector(`input[name="docx-level"][value="${item[0]}"]`);
          if (radio) {
            radio.checked = true;
            withoutPreferencePersistence(() => {
              radio.dispatchEvent(new Event('change', { bubbles: true }));
            });
            saveJobDraftFromUI();
          }
          renderInlinePreprocessToolbar();
        });
        if (level === item[0]) btn.classList.add('active');
        items.push(btn);
      });
    }
    if ($('#fmt-pdf').checked) {
      items.push(
        makeContextControl('PDF:', cloneSettingsSelect('#pdf-mode-select')),
        makeContextControl('Text PDF:', cloneSettingsSelect('#pdf-text-policy-select')),
        makeContextControl('Optimizare:', cloneSettingsSelect('#pdf-optimize-select'))
      );
    }
    return makeToolbarRow(items);
  }

  function buildProfilesRow() {
    const profileSelect = cloneSettingsSelect('#profile-select', function(value) {
      const headerSelect = $('#header-profile-select');
      if (headerSelect) headerSelect.value = value;
    }, 'profile-inline-select');
    profileSelect.style.minWidth = '180px';
    return makeToolbarRow([
      makeContextControl('Profil:', profileSelect),
      makeInlineButton('Încarcă', function() {
        if ($('#profile-select')) $('#profile-select').value = profileSelect.value;
        loadSelectedProfile();
        renderInlinePreprocessToolbar();
      }),
      makeInlineButton('Salvează', async function() {
        await saveCurrentProfile();
        renderInlinePreprocessToolbar();
      }),
      makeInlineButton('Șterge', async function() {
        if ($('#profile-select')) $('#profile-select').value = profileSelect.value;
        await deleteSelectedProfile();
        renderInlinePreprocessToolbar();
      }),
    ]);
  }

  function buildOtherSettingsRow() {
    const inputKind = cloneSettingsSelect('#input-kind-select', function() {
      renderInlinePreprocessToolbar();
    });
    const scanAddPolicy = cloneSettingsSelect('#scan-add-policy');
    const savePreprocessOnly = function() {
      saveJobDraftFromUI();
    };
    const duplex = document.createElement('select');
    duplex.className = 'select compact-select';
    [
      ['none', 'Duplex normal'],
      ['even180', 'Pagini pare 180°'],
      ['odd180', 'Pagini impare 180°'],
    ].forEach(function(item) {
      const opt = document.createElement('option');
      opt.value = item[0];
      opt.textContent = item[1];
      if (item[0] === ($('#prep-duplex-rotate')?.value || 'none')) opt.selected = true;
      duplex.appendChild(opt);
    });
    duplex.addEventListener('change', function() {
      if ($('#prep-duplex-rotate')) $('#prep-duplex-rotate').value = duplex.value;
      savePreprocessOnly();
      renderWorkbenchPreprocess();
    });
    const splitRanges = document.createElement('input');
    splitRanges.type = 'text';
    splitRanges.className = 'text-input compact-input';
    splitRanges.placeholder = '1-3;4-8';
    splitRanges.value = $('#prep-split-ranges')?.value || '';
    splitRanges.style.width = '120px';
    splitRanges.addEventListener('change', function() {
      if ($('#prep-split-ranges')) $('#prep-split-ranges').value = splitRanges.value;
      savePreprocessOnly();
    });
    const items = [
      makeContextControl('Tip fișiere:', inputKind),
      makeContextControl('La surse noi:', scanAddPolicy),
      makeInlineCheckbox('Sari pagini goale', ($('#prep-skipblank')||{}).checked || false, function(checked) {
        if ($('#prep-skipblank')) $('#prep-skipblank').checked = checked;
        savePreprocessOnly();
      }, 'Nu procesează paginile detectate ca albe'),
      makeContextControl('Rotație duplex:', duplex),
      makeInlineCheckbox('Split la pagini goale', ($('#prep-splitblank')||{}).checked || false, function(checked) {
        if ($('#prep-splitblank')) $('#prep-splitblank').checked = checked;
        savePreprocessOnly();
      }, 'Împarte PDF-ul în documente separate la pagini goale'),
      makeContextControl('Intervale split:', splitRanges),
      makeInlineNumber('DPI randare:', parseInt($('#prep-dpi')?.value || '300', 10), 120, 600, function(v, el) {
        const value = clamp(v || 300, 120, 600);
        el.value = String(value);
        rerenderAfterOptionChange('#prep-dpi', value);
      }, 70),
    ];
    return makeToolbarRow(items);
  }

  function buildPagesRow() {
    const input = document.createElement('input');
    input.type = 'number';
    input.className = 'text-input compact-input page-number-input';
    input.min = '1';
    input.max = String(totalPages);
    input.value = String(page);
    input.addEventListener('change', () => {
      markPreprocessUserInteraction();
      inlinePreprocState.page = clamp(parseInt(input.value, 10) || 1, 1, totalPages);
      renderWorkbenchPreprocess();
    });
    const include = makeInlineCheckbox('Include pagina', included.has(page), function(checked) {
      if (checked) included.add(page);
      else included.delete(page);
      inlinePreprocState.included = new Set(included);
      saveInlinePreviewPrefs(path, inlinePreprocState.included, rotations);
      renderInlinePreprocessToolbar();
    });
    const pages = document.createElement('div');
    pages.className = 'page-chip-list';
    for (let i = 1; i <= totalPages; i++) {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'page-chip';
      chip.textContent = String(i);
      if (included.has(i)) chip.classList.add('selected');
      if (i === page) chip.classList.add('current');
      chip.addEventListener('click', () => {
        markPreprocessUserInteraction();
        if (included.has(i)) included.delete(i);
        else included.add(i);
        inlinePreprocState.page = i;
        inlinePreprocState.included = new Set(included);
        saveInlinePreviewPrefs(path, inlinePreprocState.included, rotations);
        renderWorkbenchPreprocess();
      });
      pages.appendChild(chip);
    }
    return makeToolbarRow([
      makeInlineButton('‹', () => go(-1), 'Pagina anterioară'),
      makeContextControl('Pagina:', input),
      makeInlineLabel(`/ ${totalPages}`),
      makeInlineButton('›', () => go(1), 'Pagina următoare'),
      include,
      makeInlineButton('Rotește', () => {
        markPreprocessUserInteraction();
        const key = String(page);
        inlinePreprocState.rotations[key] = ((Number(rotations[key] || 0) + 90) % 360);
        saveInlinePreviewPrefs(path, included, inlinePreprocState.rotations);
        renderWorkbenchPreprocess();
      }),
      makeInlineLabel(`${included.size} / ${totalPages} selectate`),
      pages,
    ]);
  }

  function buildPreprocessRow() {
    const prepEnabled = $('#prep-enabled').checked;
    const block = makeInlineNumber('Bloc:', parseInt($('#prep-adaptive-block')?.value || '31', 10), 15, 99, function(v, el) {
      const value = clamp(v || 31, 15, 99) | 1;
      el.value = String(value);
      $('#prep-adaptive-block').value = String(value);
      syncPreprocess();
    }, 58, INLINE_HELP['Bloc binarizare:']);
    const cVal = makeInlineNumber('Prag C:', parseInt($('#prep-adaptive-c')?.value || '15', 10), -20, 30, function(v, el) {
      const value = clamp(v || 0, -20, 30);
      el.value = String(value);
      $('#prep-adaptive-c').value = String(value);
      syncPreprocess();
    }, 58);
    const hVal = parseInt($('#prep-denoise-h')?.value || '5', 10);
    const denoiseStrength = makeContextControl('Intensitate:', _miniSlider(3, 30, hVal, 1, function(v) {
      $('#prep-denoise-h').value = v;
      $('#prep-denoise-h-num').value = v;
      syncPreprocess();
    }, '', '86px'), INLINE_HELP['Intensitate denoise:']);
    const denoiseMethod = document.createElement('select');
    denoiseMethod.className = 'select compact-select';
    ['auto','median','bilateral','nlm'].forEach(function(m) {
      const o = document.createElement('option');
      o.value = m; o.textContent = m;
      if (m === ($('#prep-denoise-method')?.value || 'auto')) o.selected = true;
      denoiseMethod.appendChild(o);
    });
    denoiseMethod.addEventListener('change', function() { $('#prep-denoise-method').value = denoiseMethod.value; syncPreprocess(); });
    const binMethod = document.createElement('select');
    binMethod.className = 'select compact-select';
    ['adaptive','otsu','global'].forEach(function(m) {
      const o = document.createElement('option');
      o.value = m; o.textContent = m;
      if (m === ($('#prep-binarize-method')?.value || 'adaptive')) o.selected = true;
      binMethod.appendChild(o);
    });
    binMethod.addEventListener('change', function() { $('#prep-binarize-method').value = binMethod.value; syncPreprocess(); });
    const dpi = makeInlineNumber('DPI:', parseInt($('#prep-dpi')?.value || '300', 10), 120, 600, function(v, el) {
      const value = clamp(v || 300, 120, 600);
      el.value = String(value);
      rerenderAfterOptionChange('#prep-dpi', value);
    }, 70);
    const claheClip = makeContextControl('Contrast:', _miniSlider(0.5, 5, parseFloat($('#prep-clahe-clip')?.value || '2'), 0.1, function(v) {
      $('#prep-clahe-clip').value = v;
      $('#prep-clahe-clip-num').value = v;
      syncPreprocess();
    }, '', '82px'), INLINE_HELP['Contrast CLAHE:']);
    const sharp = makeContextControl('Intensitate:', _miniSlider(0.1, 3, parseFloat($('#prep-sharpen-strength')?.value || '1'), 0.1, function(v) {
      $('#prep-sharpen-strength').value = v;
      $('#prep-sharpen-strength-num').value = v;
      syncPreprocess();
    }, '', '82px'), INLINE_HELP['Intensitate sharpen:']);
    const row1 = [
      makeInlineButton('Setări optimizate', applyOptimizedPreprocess, 'Aplică un profil conservator pentru scanuri: fără rotație automată, denoise ușor, binarizare adaptivă, CLAHE și sharpen moderat'),
      makeInlineCheckbox('Aplică', prepEnabled, function(checked) { rerenderAfterOptionChange('#prep-enabled', checked); }),
    ];
    const row2 = [];
    if (prepEnabled) {
      row1.push(
        makeInlineCheckbox('Auto-rotire', $('#prep-autorotate').checked, function(checked) { rerenderAfterOptionChange('#prep-autorotate', checked); }),
        makeInlineCheckbox('Auto-crop', !!$('#prep-autocrop')?.checked, function(checked) { if ($('#prep-autocrop')) $('#prep-autocrop').checked = checked; rerenderAfterOptionChange('#prep-autocrop', checked); }),
        makeInlineCheckbox('Perforații', !!$('#prep-punch-holes')?.checked, function(checked) { if ($('#prep-punch-holes')) $('#prep-punch-holes').checked = checked; rerenderAfterOptionChange('#prep-punch-holes', checked); }),
        makeInlineCheckbox('Deskew', $('#prep-deskew').checked, function(checked) { rerenderAfterOptionChange('#prep-deskew', checked); }),
        makeInlineCheckbox('Denoise', $('#prep-denoise').checked, function(checked) { rerenderAfterOptionChange('#prep-denoise', checked); }),
        denoiseStrength,
        makeContextControl('Metodă:', denoiseMethod, INLINE_HELP['Metodă denoise:']),
        makeInlineCheckbox('Binarizare', $('#prep-binarize').checked, function(checked) { rerenderAfterOptionChange('#prep-binarize', checked); }),
        makeContextControl('Metodă:', binMethod, INLINE_HELP['Metodă binarizare:']),
        block,
        cVal
      );
      row2.push(
        makeInlineCheckbox('CLAHE', ($('#prep-clahe')||{}).checked || false, function(checked) { if ($('#prep-clahe')) $('#prep-clahe').checked = checked; rerenderAfterOptionChange('#prep-clahe', checked); }),
        claheClip,
        makeInlineCheckbox('Sharpen', ($('#prep-sharpen')||{}).checked || false, function(checked) { if ($('#prep-sharpen')) $('#prep-sharpen').checked = checked; rerenderAfterOptionChange('#prep-sharpen', checked); }),
        sharp,
        makeInlineCheckbox('Normalizare iluminare', ($('#prep-illum-norm')||{}).checked || false, function(checked) { if ($('#prep-illum-norm')) $('#prep-illum-norm').checked = checked; rerenderAfterOptionChange('#prep-illum-norm', checked); }),
        makeInlineCheckbox('Morph open', ($('#prep-morph-open')||{}).checked || false, function(checked) { if ($('#prep-morph-open')) $('#prep-morph-open').checked = checked; rerenderAfterOptionChange('#prep-morph-open', checked); }),
        makeInlineNumber('Kernel:', parseInt($('#prep-morph-open-kernel')?.value || '2', 10), 2, 5, function(v, el) {
          const value = clamp(v || 2, 2, 5);
          el.value = String(value);
          $('#prep-morph-open-kernel').value = String(value);
          syncPreprocess();
        }, 58, INLINE_HELP['Kernel morph open:']),
        makeInlineCheckbox('Morph repair', ($('#prep-morph-repair')||{}).checked || false, function(checked) { if ($('#prep-morph-repair')) $('#prep-morph-repair').checked = checked; rerenderAfterOptionChange('#prep-morph-repair', checked); }),
        makeInlineNumber('Kernel:', parseInt($('#prep-morph-repair-kernel')?.value || '2', 10), 2, 3, function(v, el) {
          const value = clamp(v || 2, 2, 3);
          el.value = String(value);
          $('#prep-morph-repair-kernel').value = String(value);
          syncPreprocess();
        }, 58, INLINE_HELP['Kernel morph repair:']),
        makeInlineCheckbox('Upscale 2x', ($('#prep-upscale')||{}).checked || false, function(checked) { if ($('#prep-upscale')) $('#prep-upscale').checked = checked; rerenderAfterOptionChange('#prep-upscale', checked); }),
        dpi
      );
    }
    return row2.length ? [makeToolbarRow(row1), makeToolbarRow(row2)] : [makeToolbarRow(row1)];
  }

  function buildTableRow() {
    const rows = makeInlineNumber('Număr rânduri:', inlineTableDefaults.rows, 1, 50, function(v, el) {
      inlineTableDefaults.rows = clamp(v || 3, 1, 50);
      el.value = String(inlineTableDefaults.rows);
    }, 64);
    const cols = makeInlineNumber('Număr coloane:', inlineTableDefaults.cols, 1, 20, function(v, el) {
      inlineTableDefaults.cols = clamp(v || 3, 1, 20);
      el.value = String(inlineTableDefaults.cols);
    }, 64);
    return makeToolbarRow([
      makeInlineCheckbox('Detectare automată tabele', ($('#prep-table-detect')||{}).checked || false, function(checked) {
        if ($('#prep-table-detect')) $('#prep-table-detect').checked = checked;
        rerenderAfterOptionChange('#prep-table-detect', checked);
      }),
      rows,
      cols,
      makeInlineButton('Adaugă tabel', function() {
        var stage = document.querySelector('#main-preview-result-body .inline-preview-stage');
        if (stage && stage.__addPreprocessRegion) stage.__addPreprocessRegion('table', inlineTableDefaults);
      }, 'Desenează un tabel manual cu rândurile și coloanele setate aici'),
      makeInlineButton('Adaugă coloană text', function() {
        var stage = document.querySelector('#main-preview-result-body .inline-preview-stage');
        if (stage && stage.__addPreprocessRegion) stage.__addPreprocessRegion('column');
      }, 'Desenează o coloană de text; OCR-ul va folosi coloanele confirmate pentru ordinea de citire'),
      makeInlineButton('Șterge zone', function() {
        var stage = document.querySelector('#main-preview-result-body .inline-preview-stage');
        if (stage && stage.__clearPreprocessRegions) stage.__clearPreprocessRegions();
      }, 'Șterge zonele confirmate de pe pagina curentă'),
    ]);
  }

  function buildHeaderFooterRow() {
    const hf = getActiveHeaderFooterSettings();
    return makeToolbarRow([
      makeInlineCheckbox('Ignoră Header/Footer', hf.excludeHF, function(checked) {
        updateJobHeaderFooterDraft({ excludeHF: checked });
      }, 'Exclude header/footer din OCR'),
      makeInlineCheckbox('Elimină header/footer repetitiv', hf.removeDetectedHF, function(checked) {
        updateJobHeaderFooterDraft({ removeDetectedHF: checked });
      }, 'Detectează antete/subsoluri repetitive și le scoate din TXT/DOCX'),
      makeInlineNumber('Header top %:', hf.headerPct, 0, 30, function(v, el) {
        const value = clamp(v || 0, 0, 30);
        el.value = String(value);
        updateJobHeaderFooterDraft({ headerPct: value });
      }, 58),
      makeInlineNumber('Footer bottom %:', hf.footerPct, 0, 30, function(v, el) {
        const value = clamp(v || 0, 0, 30);
        el.value = String(value);
        updateJobHeaderFooterDraft({ footerPct: value });
      }, 58),
      makeInlineCheckbox('Header doar prima pagină', hf.hfHeaderFirstOnly, function(checked) {
        updateJobHeaderFooterDraft({ hfHeaderFirstOnly: checked });
      }),
      makeInlineCheckbox('Footer doar prima pagină', hf.hfFooterFirstOnly, function(checked) {
        updateJobHeaderFooterDraft({ hfFooterFirstOnly: checked });
      }),
    ]);
  }

  function buildImagesRow() {
    return makeToolbarRow([
      makeInlineCheckbox('Detectare figuri', ($('#prep-figure-detect')||{}).checked || false, function(checked) { if ($('#prep-figure-detect')) $('#prep-figure-detect').checked = checked; rerenderAfterOptionChange('#prep-figure-detect', checked); }),
      makeInlineButton('Adaugă figură', function() {
        var stage = document.querySelector('#main-preview-result-body .inline-preview-stage');
        if (stage && stage.__addPreprocessRegion) stage.__addPreprocessRegion('figure');
      }),
      makeInlineCheckbox('Detectare ștampile/scris', ($('#prep-stamp-detect')||{}).checked || false, function(checked) { if ($('#prep-stamp-detect')) $('#prep-stamp-detect').checked = checked; rerenderAfterOptionChange('#prep-stamp-detect', checked); }),
      makeInlineCheckbox('Elimină ștampile/scris', ($('#prep-remove-stamps')||{}).checked || false, function(checked) { if ($('#prep-remove-stamps')) $('#prep-remove-stamps').checked = checked; rerenderAfterOptionChange('#prep-remove-stamps', checked); }),
      makeInlineButton('Adaugă zonă', function() {
        var stage = document.querySelector('#main-preview-result-body .inline-preview-stage');
        if (stage && stage.__addPreprocessRegion) stage.__addPreprocessRegion('stamp');
      }),
      makeInlineButton('Zone detectate', function() {
        var overlays = document.querySelectorAll('.region-management-overlay');
        overlays.forEach(function(o) { o.style.display = (o.style.display === 'none' ? '' : 'none'); });
      }),
    ]);
  }

  function buildAdvancedRow() {
    const savePreprocessOnly = function() {
      saveJobDraftFromUI();
    };
    const duplex = document.createElement('select');
    duplex.className = 'select compact-select';
    [
      ['none', 'Duplex normal'],
      ['even180', 'Pagini pare 180°'],
      ['odd180', 'Pagini impare 180°'],
    ].forEach(function(item) {
      const opt = document.createElement('option');
      opt.value = item[0];
      opt.textContent = item[1];
      if (item[0] === ($('#prep-duplex-rotate')?.value || 'none')) opt.selected = true;
      duplex.appendChild(opt);
    });
    duplex.addEventListener('change', function() {
      if ($('#prep-duplex-rotate')) $('#prep-duplex-rotate').value = duplex.value;
      savePreprocessOnly();
      renderWorkbenchPreprocess();
    });
    const splitRanges = document.createElement('input');
    splitRanges.type = 'text';
    splitRanges.className = 'text-input compact-input';
    splitRanges.placeholder = '1-3;4-8';
    splitRanges.value = $('#prep-split-ranges')?.value || '';
    splitRanges.style.width = '120px';
    splitRanges.addEventListener('change', function() {
      if ($('#prep-split-ranges')) $('#prep-split-ranges').value = splitRanges.value;
      savePreprocessOnly();
    });
    return makeToolbarRow([
      makeInlineCheckbox('Sari pagini goale', ($('#prep-skipblank')||{}).checked || false, function(checked) {
        if ($('#prep-skipblank')) $('#prep-skipblank').checked = checked;
        savePreprocessOnly();
      }, 'Nu procesează paginile detectate ca albe'),
      makeContextControl('Rotație duplex:', duplex),
      makeInlineCheckbox('Split la pagini goale', ($('#prep-splitblank')||{}).checked || false, function(checked) {
        if ($('#prep-splitblank')) $('#prep-splitblank').checked = checked;
        savePreprocessOnly();
      }, 'Împarte PDF-ul în documente separate la pagini goale'),
      makeContextControl('Intervale split:', splitRanges),
      makeInlineNumber('DPI randare:', parseInt($('#prep-dpi')?.value || '300', 10), 120, 600, function(v, el) {
        const value = clamp(v || 300, 120, 600);
        el.value = String(value);
        rerenderAfterOptionChange('#prep-dpi', value);
      }, 70),
    ]);
  }

  function buildAnonRow() {
    const anonItems = [
      makeInlineCheckbox('Anonimizare', $('#anon-enabled').checked, function(checked) {
        $('#anon-enabled').checked = checked;
        toggleAnonymizeControls();
        saveJobDraftFromUI();
      }),
    ];
    const nameMode = cloneSettingsSelect('#anon-name-mode', function() {
      saveJobDraftFromUI();
      renderInlinePreprocessToolbar();
    });
    anonItems.push(makeContextControl('Nume:', nameMode, 'Hibrid local folosește reguli juridice plus NER românesc local dacă modelul este instalat.'));
    [['#anon-name','Nume'],['#anon-cnp','CNP'],['#anon-address','Adresă'],['#anon-phone','Telefon'],['#anon-email','Email'],['#anon-id-series','Serie act']].forEach(function(t) {
      const el = $(t[0]);
      if (!el) return;
      anonItems.push(makeInlineCheckbox(t[1], el.checked, function(checked) {
        el.checked = checked;
        saveJobDraftFromUI();
      }));
    });
    anonItems.push(makeInlineButton('Adaugă box pe document', function() {
      var stage = document.querySelector('#main-preview-result-body .inline-preview-stage');
      if (stage && stage.__addAnonBox) stage.__addAnonBox();
    }));
    return makeToolbarRow(anonItems);
  }

  const categoryRow = makeToolbarRow(categoryButtons);
  categoryRow.classList.add('primary-category-row');
  const rows = [categoryRow];
  const needsPreviewRow = () => makeToolbarRow([
    makeInlineLabel('Selectează un fișier pentru controale pe pagină și zone desenate.'),
  ]);
  if (inlinePreprocessActiveCategory === 'engine') rows.push(buildEngineRow());
  if (inlinePreprocessActiveCategory === 'export') rows.push(buildExportRow());
  if (inlinePreprocessActiveCategory === 'hf') rows.push(buildHeaderFooterRow());
  if (inlinePreprocessActiveCategory === 'pages') rows.push(hasPreviewTarget ? buildPagesRow() : needsPreviewRow());
  if (inlinePreprocessActiveCategory === 'preprocess') rows.push(...buildPreprocessRow());
  if (inlinePreprocessActiveCategory === 'table') rows.push(buildTableRow());
  if (inlinePreprocessActiveCategory === 'images') rows.push(buildImagesRow());
  if (inlinePreprocessActiveCategory === 'anonymize') rows.push(buildAnonRow());
  if (inlinePreprocessActiveCategory === 'scanner') rows.push(buildAdvancedRow());
  setInlineModeToolbar(rows);
}

async function renderWorkbenchPostprocess() {
  if (inlinePostState?.dirty) void saveInlineOcrEdits({ silent: true });
  const seq = ++workbenchRenderSeq;
  const isCurrent = () => seq === workbenchRenderSeq;
  workbenchMode = 'post';
  if (!ensureWorkbenchTarget()) return;
  const { path, name, status } = activeWorkbenchFile;
  const resultReady = status === 'completed' || status === 'empty' || status === 'skipped';
  $('#main-preview-title').textContent = name || path.split(/[\\/]/).pop();
  $('#main-preview-source-meta').textContent = 'Pagină sursă';
  $('#main-preview-ocr-meta').textContent = resultReady ? 'Text extras' : 'fără rezultat OCR încă';
  setWorkbenchLoading('postprocesarea OCR');
  const sourceBody = $('#main-preview-source-body');
  const resultBody = $('#main-preview-result-body');
  if (!resultReady) {
    hideInlineModeToolbar();
    await renderSourcePageInline(path, sourceBody, 1, 0, 120, isCurrent);
    if (!isCurrent()) return;
    resultBody.innerHTML = '<div class="inline-preview-message">Fișierul nu are încă rezultat OCR. După procesare, textul extras va apărea aici.</div>';
    return;
  }
  try {
    const destDir = getDestPath();
    const stateKey = JSON.stringify([path, destDir]);
    const cached = inlinePostStates.get(stateKey);
    const sidecar = cached?.dirty ? cached.sidecar : await api.load_sidecar(path, destDir);
    if (!isCurrent()) return;
    if (sidecar?.pages?.length) {
      inlinePostState = cached || { path, name, sidecar, pageIdx: 0, destDir, dirty: false, pendingEdits: {} };
      inlinePostState.sidecar = sidecar;
      inlinePostState.pageIdx = Math.min(inlinePostState.pageIdx, sidecar.pages.length - 1);
      inlinePostStates.set(stateKey, inlinePostState);
      await renderInlinePostPage();
      return;
    }
    const res = await api.load_output_text(path, getDestPath());
    if (!isCurrent()) return;
    hideInlineModeToolbar();
    await renderSourcePageInline(path, sourceBody, 1, 0, 120, isCurrent);
    if (!isCurrent()) return;
    renderFallbackInlineText(resultBody, res?.ok ? (res.text || '') : '');
  } catch (e) {
    console.warn('inline load_output_text failed:', e);
    if (!isCurrent()) return;
    hideInlineModeToolbar();
    await renderSourcePageInline(path, sourceBody, 1, 0, 120, isCurrent);
    if (!isCurrent()) return;
    resultBody.innerHTML = '<div class="inline-preview-message">Nu pot încărca textul OCR inline.</div>';
  }
}

function renderFallbackInlineText(resultBody, text) {
  resultBody.innerHTML = '';
  const div = document.createElement('div');
  div.className = 'ocr-preview-text';
  div.contentEditable = 'false';
  div.spellcheck = false;
  div.textContent = String(text || '').trim() || 'Rezultatul OCR este gol.';
  resultBody.appendChild(div);
}

function isMarkdownTableText(text) {
  const lines = String(text || '').trim().split(/\r?\n/);
  return lines.length >= 2 && lines[0].includes('|') && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(lines[1]);
}

function markdownTableToElement(text) {
  const table = document.createElement('table');
  table.className = 'preview-ocr-table';
  const lines = String(text || '').trim().split(/\r?\n/).filter(Boolean);
  const rows = lines.filter((_, idx) => idx !== 1).map(line =>
    line.replace(/^\s*\|?|\|?\s*$/g, '').split('|').map(cell => cell.trim()),
  );
  rows.forEach((cells, idx) => {
    const tr = document.createElement('tr');
    cells.forEach((cell) => {
      const node = document.createElement(idx === 0 ? 'th' : 'td');
      node.textContent = cell;
      tr.appendChild(node);
    });
    table.appendChild(tr);
  });
  return table;
}

async function renderInlinePostPage({ forceReflow = false } = {}) {
  if (!inlinePostState?.sidecar?.pages?.length) return;
  captureInlineOcrEdits();
  const state = inlinePostState;
  const seq = ++workbenchRenderSeq;
  const isCurrent = () => seq === workbenchRenderSeq && inlinePostState === state && workbenchMode === 'post';
  const page = inlinePostState.sidecar.pages[inlinePostState.pageIdx];
  lowConfCursorIndex = -1;
  const sourceBody = $('#main-preview-source-body');
  const resultBody = $('#main-preview-result-body');
  $('#main-preview-source-meta').textContent = `Pagină sursă ${inlinePostState.pageIdx + 1} / ${inlinePostState.sidecar.pages.length}`;
  $('#main-preview-ocr-meta').textContent = `Text editabil ${inlinePostState.pageIdx + 1} / ${inlinePostState.sidecar.pages.length}`;
  renderInlinePostToolbar();
  const sourceRender = await renderSourcePageInline(
    inlinePostState.sidecar.source_path || inlinePostState.path,
    sourceBody,
    Number(page.original_page || page.page || inlinePostState.pageIdx + 1),
    Number(page.rotation_applied || 0),
    120,
    isCurrent,
  );
  if (!isCurrent()) return;
  if (sourceRender?.stage) {
    addOcrLinkOverlay(sourceRender.stage, page);
    addAnonymizationPreviewOverlay(sourceRender.stage, page);
  }
  resultBody.innerHTML = '';
  const root = document.createElement('div');
  root.className = 'ocr-preview-text inline-ocr-page';
  root.__editorState = state;
  root.dataset.pageIndex = String(state.pageIdx);
  root.contentEditable = 'true';
  root.spellcheck = false;
  // Right-click → Hunspell suggestions
  root.addEventListener('contextmenu', async (e) => {
    const sel = window.getSelection();
    if (sel.isCollapsed) return; // only show for selected word
    e.preventDefault();
    const word = sel.toString().trim();
    if (!word || word.length < 2) return;
    try {
      const res = await api.suggest_spelling(word);
      const suggestions = res?.ok && Array.isArray(res.suggestions) ? res.suggestions.slice(0, 8) : [];
      showContextMenu(e.clientX, e.clientY, word, suggestions);
    } catch { /* ignore */ }
  });
  const paragraphs = Array.isArray(page.paragraphs) ? page.paragraphs : [];
  if (!paragraphs.length && !(page.text || '').trim()) {
    const p = document.createElement('p');
    p.dataset.paraId = `p${page.page || inlinePostState.pageIdx + 1}_0`;
    p.textContent = ' ';
    root.appendChild(p);
  } else if (!paragraphs.length) {
    // Fallback: raw text, apply reflow
    const flowed = reflowParagraphs(page.text || '', paragraphSensitivity);
    for (const line of flowed.split('\n')) {
      if (!line.trim()) continue;
      const p = document.createElement('p');
      p.dataset.paraId = `rp_${Math.random().toString(36).slice(2, 8)}`;
      p.textContent = line.trim();
      p.addEventListener('mouseenter', () => activateInlineLinkFromElement(p));
      p.addEventListener('click', () => activateInlineLinkFromElement(p));
      root.appendChild(p);
    }
  } else {
    // Statistical paragraph merging based on bbox data.
    // Methods: median gap ratio, IQR threshold, indentation, short-line.
    // Slider 0 = merge all, 50 = statistical threshold, 100 = split all.

    // Collect bbox info
    const pw = Number(page.width_px || 2480);
    const items = paragraphs.map((pa, i) => {
      const b = pa.bbox || [0, 0, 0, 0];
      const txt = String(pa.text || '').trim();
      const bbox = [
        Number(b[0] || 0),
        Number(b[1] || 0),
        Number(b[2] || 0),
        Number(b[3] || 0),
      ];
      const rawConf = typeof pa.conf === 'number' ? pa.conf : null;
      const lowConfWords = Array.isArray(pa.low_conf_words) ? pa.low_conf_words : [];
      return {
        id: String(pa.id || `p${page.page || inlinePostState.pageIdx + 1}_${i}`),
        sourceIds: [String(pa.id || `p${page.page || inlinePostState.pageIdx + 1}_${i}`)],
        text: txt, html: pa.html || '', fmt: pa.format || {},
        bbox,
        conf: rawConf,
        lowConfWords,
        x: bbox[0], y: bbox[1],
        w: bbox[2], h: bbox[3],
        bottom: bbox[1] + bbox[3],
        isHeading: (
          (txt === txt.toUpperCase() && txt.length >= 3 && txt.length <= 100) ||
          (txt.length <= 70 && txt.endsWith(':')) ||
          /^(?:Art\.?|Articolul|Capitolul|Secțiunea|Anexa)\s+\d/.test(txt)
        ),
        isTable: isMarkdownTableText(txt) || pa.kind === 'table',
      };
    }).filter(it => it.text);

    let merged = [];
    if (items.length <= 1 || (!forceReflow && (page.__edited || items.some(it => it.html)))) {
      merged = items.map((it) => ({ ...it }));
    } else {
      // Compute gaps between consecutive items
      const gaps = [];
      for (let i = 1; i < items.length; i++) {
        gaps.push(Math.max(0, items[i].y - items[i-1].bottom));
      }
      gaps.sort((a, b) => a - b);
      const medianGap = gaps[Math.floor(gaps.length / 2)] || 10;
      const q75 = gaps[Math.floor(gaps.length * 0.75)] || medianGap;
      const iqr = q75 - gaps[Math.floor(gaps.length * 0.25)] || medianGap * 0.5;

      // Median X position of body lines (for indentation)
      const bodyXs = items.filter(it => !it.isHeading && !it.isTable).map(it => it.x);
      bodyXs.sort((a, b) => a - b);
      const medianX = bodyXs[Math.floor(bodyXs.length / 2)] || 0;

      // Gap multiplier from slider: 0→3.5 (merge all), 50→1.5 (statistical), 100→0.3 (split all)
      const gapMultiplier = 3.5 - (paragraphSensitivity / 100) * 3.2;
      const paraThreshold = Math.max(5, medianGap * gapMultiplier + iqr * 0.3);

      // Merge items
      for (const it of items) {
        if (it.isHeading || it.isTable) {
          merged.push({ ...it, _locked: true });
          continue;
        }
        const prev = merged.length ? merged[merged.length - 1] : null;
        if (!prev || prev._locked) {
          merged.push({ ...it });
          continue;
        }
        const gap = Math.max(0, it.y - prev.bottom);
        const indent = it.x - medianX;
        const isIndented = indent > pw * 0.04;  // 4% of page width
        const prevShort = prev.w < pw * 0.45;    // short line = paragraph end

        if (gap > paraThreshold || isIndented || prevShort) {
          merged.push({ ...it });
        } else {
          if (prev.html || it.html) {
            const asHtml = (item) => {
              if (item.html) return item.html;
              const span = document.createElement('span'); span.textContent = item.text;
              return span.innerHTML;
            };
            prev.html = asHtml(prev) + ' ' + asHtml(it);
          }
          prev.text += ' ' + it.text;
          prev.sourceIds = [...(prev.sourceIds || [prev.id]), ...(it.sourceIds || [it.id])].map(String);
          prev.bbox = unionBbox(prev.bbox, it.bbox);
          prev.bottom = it.bottom;
          prev.w = Math.max(prev.w, it.w);
          if (typeof it.conf === 'number') {
            prev.conf = typeof prev.conf === 'number' ? Math.min(prev.conf, it.conf) : it.conf;
          }
          if (Array.isArray(it.lowConfWords) && it.lowConfWords.length) {
            prev.lowConfWords = [...(prev.lowConfWords || []), ...it.lowConfWords];
          }
        }
      }
    }

    for (let i = 0; i < merged.length; i++) {
      const item = merged[i];
      const p = document.createElement('p');
      p.dataset.paraId = String(item.id || `sg${page.page || inlinePostState.pageIdx + 1}_${i}`);
      p.dataset.linkIds = JSON.stringify(item.sourceIds || [p.dataset.paraId]);
      p.dataset.bbox = JSON.stringify(item.bbox || []);
      if (item.html) {
        p.innerHTML = sanitizeEditableHtml(item.html);
      } else if (isMarkdownTableText(item.text)) {
        p.appendChild(markdownTableToElement(item.text));
      } else {
        p.textContent = item.text;
      }
      if (item.fmt?.style && item.fmt.style !== 'body') p.classList.add(`rich-${item.fmt.style}`);
      if (item.fmt?.align) p.style.textAlign = item.fmt.align;
      if (item.fmt?.fontSize) p.style.fontSize = item.fmt.fontSize;
      const isLowConf = (
        (typeof item.conf === 'number' && item.conf < 0.75)
        || (Array.isArray(item.lowConfWords) && item.lowConfWords.length > 0)
      );
      if (isLowConf) {
        p.classList.add('ocr-low-conf');
        const pct = typeof item.conf === 'number' ? `${Math.round(item.conf * 100)}%` : 'scăzută';
        const wordsNote = item.lowConfWords?.length ? ` (${item.lowConfWords.slice(0, 4).join(', ')})` : '';
        p.title = `Încredere OCR ${pct}${wordsNote} — apasă F4 pentru verificare`;
      }
      p.addEventListener('mouseenter', () => activateInlineLinkFromElement(p));
      p.addEventListener('click', () => activateInlineLinkFromElement(p));
      root.appendChild(p);
    }
  }
  root.addEventListener('input', () => {
    state.dirty = true;
    scheduleInlineOcrAutosave();
  });
  resultBody.appendChild(root);
  wireInlinePostScroll(sourceBody, resultBody);
  return root;
}

function renderInlinePostToolbar() {
  if (!inlinePostState?.sidecar?.pages?.length) return;
  setPreviewModeBadge('OCR / postprocesare');
  const total = inlinePostState.sidecar.pages.length;
  const input = document.createElement('input');
  input.type = 'number';
  input.className = 'text-input compact-input page-number-input';
  input.min = '1';
  input.max = String(total);
  input.value = String(inlinePostState.pageIdx + 1);
  input.addEventListener('change', () => {
    void navigateInlinePostPage(clamp((parseInt(input.value, 10) || 1) - 1, 0, total - 1));
  });
  const go = (delta) => {
    void navigateInlinePostPage(clamp(inlinePostState.pageIdx + delta, 0, total - 1));
  };
  const btn = (label, command, title = '') => {
    const node = makeInlineButton(label, () => applyInlineRichCommand(command), title);
    node.classList.add('tool-btn', 'inline-tbar-btn');
    return node;
  };
  const exportBtn = (label, ext) => makeInlineButton(label, async () => {
    const state = inlinePostState;
    if (!state) return;
    if (state.dirty && !await saveInlineOcrEdits({ silent: true })) return;
    const ok = await api.open_output_file(state.path, state.destDir || '', ext);
    if (!ok) setStatus(`Nu există încă export ${label} pentru acest fișier`);
  }, `Deschide export ${label}`);


  setInlineModeToolbar([
    // Row 1: nav + text + lists + font + align + paragraph
    makeToolbarRow([
      makeInlineButton('◀', () => go(-1), 'Pagina anterioară'),
      input,
      makeInlineLabel(`/ ${total}`),
      makeInlineButton('▶', () => go(1), 'Pagina următoare'),
      btn('B', 'bold', 'Bold'),
      btn('I', 'italic', 'Italic'),
      btn('U', 'underline', 'Underline'),
      btn('•', 'bulletList', 'Listă'),
      btn('1.', 'numberList', 'Numerotată'),
      btn('a.', 'alphaList', 'Litere'),
      btn('A−', 'fontDown', 'Font mai mic'),
      btn('A+', 'fontUp', 'Font mai mare'),
      makeAlignButton('left', 'Stânga'),
      makeAlignButton('center', 'Centrat'),
      makeAlignButton('right', 'Dreapta'),
      makeAlignButton('justify', 'Justificat'),
      makeInlineLabel('Paragrafe:'),
      makeInlineButton('Unire', mergeSelectedLines, 'Unește liniile selectate'),
      makeInlineButton('Separare', splitSelectedLines, 'Separă paragraful la propoziții'),
      makeInlineButton('Auto', autoMergePage, 'Reaplică unificarea automată'),
      (() => {
        const range = document.createElement('input');
        range.type = 'range'; range.min = '0'; range.max = '100';
        range.value = String(paragraphSensitivity);
        range.style.width = '60px'; range.style.cursor = 'pointer';
        range.title = 'Sensibilitate: ' + paragraphSensitivity + '%';
        range.addEventListener('input', () => {
          paragraphSensitivity = parseInt(range.value, 10);
          range.title = 'Sensibilitate: ' + paragraphSensitivity + '%';
        });
        return range;
      })(),
    ]),
    // Row 2: verificare + export
    makeToolbarRow([
      makeInlineButton('Incerte (F4)', () => jumpToLowConfidenceItem(1), 'Sari la următorul paragraf/cuvânt cu încredere OCR < 75% (F4 / Shift+F4)'),
      exportBtn('DOCX', 'docx'),
      exportBtn('PDF', 'pdf'),
      exportBtn('HTML', 'html'),
      exportBtn('MD', 'md'),
      exportBtn('JSON', 'json'),
      exportBtn('TXT', 'txt'),
    ]),
  ]);
}

let lowConfCursorIndex = -1;

async function jumpToLowConfidenceItem(delta = 1) {
  if (workbenchMode !== 'post') return;
  const state = inlinePostState;
  let items = Array.from(document.querySelectorAll('#main-preview-result-body .ocr-low-conf'));
  const direction = delta >= 0 ? 1 : -1;
  let next = lowConfCursorIndex < 0 ? (direction > 0 ? 0 : items.length-1) : lowConfCursorIndex+direction;
  if (!items.length || next < 0 || next >= items.length) {
    const pages = state?.sidecar?.pages || [];
    const current = state?.pageIdx || 0;
    for (let step = 1; step < pages.length; step++) {
      const idx = (current+step*direction+pages.length)%pages.length;
      if (!(pages[idx].paragraphs || []).some(pa => String(pa.text || '').trim() && (
        (typeof pa.conf === 'number' && pa.conf < 0.75) || pa.low_conf_words?.length
      ))) continue;
      await navigateInlinePostPage(idx);
      if (inlinePostState !== state || state.pageIdx !== idx) return;
      items = Array.from(document.querySelectorAll('#main-preview-result-body .ocr-low-conf'));
      if (items.length) break;
    }
    next = direction > 0 ? 0 : items.length-1;
  }
  if (!items.length) {
    setStatus('Nu există cuvinte/paragrafe cu încredere scăzută (< 75%) pe acest document.');
    return;
  }
  items.forEach((el) => el.classList.remove('ocr-low-conf-active'));
  lowConfCursorIndex = next;
  const target = items[lowConfCursorIndex];
  target.classList.add('ocr-low-conf-active');
  target.scrollIntoView({ behavior: 'smooth', block: 'center' });
  activateInlineLinkFromElement(target);
  setStatus(`Verificare încredere scăzută: ${lowConfCursorIndex + 1} / ${items.length} (F4 = următorul)`);
}

function applyInlineRichCommand(command) {
  if (workbenchMode !== 'post') return;
  document.execCommand('styleWithCSS', false, true);
  const map = {
    bold: 'bold',
    italic: 'italic',
    underline: 'underline',
    left: 'justifyLeft',
    center: 'justifyCenter',
    right: 'justifyRight',
    justify: 'justifyFull',
    bulletList: 'insertUnorderedList',
    numberList: 'insertOrderedList',
    fontUp: 'fontSize',
    fontDown: 'fontSize',
  };
  if (command === 'alphaList') {
    document.execCommand('insertOrderedList', false, null);
    const sel = window.getSelection();
    const node = sel?.anchorNode?.nodeType === Node.TEXT_NODE ? sel.anchorNode.parentElement : sel?.anchorNode;
    const list = node?.closest?.('ol');
    if (list) list.style.listStyleType = 'lower-alpha';
  } else {
    const cmd = map[command];
    if (!cmd) return;
    const currentSize = parseInt(document.queryCommandValue?.('fontSize'), 10) || 3;
    const value = command === 'fontUp' ? String(clamp(currentSize+1,1,7))
      : command === 'fontDown' ? String(clamp(currentSize-1,1,7)) : null;
    document.execCommand(cmd, false, value);
  }
  if (inlinePostState) inlinePostState.dirty = true;
  scheduleInlineOcrAutosave();
}

function reflowParagraphs(text, sensitivity = 50) {
  // Multi-cue paragraph detection based on ABBYY/LABLER/LEADTOOLS methods.
  // Cues: (1) blank-line gap ratio  (2) short-line ending  (3) indentation
  //       (4) ALL-CAPS heading      (5) punctuation ending  (6) colon heading
  // sensitivity 0 = merge everything, 100 = keep all breaks

  const lines = String(text || '').split('\n');
  // First pass: measure median line length and detect line properties
  const nonEmpty = lines.map(l => l.trim()).filter(Boolean);
  if (nonEmpty.length <= 1) return nonEmpty.join('\n');

  const lengths = nonEmpty.map(l => l.length);
  lengths.sort((a, b) => a - b);
  const medianLen = lengths[Math.floor(lengths.length / 2)] || 40;

  // Thresholds derived from sensitivity (0→100)
  // t_short: below this fraction of median length = short line (paragraph end)
  const t_short = 0.3 + (sensitivity / 100) * 0.45;   // 0.30 → 0.75
  // t_gap: blank lines needed to break (inverted)
  const t_gap = 3.0 - (sensitivity / 100) * 2.7;       // 3.0 → 0.3
  // t_indent: indentation chars to consider as paragraph start
  const t_indent = 5 - (sensitivity / 100) * 4.5;       // 5 → 0.5

  const out = [];
  let buf = [];
  let emptyCount = 0;
  let lastLineLen = 0;

  function isHeading(line) {
    const s = line.trim();
    if (!s) return false;
    if (s === s.toUpperCase() && s.length >= 3 && s.length <= 100) return true;
    if (s.length <= 70 && s.endsWith(':')) return true;
    if (/^(?:Art\.?|Articolul|Capitolul|Secțiunea|Secţiunea|Anexa|CAP\.?)\s+\d/.test(s)) return true;
    if (/^(?:Art\.?|Articolul|Capitolul|Secțiunea|Secţiunea|Anexa|CAP\.?)\s+\d/.test(s)) return true;
    return false;
  }

  function flush() {
    if (buf.length) {
      out.push(buf.join(' '));
      buf = [];
    }
  }

  for (const line of lines) {
    const stripped = line.trim();
    if (!stripped) {
      emptyCount++;
      continue;
    }

    const indent = line.length - line.trimStart().length;
    const lineLen = stripped.length;
    const isShort = lineLen < medianLen * t_short && lineLen > 0;
    const endsParagraph = /[.!?»"']$/.test(stripped);
    const isIndented = indent >= t_indent && lastLineLen > 0;
    const heading = isHeading(stripped);

    // Decide whether to start a new paragraph
    let breakHere = false;
    if (heading) {
      breakHere = true;
    } else if (emptyCount >= t_gap) {
      breakHere = true;
    } else if (isIndented && buf.length > 0) {
      breakHere = true;
    } else if (isShort && endsParagraph && buf.length > 0) {
      breakHere = true;
    }

    if (breakHere && buf.length) {
      flush();
      if (emptyCount >= t_gap) out.push('');
    }

    buf.push(stripped);
    emptyCount = 0;
    lastLineLen = lineLen;
  }
  flush();
  return out.join('\n');
}

function mergeSelectedLines() {
  if (workbenchMode !== 'post' || !inlinePostState) return;
  const root = document.querySelector('#main-preview-result-body .inline-ocr-page');
  if (!root) return;
  const sel = window.getSelection();
  if (!sel.rangeCount || sel.isCollapsed) {
    setStatus('Selectează rândurile pe care vrei să le unești');
    return;
  }
  // Gather all <p> elements that intersect the selection
  const range = sel.getRangeAt(0);
  const allParas = Array.from(root.querySelectorAll('p[data-para-id]'));
  const selected = allParas.filter(p => sel.containsNode(p, true));
  if (selected.length < 2) {
    setStatus('Selectează cel puțin două rânduri pentru unire');
    return;
  }
  // Merge all selected paragraphs into the first one
  const first = selected[0];
  first.innerHTML = selected.map(p => sanitizeEditableHtml(p.innerHTML).trim()).filter(Boolean).join(' ');
  let mergedBox = null;
  for (const paragraph of selected) {
    try {
      const box = JSON.parse(paragraph.dataset.bbox || 'null');
      if (Array.isArray(box) && box.length === 4) mergedBox = unionBbox(mergedBox,box);
    } catch { /* keep valid source boxes */ }
  }
  if (mergedBox) first.dataset.bbox = JSON.stringify(mergedBox);
  first.dataset.linkIds = JSON.stringify(selected.flatMap(parseLinkIds));
  // Remove the rest
  for (let i = 1; i < selected.length; i++) {
    selected[i].remove();
  }
  inlinePostState.dirty = true;
  scheduleInlineOcrAutosave();
  setStatus(`${selected.length} rânduri unite`);
}

function splitSelectedLines() {
  if (workbenchMode !== 'post' || !inlinePostState) return;
  const root = document.querySelector('#main-preview-result-body .inline-ocr-page');
  if (!root) return;
  const sel = window.getSelection();
  const splitParaText = (text) => text.split(/(?<=[.!?])\s+(?=[A-ZĂÂÎȘȚ0-9(])/);
  const splitDomPara = (p) => {
    const parts = splitParaText((p.innerText || '').trim());
    if (parts.length < 2) return 0;
    for (let i = parts.length - 1; i >= 1; i--) {
      const np = document.createElement('p'); np.dataset.paraId = `edit_${crypto.randomUUID()}`; np.dataset.bbox = p.dataset.bbox || '[]'; np.textContent = parts[i].trim();
      p.parentNode.insertBefore(np, p.nextSibling);
    }
    p.textContent = parts[0].trim();
    return parts.length;
  };
  if (sel.isCollapsed && sel.rangeCount && sel.anchorNode) {
    const p = sel.anchorNode.parentElement?.closest?.('p[data-para-id]');
    if (p) { const n = splitDomPara(p); if (n) { inlinePostState.dirty = true; scheduleInlineOcrAutosave(); setStatus('Paragraf separat in ' + n + ' bucati'); } else setStatus('Nu am gasit puncte de separare'); }
    return;
  }
  const allParas = Array.from(root.querySelectorAll('p[data-para-id]'));
  const selected = allParas.filter(p => sel.containsNode(p, true));
  if (!selected.length) {
    const p = sel.anchorNode?.parentElement?.closest?.('p[data-para-id]');
    if (p) { const n = splitDomPara(p); if (n) { inlinePostState.dirty = true; scheduleInlineOcrAutosave(); setStatus('Paragraf separat in ' + n + ' bucati'); } }
    return;
  }
  let totalNew = 0;
  for (const p of selected) { totalNew += Math.max(0, splitDomPara(p) - 1); }
  if (totalNew > 0) { inlinePostState.dirty = true; scheduleInlineOcrAutosave(); setStatus(selected.length + ' paragrafe separate (' + totalNew + ' noi)'); }
  else setStatus('Nicio separare aplicabila');
}

async function autoMergePage() {
  if (workbenchMode !== 'post' || !inlinePostState) return;
  captureInlineOcrEdits();
  const state = inlinePostState;
  try {
    const rendered = await renderInlinePostPage({ forceReflow: true });
    if (inlinePostState !== state) return;
    if (rendered) {
      state.dirty = true;
      scheduleInlineOcrAutosave();
      setStatus('Reunificare paragrafe la sensibilitate ' + paragraphSensitivity + '%');
    }
  } catch (e) { reportActionError('Reunificare paragrafe', e); }
}

function showContextMenu(x, y, word, suggestions) {
  // Remove any existing menu
  document.querySelectorAll('.spell-context-menu').forEach(m => m.remove());

  const menu = document.createElement('div');
  menu.className = 'spell-context-menu';
  menu.style.left = `${Math.min(x, window.innerWidth - 220)}px`;
  menu.style.top = `${Math.min(y, window.innerHeight - 220)}px`;

  const header = document.createElement('div');
  header.className = 'spell-context-header';
  header.textContent = `"${word}"`;
  menu.appendChild(header);

  if (suggestions.length) {
    for (const sug of suggestions) {
      const item = document.createElement('div');
      item.className = 'spell-context-item';
      item.textContent = sug;
      item.addEventListener('click', () => {
        document.execCommand('insertText', false, sug);
        menu.remove();
        if (inlinePostState) { inlinePostState.dirty = true; scheduleInlineOcrAutosave(); }
      });
      menu.appendChild(item);
    }
  } else {
    const none = document.createElement('div');
    none.className = 'spell-context-item subtle';
    none.textContent = 'nicio sugestie';
    menu.appendChild(none);
  }

  const addBtn = document.createElement('div');
  addBtn.className = 'spell-context-item spell-context-add';
  addBtn.textContent = `+ Adaugă "${word}" în dicționar`;
  addBtn.addEventListener('click', async () => {
    try {
      const result = await api.add_user_dictionary_word(word);
      if (!result?.ok) throw new Error(result?.error || 'Cuvântul nu a fost salvat');
      await refreshUserDictionaryStatus();
      menu.remove();
    } catch (error) { reportActionError('Adăugare în dicționar', error); }
  });
  menu.appendChild(addBtn);

  document.body.appendChild(menu);
  const close = (e) => {
    if (!menu.contains(e.target)) { menu.remove(); document.removeEventListener('click', close); }
  };
  setTimeout(() => document.addEventListener('click', close), 0);
}

function scheduleInlineOcrAutosave() {
  captureInlineOcrEdits();
  clearTimeout(inlineOcrAutoSaveTimer);
  inlineOcrAutoSaveTimer = setTimeout(async () => {
    try {
      await saveInlineOcrEdits({ silent: true });
    } catch (e) {
      // Editările rămân dirty și se reîncearcă la următoarea modificare,
      // dar utilizatorul trebuie să afle că salvarea automată a eșuat.
      if (!inlineOcrAutoSaveErrorShown) {
        inlineOcrAutoSaveErrorShown = true;
        reportActionError('Salvare automată editări OCR', e);
      }
    }
  }, 700);
}

function captureInlineOcrEdits() {
  const state = inlinePostState;
  if (!state?.dirty) return;
  const root = document.querySelector('#main-preview-result-body .inline-ocr-page');
  if (!root || root.__editorState !== state) return;
  const pageIdx = Number(root.dataset.pageIndex);
  const page = state.sidecar.pages[pageIdx];
  if (!page) return;
  const paragraphs = collectEditorParagraphs(root, page.paragraphs || []);
  page.paragraphs = paragraphs;
  page.words = [];
  page.text = paragraphs.map(p => p.text).join('\n\n');
  page.__edited = true;
  state.pendingEdits ||= {};
  state.pendingEdits[Number(page.page || pageIdx + 1)] = paragraphs;
}

async function navigateInlinePostPage(idx) {
  if (!inlinePostState) return;
  captureInlineOcrEdits();
  if (inlinePostState.dirty) void saveInlineOcrEdits({ silent: true });
  inlinePostState.pageIdx = idx;
  await renderInlinePostPage();
}

async function saveInlineOcrEdits({ silent = false } = {}) {
  captureInlineOcrEdits();
  const state = inlinePostState;
  if (!state?.sidecar?.pages?.length) return true;
  const snapshot = JSON.parse(JSON.stringify(state.pendingEdits || {}));
  if (!Object.keys(snapshot).length) return true;
  const payload = Object.entries(snapshot).map(([page, paragraphs]) => ({
    page: Number(page), paragraphs, replace_paragraphs: true,
  }));
  const save = async () => {
    try {
      const res = await api.save_ocr_corrections(state.path, state.destDir || '', payload);
      if (!res?.ok) throw new Error(res?.error || 'Nu am putut salva editările OCR');
      for (const [page, paragraphs] of Object.entries(snapshot)) {
        if (JSON.stringify(state.pendingEdits[page]) === JSON.stringify(paragraphs)) {
          delete state.pendingEdits[page];
        }
      }
      state.dirty = Object.keys(state.pendingEdits).length > 0;
      inlineOcrAutoSaveErrorShown = false;
      if (!silent) setStatus('Editările OCR au fost salvate');
      return true;
    } catch (error) {
      state.dirty = true;
      if (!silent || !inlineOcrAutoSaveErrorShown) {
        inlineOcrAutoSaveErrorShown = true;
        showWarning(`⚠ Salvarea editărilor OCR a eșuat: ${userErrorText(error)}`);
      }
      return false;
    }
  };
  state.saveQueue = (state.saveQueue || Promise.resolve()).then(save, save);
  return state.saveQueue;
}

function getPreviewTargetFile() {
  const selected = scannedFiles.find((f) => f.selected);
  return selected || scannedFiles[0] || null;
}

function userErrorText(error) {
  if (!error) return 'eroare necunoscută';
  if (typeof error === 'string') return error;
  return error.message || error.toString?.() || 'eroare necunoscută';
}

function reportActionError(action, error) {
  const detail = userErrorText(error);
  console.warn(`${action} failed:`, error);
  setStatus(`${action}: ${detail}`);
  showWarning(`⚠ ${action}: ${detail}`);
}

function wireCoreActions() {
  if (coreActionsWired) return;
  coreActionsWired = true;
  $('#btn-add-folder').addEventListener('click', addFolder);
  $('#btn-add-hot-folder').addEventListener('click', addHotFolder);
  $('#btn-add-file').addEventListener('click', addFiles);
  $('#btn-clear-sources').addEventListener('click', clearSourcesAndScanList);
  $('#btn-dest').addEventListener('click', pickDest);
  $('#btn-dest-clear').addEventListener('click', clearDest);
  $('#btn-start').addEventListener('click', toggleProcessing);
}

function applyEngineAvailability(engines, { chooseDefault = false } = {}) {
  if (!engines || typeof engines !== 'object') return;
  const select = $('#engine-select');
  if (!select || !productInfo) return;

  for (const name of productInfo.allowedEngines) {
    const avail = engines[name] === true;
    const opt = document.querySelector(`#engine-select option[value="${name}"]`);
    if (opt) opt.disabled = !avail;
  }

  if (chooseDefault) {
    const prefs = loadPrefs();
    const savedEngine = typeof prefs.engine === 'string' ? prefs.engine : '';
    const savedOpt = savedEngine
      ? document.querySelector(`#engine-select option[value="${savedEngine}"]`)
      : null;
    const currentOpt = select.selectedOptions && select.selectedOptions[0];
    const needsPick = !savedOpt && (!currentOpt || currentOpt.disabled || select.value === 'tesseract');

    if (needsPick) {
      const preferred = [
        'os_native', 'rapidocr', 'tesseract', 'docling',
      ].filter((name) => productInfo.allowedEngines.includes(name));
      const pick = preferred.find((name) => engines[name]);
      if (pick) select.value = pick;
    }
  }

  tesseractAvailable = engines.tesseract !== false;
  updateEngineHint();
  renderInlinePreprocessToolbar();
}

async function refreshStartupChecks() {
  if (!api) return;

  try {
    const engineList = typeof api.list_available_engines_fast === 'function'
      ? api.list_available_engines_fast()
      : api.list_available_engines();
    const engines = await engineList;
    applyEngineAvailability(engines, { chooseDefault: true });
  } catch (e) {
    console.warn('engine startup check failed:', e);
  }

  try {
    if (typeof api.check_tesseract !== 'function') return;
    const tess = await api.check_tesseract();
    tesseractAvailable = !!tess.found;
    if (!tess.found) {
      showWarning('⚠ Tesseract nu a fost găsit. Dacă folosești Tesseract ca motor, instalează-l și adaugă-l în PATH.');
    } else if (!tess.has_ron) {
      showWarning('⚠ Modelul "ron" (română) nu e instalat în Tesseract.\nDescarcă ron.traineddata și pune-l în tessdata/.');
    }
  } catch (e) {
    tesseractAvailable = false;
    reportActionError('Verificare Tesseract', e);
  }
}

async function loadRuntimeInfo() {
  const el = $('#runtime-data-dir');
  if (!el || !api.get_runtime_info) return;
  try {
    const res = await api.get_runtime_info();
    if (res?.ok && res.data_dir) {
      el.textContent = `Date locale: ${res.data_dir}`;
      el.title = res.data_dir;
    }
  } catch (e) {
    console.warn('get_runtime_info failed:', e);
  }
}

async function openRuntimeDataDir() {
  if (!api.open_runtime_data_dir) return;
  try {
    const res = await api.open_runtime_data_dir();
    if (!res || !res.ok) {
      setStatus(res?.error || 'Nu pot deschide folderul de date locale');
      return;
    }
    setStatus(`Date locale: ${res.path}`);
  } catch (e) {
    reportActionError('Deschidere date locale', e);
  }
}

function diagnosticEngineSummary(report) {
  const engines = report?.engines?.available_fast || {};
  return Object.entries(engines)
    .map(([name, ok]) => `${name}:${ok ? 'ok' : 'lipsă'}`)
    .join(', ');
}

function renderDiagnosticsIssues(issues) {
  const container = $('#diagnostics-issues');
  if (!container) return;
  container.textContent = '';
  if (!issues || issues.length === 0) {
    container.hidden = true;
    return;
  }
  container.hidden = false;
  for (const issue of issues) {
    const item = document.createElement('div');
    item.className = `diagnostics-issue ${issue.severity || 'info'}`;

    const title = document.createElement('strong');
    title.textContent = `${issue.component || 'Diagnostic'}: ${issue.title || 'verificare'}`;

    const detail = document.createElement('span');
    detail.textContent = issue.detail || '';

    const action = document.createElement('span');
    action.textContent = issue.action ? `Ce faci: ${issue.action}` : '';

    item.appendChild(title);
    if (detail.textContent) item.appendChild(detail);
    if (action.textContent) item.appendChild(action);
    container.appendChild(item);
  }
}

function preflightIssueMessage(preflight) {
  if (!preflight) return 'Preflight OCR eșuat';
  const raw = preflight.issues || preflight.issue;
  const issue = Array.isArray(raw) ? raw[0] : raw;
  if (!issue) return preflight.error || 'Preflight OCR eșuat';
  return [
    issue.title || preflight?.error || 'Preflight OCR eșuat',
    issue.detail || '',
    issue.action ? `Ce faci: ${issue.action}` : '',
  ].filter(Boolean).join('\n');
}

async function refreshDiagnostics() {
  const statusEl = $('#diagnostics-status');
  const reportEl = $('#diagnostics-report');
  if (!api.get_diagnostics) return null;
  try {
    if (statusEl) statusEl.textContent = 'verific...';
    const res = await api.get_diagnostics();
    if (!res || !res.ok) {
      const message = res?.error || 'diagnostic eșuat';
      if (statusEl) statusEl.textContent = message;
      return null;
    }
    lastDiagnosticsReport = res.diagnostics || {};
    renderDiagnosticsIssues(lastDiagnosticsReport.issues || []);
    if (reportEl) {
      reportEl.hidden = false;
      reportEl.textContent = JSON.stringify(lastDiagnosticsReport, null, 2);
    }
    const tesseract = lastDiagnosticsReport.tesseract || {};
    const tessLabel = tesseract.found
      ? `Tesseract: ${tesseract.languages?.length || 0} limbi`
      : 'Tesseract: lipsă';
    const issueCount = (lastDiagnosticsReport.issues || []).length;
    if (statusEl) statusEl.textContent = `${tessLabel}; ${diagnosticEngineSummary(lastDiagnosticsReport)}; ${issueCount} observații`;
    return lastDiagnosticsReport;
  } catch (e) {
    if (statusEl) statusEl.textContent = `diagnostic eșuat: ${userErrorText(e)}`;
    return null;
  }
}

async function exportDiagnostics() {
  try {
    const report = lastDiagnosticsReport || await refreshDiagnostics();
    if (!report) {
      setStatus('Nu există raport diagnostic de exportat');
      return;
    }
    const path = await api.pick_diagnostics_json_file('batchocr_diagnostic.json');
    if (!path) {
      setStatus('Export diagnostic anulat');
      return;
    }
    const res = await api.export_diagnostics_file(path, report);
    if (!res || !res.ok) {
      setStatus(res?.error || 'Nu am putut exporta diagnosticul');
      return;
    }
    setStatus(`Diagnostic exportat: ${res.path}`);
  } catch (e) {
    reportActionError('Export diagnostic', e);
  }
}

async function init() {
  api = await waitForApi();
  productInfo = normalizeProductInfo(await api.get_product_info());
  applyProductToUI(productInfo);
  wireCoreActions();
  loadRuntimeInfo();
  checkStartupCapabilities();

  // Listener-ul de change pe engine TREBUIE atașat ÎNAINTE de try/catch —
  // altfel deselectarea Hunspell la schimbare de engine nu mai funcționează
  // dacă API-ul list_available_engines eșuează.
  $('#engine-select').addEventListener('change', updateEngineHint);
  updateEngineHint();

  $('#btn-settings-open').addEventListener('click', openSettingsDrawer);
  $('#btn-log-open').addEventListener('click', toggleLogPanel);
  $('#btn-log-close').addEventListener('click', function() { $('#log-panel').style.display = 'none'; });
  $('#btn-log-refresh').addEventListener('click', refreshLogPanel);
  $('#btn-log-folder')?.addEventListener('click', openLogsFolder);
  initLogPanelResize();
  $('#btn-runtime-data-dir-open').addEventListener('click', openRuntimeDataDir);
  $('#btn-diagnostics-refresh').addEventListener('click', refreshDiagnostics);
  $('#btn-diagnostics-export').addEventListener('click', exportDiagnostics);
  $('#btn-compare-engines')?.addEventListener('click', openEngineCompareModal);
  $('#btn-compare-run')?.addEventListener('click', runEngineComparison);
  $('#btn-compare-close')?.addEventListener('click', closeEngineCompareModal);
  $('#compare-modal')?.addEventListener('click', (e) => {
    if (e.target === $('#compare-modal')) closeEngineCompareModal();
  });
  $('#btn-settings-close').addEventListener('click', closeSettingsDrawer);
  $('#settings-backdrop').addEventListener('click', closeSettingsDrawer);
  $('#btn-mode-preprocess').addEventListener('click', renderWorkbenchPreprocess);
  $('#btn-mode-postprocess').addEventListener('click', renderWorkbenchPostprocess);

  // ── Header profile switcher ─────────────────────────────────
  $('#header-profile-select').addEventListener('change', () => {
    const name = $('#header-profile-select').value;
    if (name && profiles[name]) {
      applyProfileSettings(profiles[name]);
      $('#profile-select').value = name;
      setStatus(`Profil încărcat: ${name}`);
    }
  });

  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeEngineCompareModal();
      closeSettingsDrawer();
    }
    if (e.key === 'F4') {
      e.preventDefault();
      jumpToLowConfidenceItem(e.shiftKey ? -1 : 1);
    }
  });
  $('#btn-profile-load').addEventListener('click', loadSelectedProfile);
  $('#btn-profile-add-json').addEventListener('click', importProfileJson);
  $('#layout-template-select')?.addEventListener('change', onLayoutTemplateSelectChange);
  $('#btn-layout-template-import')?.addEventListener('click', importLayoutTemplateJson);
  $('#btn-layout-template-delete')?.addEventListener('click', deleteSelectedLayoutTemplate);
  $('#btn-profile-export-json').addEventListener('click', exportCurrentProfileJson);
  $('#btn-profile-save').addEventListener('click', saveCurrentProfile);
  $('#btn-profile-delete').addEventListener('click', deleteSelectedProfile);
  $('#btn-user-word-add').addEventListener('click', addUserDictionaryWord);
  $('#btn-user-word-remove').addEventListener('click', removeUserDictionaryWord);
  $('#user-word-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') addUserDictionaryWord();
  });
  $('#btn-hot-save')?.addEventListener('click', saveHotFolderConfig);
  $('#btn-hot-now').addEventListener('click', startHotFoldersNow);
  $('#hot-enabled').addEventListener('change', toggleHotFolders);
  $('#btn-history-refresh').addEventListener('click', refreshJobHistoryStatus);
  $('#btn-history-resume').addEventListener('click', resumeActiveJob);
  $('#btn-history-retry-failed').addEventListener('click', retryLastFailedJob);
  $('#btn-history-export-csv').addEventListener('click', () => exportJobHistory('csv'));

  $('#btn-sel-all').addEventListener('click', () => setAllSelected(true));
  $('#btn-sel-none').addEventListener('click', () => setAllSelected(false));
  $('#btn-sel-invert').addEventListener('click', invertSelected);

  $('#btn-toggle-selection').addEventListener('click', toggleScannedCard);

  // Cel puțin un format de export trebuie să rămână bifat.
  ['#fmt-txt', '#fmt-docx', '#fmt-html', '#fmt-md', '#fmt-json', '#fmt-pdf'].forEach((sel) => {
    $(sel)?.addEventListener('change', enforceOneFormat);
  });

  // Arată/ascunde rândul cu nivelul de formatare DOCX când se bifează .docx
  $('#fmt-docx').addEventListener('change', toggleDocxLevelRow);
  toggleDocxLevelRow();
  $('#fmt-pdf').addEventListener('change', togglePdfOptionsRow);
  togglePdfOptionsRow();

  // Arată/ascunde inputurile de procentaj când se bifează Ignoră header/footer
  $('#exclude-hf').addEventListener('change', toggleHFRatios);

  // Aplică setările persistente (după ce toate input-urile există în DOM)
  await loadProfiles();
  await loadLayoutTemplates();
  await initPrefs();  // restore durable prefs from Python side before applying UI
  applyPrefsToUI();
  wirePersistence();

  // Re-toggle după applyPrefsToUI (în caz că excludeHF era salvat True)
  toggleDocxLevelRow();
  togglePdfOptionsRow();
  toggleHFRatios();
  togglePreprocessControls();
  toggleAnonymizeControls();
  updateEngineHint();

  setupDragAndDrop();
  void loadHotFolderConfig();
  void refreshLanguageStatus();
  void refreshUserDictionaryStatus();
  void refreshJobHistoryStatus();
  void refreshStartupChecks();
  startHotFolderPolling();
}

function toggleHFRatios() {
  const wrap = $('#hf-ratios');
  if (wrap) wrap.style.display = $('#exclude-hf').checked ? '' : 'none';
}

function toggleDocxLevelRow() {
  $('#docx-level-row').style.display = $('#fmt-docx').checked ? '' : 'none';
}

function togglePdfOptionsRow() {
  const row = $('#pdf-options-row');
  if (row) row.style.display = $('#fmt-pdf').checked ? '' : 'none';
}

function togglePreprocessControls() {
  const enabled = $('#prep-enabled').checked;
  PREPROCESS_CONTROL_SELECTORS
    .filter((sel) => sel !== '#prep-enabled')
    .forEach((sel) => {
      const el = $(sel);
      if (el) el.disabled = !enabled && !SCANNER_CONTROL_SELECTORS.has(sel);
    });
  const btn = $('#btn-preproc-preview');
  if (btn) btn.disabled = false;
  const pageBtn = $('#btn-page-selection');
  if (pageBtn) pageBtn.disabled = false;
}

function toggleAnonymizeControls() {
  const enabled = $('#anon-enabled').checked;
  ANONYMIZE_CONTROL_SELECTORS
    .filter((sel) => sel !== '#anon-enabled')
    .forEach((sel) => {
      const el = $(sel);
      if (el) el.disabled = !enabled;
    });
}

function getSelectedFormatsFromUI() {
  const formats = [];
  if ($('#fmt-txt').checked) formats.push('txt');
  if ($('#fmt-docx').checked) formats.push('docx');
  if ($('#fmt-html')?.checked) formats.push('html');
  if ($('#fmt-md')?.checked) formats.push('md');
  if ($('#fmt-json')?.checked) formats.push('json');
  if ($('#fmt-pdf').checked) formats.push('pdf');
  return formats;
}

function saveFormatPrefs() {
  savePrefs({
    fmtTxt: $('#fmt-txt').checked,
    fmtDocx: $('#fmt-docx').checked,
    fmtHtml: !!$('#fmt-html')?.checked,
    fmtMd: !!$('#fmt-md')?.checked,
    fmtJson: !!$('#fmt-json')?.checked,
    fmtPdf: $('#fmt-pdf').checked,
    formats: getSelectedFormatsFromUI(),
  });
}

function getPreprocessOptionsFromUI() {
  var denoiseH = parseInt(($('#prep-denoise-h')||{}).value, 10) || 5;
  var claheClip = parseFloat(($('#prep-clahe-clip')||{}).value) || 2.0;
  var sharpenStr = parseFloat(($('#prep-sharpen-strength')||{}).value) || 1.0;
  const parsedC = parseInt($('#prep-adaptive-c').value, 10);
  const adaptiveC = clamp(Number.isFinite(parsedC) ? parsedC : 15, -20, 30);
  return {
    enabled: $('#prep-enabled').checked,
    autoRotate: $('#prep-autorotate').checked, auto_rotate: $('#prep-autorotate').checked,
    autoCrop: !!$('#prep-autocrop')?.checked, auto_crop: !!$('#prep-autocrop')?.checked,
    removePunchHoles: !!$('#prep-punch-holes')?.checked, remove_punch_holes: !!$('#prep-punch-holes')?.checked,
    deskew: $('#prep-deskew').checked,
    denoise: $('#prep-denoise').checked,
    denoiseLevel: denoiseH, denoise_level: denoiseH,
    denoiseMethod: ($('#prep-denoise-method')||{}).value || 'auto',
    denoise_method: ($('#prep-denoise-method')||{}).value || 'auto',
    binarize: $('#prep-binarize').checked,
    binarizeMethod: $('#prep-binarize-method').value, binarize_method: $('#prep-binarize-method').value,
    adaptiveBlockSize: Math.max(15, Math.min(99, parseInt($('#prep-adaptive-block').value, 10) || 31)) | 1,
    adaptive_block_size: Math.max(15, Math.min(99, parseInt($('#prep-adaptive-block').value, 10) || 31)) | 1,
    adaptiveC, adaptive_c: adaptiveC,
    clahe: ($('#prep-clahe')||{}).checked || false,
    claheClipLimit: claheClip, clahe_clip_limit: claheClip,
    sharpen: ($('#prep-sharpen')||{}).checked || false,
    sharpenStrength: sharpenStr, sharpen_strength: sharpenStr,
    illum_norm: ($('#prep-illum-norm')||{}).checked || false,
    illumNorm: ($('#prep-illum-norm')||{}).checked || false,
    morph_open: ($('#prep-morph-open')||{}).checked || false,
    morphOpen: ($('#prep-morph-open')||{}).checked || false,
    morph_open_kernel: parseInt(($('#prep-morph-open-kernel')||{}).value, 10) || 2,
    morphOpenKernel: parseInt(($('#prep-morph-open-kernel')||{}).value, 10) || 2,
    morph_repair: ($('#prep-morph-repair')||{}).checked || false,
    morphRepair: ($('#prep-morph-repair')||{}).checked || false,
    morph_repair_kernel: parseInt(($('#prep-morph-repair-kernel')||{}).value, 10) || 2,
    morphRepairKernel: parseInt(($('#prep-morph-repair-kernel')||{}).value, 10) || 2,
    upscale: ($('#prep-upscale')||{}).checked ? 2.0 : 1.0,
    detect_tables: ($('#prep-table-detect')||{}).checked || false,
    tableDetect: ($('#prep-table-detect')||{}).checked || false,
    detect_figures: ($('#prep-figure-detect')||{}).checked || false,
    figureDetect: ($('#prep-figure-detect')||{}).checked || false,
    detect_stamps: ($('#prep-stamp-detect')||{}).checked || false,
    stampDetect: ($('#prep-stamp-detect')||{}).checked || false,
    remove_stamps: ($('#prep-remove-stamps')||{}).checked || false,
    removeStamps: ($('#prep-remove-stamps')||{}).checked || false,
    skipBlankPages: $('#prep-skipblank').checked, skip_blank_pages: $('#prep-skipblank').checked,
    duplexRotate: $('#prep-duplex-rotate').value, duplex_rotate: $('#prep-duplex-rotate').value,
    splitOnBlankPages: $('#prep-splitblank').checked, split_on_blank_pages: $('#prep-splitblank').checked,
    splitRanges: ($('#prep-split-ranges').value || '').trim(),
    split_ranges: ($('#prep-split-ranges').value || '').trim(),
    dpi: Math.max(120, Math.min(600, parseInt($('#prep-dpi').value, 10) || 300)),
  };
}

function getAnonymizeOptionsFromUI() {
  return {
    enabled: $('#anon-enabled').checked,
    name: $('#anon-name').checked,
    nameMode: $('#anon-name-mode')?.value || 'hybrid',
    name_mode: $('#anon-name-mode')?.value || 'hybrid',
    cnp: $('#anon-cnp').checked,
    address: $('#anon-address').checked,
    phone: $('#anon-phone').checked,
    email: $('#anon-email').checked,
    idSeries: $('#anon-id-series').checked,
    id_series: $('#anon-id-series').checked,
  };
}

function applyAnonymizeToUI(options) {
  const p = options || {};
  if (typeof p.enabled === 'boolean') $('#anon-enabled').checked = p.enabled;
  if (typeof p.name === 'boolean') $('#anon-name').checked = p.name;
  if (typeof p.nameMode === 'string' && $('#anon-name-mode')) $('#anon-name-mode').value = ['rules', 'hybrid'].includes(p.nameMode) ? p.nameMode : 'hybrid';
  else if (typeof p.name_mode === 'string' && $('#anon-name-mode')) $('#anon-name-mode').value = ['rules', 'hybrid'].includes(p.name_mode) ? p.name_mode : 'hybrid';
  if (typeof p.cnp === 'boolean') $('#anon-cnp').checked = p.cnp;
  if (typeof p.address === 'boolean') $('#anon-address').checked = p.address;
  if (typeof p.phone === 'boolean') $('#anon-phone').checked = p.phone;
  if (typeof p.email === 'boolean') $('#anon-email').checked = p.email;
  if (typeof p.idSeries === 'boolean') $('#anon-id-series').checked = p.idSeries;
  else if (typeof p.id_series === 'boolean') $('#anon-id-series').checked = p.id_series;
  toggleAnonymizeControls();
}

async function openPreprocessPreview() {
  const file = getPreviewTargetFile();
  if (!file) {
    setStatus('Adaugă și scanează un fișier înainte de editarea preprocesării');
    return;
  }
  selectWorkbenchFile({ path: file.path, name: file.name || file.rel || file.path, status: 'pending' });
  await renderWorkbenchPreprocess();
}

function openPageSelectionPreview() {
  const file = getPreviewTargetFile();
  if (!file) {
    setStatus('Adaugă și scanează un fișier înainte de selecția paginilor');
    return;
  }
  openPreviewWindow({
    mode: 'pre-ocr',
    path: file.path,
    name: file.name || file.rel || file.path,
    kind: file.kind || (/\.pdf$/i.test(file.path) ? 'pdf' : 'image'),
  });
}

function scheduleLivePreprocessPreview() {
  clearTimeout(livePreprocessTimer);
  livePreprocessTimer = setTimeout(async () => {
    persistActivePreprocessRegions();
    if (workbenchMode === 'preprocess') {
      await renderWorkbenchPreprocess();
    }
    if (!api || typeof api.update_preprocess_preview !== 'function') return;
    try {
      await api.update_preprocess_preview(getPreprocessOptionsFromUI());
    } catch (e) {
      console.warn('update_preprocess_preview failed:', e);
    }
  }, 250);
}

function applyPreprocessToUI(preprocess) {
  const p = preprocess || {};
  if (typeof p.enabled === 'boolean') $('#prep-enabled').checked = p.enabled;
  if (typeof p.autoRotate === 'boolean') $('#prep-autorotate').checked = p.autoRotate;
  else if (typeof p.auto_rotate === 'boolean') $('#prep-autorotate').checked = p.auto_rotate;
  if (typeof p.autoCrop === 'boolean' && $('#prep-autocrop')) $('#prep-autocrop').checked = p.autoCrop;
  else if (typeof p.auto_crop === 'boolean' && $('#prep-autocrop')) $('#prep-autocrop').checked = p.auto_crop;
  if (typeof p.removePunchHoles === 'boolean' && $('#prep-punch-holes')) $('#prep-punch-holes').checked = p.removePunchHoles;
  else if (typeof p.remove_punch_holes === 'boolean' && $('#prep-punch-holes')) $('#prep-punch-holes').checked = p.remove_punch_holes;
  if (typeof p.deskew === 'boolean') $('#prep-deskew').checked = p.deskew;
  if (typeof p.denoise === 'boolean') $('#prep-denoise').checked = p.denoise;
  var dl = p.denoiseLevel != null ? p.denoiseLevel : p.denoise_level;
  if (dl != null) { var h = _parseDenoiseH(dl); $('#prep-denoise-h').value = h; $('#prep-denoise-h-num').value = h; }
  var dm = p.denoiseMethod || p.denoise_method;
  if (['auto','median','bilateral','nlm'].indexOf(dm) >= 0) $('#prep-denoise-method').value = dm;
  if (typeof p.binarize === 'boolean') $('#prep-binarize').checked = p.binarize;
  var bm = p.binarizeMethod || p.binarize_method;
  if (['adaptive','otsu','global'].indexOf(bm) >= 0) $('#prep-binarize-method').value = bm;
  if (typeof p.adaptiveBlockSize === 'number') $('#prep-adaptive-block').value = Math.max(15, Math.min(99, p.adaptiveBlockSize)) | 1;
  else if (typeof p.adaptive_block_size === 'number') $('#prep-adaptive-block').value = Math.max(15, Math.min(99, p.adaptive_block_size)) | 1;
  if (typeof p.adaptiveC === 'number') $('#prep-adaptive-c').value = Math.max(-20, Math.min(30, p.adaptiveC));
  else if (typeof p.adaptive_c === 'number') $('#prep-adaptive-c').value = Math.max(-20, Math.min(30, p.adaptive_c));
  if (typeof p.clahe === 'boolean') $('#prep-clahe').checked = p.clahe;
  var cc = p.claheClipLimit != null ? p.claheClipLimit : p.clahe_clip_limit;
  if (typeof cc === 'number') { var cc2 = Math.max(0.5, Math.min(5.0, cc)); $('#prep-clahe-clip').value = cc2; $('#prep-clahe-clip-num').value = cc2; }
  if (typeof p.sharpen === 'boolean') $('#prep-sharpen').checked = p.sharpen;
  var ss = p.sharpenStrength != null ? p.sharpenStrength : p.sharpen_strength;
  if (typeof ss === 'number') { var ss2 = Math.max(0.1, Math.min(3.0, ss)); $('#prep-sharpen-strength').value = ss2; $('#prep-sharpen-strength-num').value = ss2; }
  if (typeof p.illum_norm === 'boolean' || typeof p.illumNorm === 'boolean') { if ($('#prep-illum-norm')) $('#prep-illum-norm').checked = !!(p.illum_norm != null ? p.illum_norm : p.illumNorm); }
  if (typeof p.morph_open === 'boolean' || typeof p.morphOpen === 'boolean') { if ($('#prep-morph-open')) $('#prep-morph-open').checked = !!(p.morph_open != null ? p.morph_open : p.morphOpen); }
  var mok = p.morph_open_kernel != null ? p.morph_open_kernel : p.morphOpenKernel;
  if (typeof mok === 'number' && $('#prep-morph-open-kernel')) $('#prep-morph-open-kernel').value = Math.max(2, Math.min(5, mok));
  if (typeof p.morph_repair === 'boolean' || typeof p.morphRepair === 'boolean') { if ($('#prep-morph-repair')) $('#prep-morph-repair').checked = !!(p.morph_repair != null ? p.morph_repair : p.morphRepair); }
  var mrk = p.morph_repair_kernel != null ? p.morph_repair_kernel : p.morphRepairKernel;
  if (typeof mrk === 'number' && $('#prep-morph-repair-kernel')) $('#prep-morph-repair-kernel').value = Math.max(2, Math.min(3, mrk));
  var us = p.upscale != null ? p.upscale : 1.0;
  if ($('#prep-upscale')) $('#prep-upscale').checked = (parseFloat(us) >= 2.0);
  if (typeof p.detect_tables === 'boolean' || typeof p.tableDetect === 'boolean') { if ($('#prep-table-detect')) $('#prep-table-detect').checked = !!(p.detect_tables != null ? p.detect_tables : p.tableDetect); }
  if (typeof p.detect_figures === 'boolean' || typeof p.figureDetect === 'boolean') { if ($('#prep-figure-detect')) $('#prep-figure-detect').checked = !!(p.detect_figures != null ? p.detect_figures : p.figureDetect); }
  if (typeof p.detect_stamps === 'boolean' || typeof p.stampDetect === 'boolean') { if ($('#prep-stamp-detect')) $('#prep-stamp-detect').checked = !!(p.detect_stamps != null ? p.detect_stamps : p.stampDetect); }
  if (typeof p.remove_stamps === 'boolean' || typeof p.removeStamps === 'boolean') { if ($('#prep-remove-stamps')) $('#prep-remove-stamps').checked = !!(p.remove_stamps != null ? p.remove_stamps : p.removeStamps); }
  if (typeof p.skipBlankPages === 'boolean') $('#prep-skipblank').checked = p.skipBlankPages;
  else if (typeof p.skip_blank_pages === 'boolean') $('#prep-skipblank').checked = p.skip_blank_pages;
  const duplex = p.duplexRotate || p.duplex_rotate;
  if (['none', 'even180', 'odd180'].includes(duplex)) $('#prep-duplex-rotate').value = duplex;
  if (typeof p.splitOnBlankPages === 'boolean') $('#prep-splitblank').checked = p.splitOnBlankPages;
  else if (typeof p.split_on_blank_pages === 'boolean') $('#prep-splitblank').checked = p.split_on_blank_pages;
  if (typeof p.splitRanges === 'string') $('#prep-split-ranges').value = p.splitRanges;
  else if (typeof p.split_ranges === 'string') $('#prep-split-ranges').value = p.split_ranges;
  if (typeof p.dpi === 'number') $('#prep-dpi').value = Math.max(120, Math.min(600, p.dpi));
}

function applyFormatsToUI(formats) {
  const set = new Set(Array.isArray(formats) && formats.length ? formats : ['txt']);
  $('#fmt-txt').checked = set.has('txt');
  $('#fmt-docx').checked = set.has('docx');
  if ($('#fmt-html')) $('#fmt-html').checked = set.has('html');
  if ($('#fmt-md')) $('#fmt-md').checked = set.has('md');
  if ($('#fmt-json')) $('#fmt-json').checked = set.has('json');
  $('#fmt-pdf').checked = set.has('pdf');
  if (!$('#fmt-txt').checked && !$('#fmt-docx').checked && !$('#fmt-html')?.checked && !$('#fmt-md')?.checked && !$('#fmt-json')?.checked && !$('#fmt-pdf').checked) {
    $('#fmt-txt').checked = true;
  }
  selectedOutputFormats = getSelectedFormatsFromUI();
  toggleDocxLevelRow();
  togglePdfOptionsRow();
}

function getOcrLanguagesFromUI() {
  const custom = ($('#language-custom-input')?.value || '').trim();
  return custom || ($('#language-select')?.value || 'ron+eng');
}

function selectedLanguageCodes() {
  const raw = getOcrLanguagesFromUI();
  return raw
    .replace(/[,;\s]+/g, '+')
    .split('+')
    .map(code => code.trim().toLowerCase())
    .filter(Boolean);
}

function invalidLanguageCodes() {
  return selectedLanguageCodes().filter(code => !LANGUAGE_CODE_RE.test(code));
}

async function refreshLanguageStatus() {
  const el = $('#language-status');
  if (!el || !api) return;
  const invalid = invalidLanguageCodes();
  if (invalid.length) {
    el.textContent = `coduri invalide: ${invalid.join('+')}`;
    return;
  }
  try {
    const installed = await api.list_tesseract_languages();
    if (!Array.isArray(installed) || installed.length === 0) {
      el.textContent = '';
      return;
    }
    const missing = selectedLanguageCodes().filter(code => !installed.includes(code));
    el.textContent = missing.length
      ? `lipsesc în Tesseract: ${missing.join('+')}`
      : `instalate: ${selectedLanguageCodes().join('+')}`;
  } catch (e) {
    console.warn('list_tesseract_languages failed:', e);
    el.textContent = '';
  }
}

async function ensureSelectedLanguageData() {
  const el = $('#language-status');
  const selected = selectedLanguageCodes();
  if (!el || !api) return;
  const invalid = invalidLanguageCodes();
  if (invalid.length) {
    el.textContent = `coduri invalide: ${invalid.join('+')}`;
    return;
  }
  try {
    const installed = await api.list_tesseract_languages();
    const missing = selected.filter(code => !Array.isArray(installed) || !installed.includes(code));
    if (missing.length === 0) {
      el.textContent = `instalate: ${selected.join('+')}`;
      return;
    }
    el.textContent = `descarc: ${missing.join('+')}`;
    const res = await api.ensure_tesseract_languages(selected);
    if (res?.ok) {
      const downloaded = Array.isArray(res.downloaded) && res.downloaded.length
        ? ` · descărcate: ${res.downloaded.join('+')}`
        : '';
      el.textContent = `instalate: ${selected.join('+')}${downloaded}`;
    } else {
      el.textContent = `lipsesc: ${missing.join('+')} · ${res?.error || 'descărcare eșuată'}`;
    }
  } catch (e) {
    console.warn('ensure_tesseract_languages failed:', e);
    refreshLanguageStatus();
  }
}

async function refreshUserDictionaryStatus() {
  const el = $('#user-dict-words');
  if (!el || !api) return;
  try {
    const res = await api.list_user_dictionary_words();
    const words = res && res.ok && Array.isArray(res.words) ? res.words : [];
    el.textContent = '';
    for (const w of words.slice(0, 50)) {
      const tag = document.createElement('span');
      tag.className = 'user-dict-word-tag';
      tag.textContent = w;
      tag.title = `Cuvânt acceptat: ${w}`;
      el.appendChild(tag);
    }
    if (words.length > 50) {
      const more = document.createElement('span');
      more.className = 'subtle';
      more.textContent = `+${words.length - 50}…`;
      el.appendChild(more);
    }
  } catch (e) {
    console.warn('list_user_dictionary_words failed:', e);
    el.textContent = '';
  }
}

async function addUserDictionaryWord() {
  const input = $('#user-word-input');
  const word = (input.value || '').trim();
  if (!word) return;
  const res = await api.add_user_dictionary_word(word);
  if (!res || !res.ok) {
    setStatus(`Eroare dicționar: ${res?.error || 'invalid'}`);
    return;
  }
  input.value = '';
  await refreshUserDictionaryStatus();
}

async function removeUserDictionaryWord() {
  const input = $('#user-word-input');
  const word = (input.value || '').trim();
  if (!word) return;
  const res = await api.remove_user_dictionary_word(word);
  if (!res || !res.ok) {
    setStatus(`Eroare dicționar: ${res?.error || 'invalid'}`);
    return;
  }
  input.value = '';
  await refreshUserDictionaryStatus();
}

function currentProfileSettings({ includeSecrets = false } = {}) {
  const hfSettings = getHeaderFooterSettingsFromUI();
  const settings = {
    engine: $('#engine-select').value,
    doclingOcrBackend: $('#docling-ocr-backend')?.value || 'auto',
    ocrLanguages: getOcrLanguagesFromUI(),
    ocrLanguagesCustom: ($('#language-custom-input')?.value || '').trim(),
    inputKind: $('#input-kind-select').value,
    scanAddPolicy: getScanAddPolicy(),
    formats: getSelectedFormatsFromUI(),
    docxLevel: getDocxLevel(),
    spell: $('#spell-check').checked,
    restoreDiacritics: !!$('#restore-diacritics')?.checked,
    joinHyphenatedLineBreaks: $('#join-hyphenated-lines')?.checked !== false,
    excludeHF: hfSettings.excludeHF,
    removeDetectedHF: hfSettings.removeDetectedHF,
    headerPct: hfSettings.headerPct,
    footerPct: hfSettings.footerPct,
    hfHeaderFirstOnly: hfSettings.hfHeaderFirstOnly,
    hfFooterFirstOnly: hfSettings.hfFooterFirstOnly,
    overwrite: $('#overwrite').checked,
    pdfMode: $('#pdf-mode-select').value,
    pdfTextPolicy: $('#pdf-text-policy-select').value,
    pdfOptimize: $('#pdf-optimize-select').value,
    layoutTemplateId: selectedLayoutTemplateId || '',
    preprocess: getPreprocessOptionsFromUI(),
    anonymize: getAnonymizeOptionsFromUI(),
  };
  return includeSecrets ? settings : stripSensitiveSettings(settings);
}

function cloneSettingsObject(settings) {
  try {
    return JSON.parse(JSON.stringify(settings || {}));
  } catch {
    return { ...(settings || {}) };
  }
}

function ensureJobSettingsDraft() {
  if (!jobSettingsDraft) {
    jobSettingsDraft = cloneSettingsObject(currentProfileSettings({ includeSecrets: true }));
  }
  return jobSettingsDraft;
}

function saveJobDraftFromUI() {
  const previousDraft = jobSettingsDraft ? cloneSettingsObject(jobSettingsDraft) : null;
  jobSettingsDraft = cloneSettingsObject(currentProfileSettings({ includeSecrets: true }));
  if (previousDraft) {
    JOB_DRAFT_ONLY_SETTING_KEYS.forEach((key) => {
      if (Object.prototype.hasOwnProperty.call(previousDraft, key)) {
        jobSettingsDraft[key] = previousDraft[key];
      }
    });
  }
  return jobSettingsDraft;
}

function withoutPreferencePersistence(fn) {
  suppressPreferencePersistence = true;
  try {
    return fn();
  } finally {
    suppressPreferencePersistence = false;
  }
}

function applyProfileSettings(settings) {
  if (!settings || typeof settings !== 'object') return;
  // A profile replaces processing options. Older, sparse profiles must not
  // inherit destructive filters or exclusions from the previously used one.
  // Apply defaults separately so imported snake_case keys can override them.
  applyPreprocessToUI({
    enabled:true, autoRotate:true, autoCrop:false, removePunchHoles:false,
    deskew:true, denoise:true, denoiseLevel:5, denoiseMethod:'auto',
    binarize:true, binarizeMethod:'adaptive', adaptiveBlockSize:31, adaptiveC:15,
    clahe:false, claheClipLimit:2, sharpen:false, sharpenStrength:1,
    illumNorm:false, morphOpen:false, morphOpenKernel:2,
    morphRepair:false, morphRepairKernel:2, upscale:1,
    tableDetect:false, figureDetect:false, stampDetect:false, removeStamps:false,
    skipBlankPages:false, duplexRotate:'none', splitOnBlankPages:false,
    splitRanges:'', dpi:300,
  });
  applyAnonymizeToUI({enabled:false,name:true,nameMode:'hybrid',cnp:true,address:true,phone:true,email:true,idSeries:true});
  settings = {
    inputKind:'both', scanAddPolicy:'rescan', ocrLanguages:'ron+eng',
    doclingOcrBackend:'auto', formats:['txt'], docxLevel:0, spell:true,
    restoreDiacritics:false, joinHyphenatedLineBreaks:true, excludeHF:false,
    removeDetectedHF:false, headerPct:4, footerPct:4,
    hfHeaderFirstOnly:false, hfFooterFirstOnly:false, overwrite:true,
    pdfMode:'searchable', pdfTextPolicy:'ocr', pdfOptimize:'standard',
    layoutTemplateId:'', ...settings,
  };
  jobSettingsDraft = null;
  if (settings.engine) {
    const opt = document.querySelector(`#engine-select option[value="${settings.engine}"]`);
    if (opt && !opt.disabled) $('#engine-select').value = settings.engine;
    updateEngineHint();
  }
  if (settings.inputKind && ['both', 'pdf', 'image'].includes(settings.inputKind)) {
    $('#input-kind-select').value = settings.inputKind;
  }
  if (settings.scanAddPolicy && ['rescan', 'replace'].includes(settings.scanAddPolicy) && $('#scan-add-policy')) {
    $('#scan-add-policy').value = settings.scanAddPolicy;
  }
  if (settings.ocrLanguages) {
    const opt = document.querySelector(`#language-select option[value="${settings.ocrLanguages}"]`);
    if (opt) {
      $('#language-select').value = settings.ocrLanguages;
      if ($('#language-custom-input')) $('#language-custom-input').value = '';
    } else if ($('#language-custom-input')) {
      $('#language-custom-input').value = settings.ocrLanguages;
    }
  }
  if (typeof settings.ocrLanguagesCustom === 'string' && $('#language-custom-input')) {
    $('#language-custom-input').value = settings.ocrLanguagesCustom;
  }
  applyFormatsToUI(settings.formats);
  if (typeof settings.docxLevel === 'number') {
    const radio = document.querySelector(`input[name="docx-level"][value="${settings.docxLevel}"]`);
    if (radio) radio.checked = true;
  }
  if (typeof settings.spell === 'boolean') $('#spell-check').checked = settings.spell;
  if (typeof settings.restoreDiacritics === 'boolean' && $('#restore-diacritics')) {
    $('#restore-diacritics').checked = settings.restoreDiacritics;
  } else if ($('#restore-diacritics')) {
    $('#restore-diacritics').checked = false;
  }
  if (typeof settings.joinHyphenatedLineBreaks === 'boolean' && $('#join-hyphenated-lines')) {
    $('#join-hyphenated-lines').checked = settings.joinHyphenatedLineBreaks;
  }
  if (typeof settings.excludeHF === 'boolean') $('#exclude-hf').checked = settings.excludeHF;
  if (typeof settings.removeDetectedHF === 'boolean' && $('#remove-detected-hf')) $('#remove-detected-hf').checked = settings.removeDetectedHF;
  if (typeof settings.headerPct === 'number') $('#header-pct').value = settings.headerPct;
  if (typeof settings.footerPct === 'number') $('#footer-pct').value = settings.footerPct;
  if (typeof settings.hfHeaderFirstOnly === 'boolean' && $('#hf-header-first-only')) $('#hf-header-first-only').checked = settings.hfHeaderFirstOnly;
  if (typeof settings.hfFooterFirstOnly === 'boolean' && $('#hf-footer-first-only')) $('#hf-footer-first-only').checked = settings.hfFooterFirstOnly;
  if (typeof settings.overwrite === 'boolean') $('#overwrite').checked = settings.overwrite;
  if (settings.pdfMode) $('#pdf-mode-select').value = settings.pdfMode;
  if (settings.pdfTextPolicy) $('#pdf-text-policy-select').value = settings.pdfTextPolicy;
  if (settings.pdfOptimize) $('#pdf-optimize-select').value = settings.pdfOptimize;
  selectedLayoutTemplateId = settings.layoutTemplateId || '';
  updateLayoutTemplateStatus();
  if (settings.doclingOcrBackend && $('#docling-ocr-backend')) {
    $('#docling-ocr-backend').value = settings.doclingOcrBackend;
  }
  if (settings.preprocess) applyPreprocessToUI(settings.preprocess);
  if (settings.anonymize) applyAnonymizeToUI(settings.anonymize);
  updateEngineHint();
  toggleHFRatios();
  togglePreprocessControls();
  toggleAnonymizeControls();
  refreshLanguageStatus();
  savePrefs(currentProfileSettings());
  if (sourceDirs.length > 0) {
    rescan();
  } else {
    updateCanStart();
  }
}

function updateLayoutTemplateStatus() {
  const el = $('#layout-template-status');
  if (el) {
    if (!selectedLayoutTemplateId) {
      el.textContent = '';
    } else if (layoutTemplates[selectedLayoutTemplateId]) {
      const name = layoutTemplates[selectedLayoutTemplateId].name || selectedLayoutTemplateId;
      el.textContent = `layout: ${name}`;
    } else {
      el.textContent = `layout: ${selectedLayoutTemplateId} (negăsit — reimportă șablonul)`;
    }
  }
  const sel = $('#layout-template-select');
  if (sel && sel.value !== selectedLayoutTemplateId) {
    sel.value = selectedLayoutTemplateId;
    // selectedLayoutTemplateId poate referi un șablon șters/încă neîncărcat;
    // selectul cade atunci pe placeholder fără să pierdem id-ul memorat.
    if (sel.value !== selectedLayoutTemplateId) sel.value = '';
  }
}

function renderLayoutTemplateSelect() {
  const sel = $('#layout-template-select');
  if (!sel) return;
  sel.textContent = '';
  const placeholder = document.createElement('option');
  placeholder.value = '';
  placeholder.textContent = '(fără șablon)';
  sel.appendChild(placeholder);
  const ids = Object.keys(layoutTemplates).sort((a, b) => a.localeCompare(b, 'ro'));
  for (const id of ids) {
    const opt = document.createElement('option');
    opt.value = id;
    const name = layoutTemplates[id]?.name || id;
    opt.textContent = name === id ? id : `${name} (${id})`;
    sel.appendChild(opt);
  }
  updateLayoutTemplateStatus();
}

async function loadLayoutTemplates() {
  try {
    if (!api.list_layout_templates) return;
    const res = await api.list_layout_templates();
    layoutTemplates = (res?.ok && res.templates && typeof res.templates === 'object') ? res.templates : {};
  } catch (e) {
    console.warn('list_layout_templates failed:', e);
    layoutTemplates = {};
  }
  renderLayoutTemplateSelect();
}

function onLayoutTemplateSelectChange() {
  selectedLayoutTemplateId = $('#layout-template-select').value || '';
  savePrefs({ layoutTemplateId: selectedLayoutTemplateId });
  updateLayoutTemplateStatus();
  setStatus(selectedLayoutTemplateId
    ? `Șablon layout selectat: ${layoutTemplates[selectedLayoutTemplateId]?.name || selectedLayoutTemplateId}`
    : 'Șablon layout dezactivat');
}

async function importLayoutTemplateJson() {
  try {
    const path = await api.pick_layout_template_file('Importă șablon layout JSON');
    if (!path) {
      setStatus('Nu s-a selectat șablon layout');
      return;
    }
    const res = await api.import_layout_template(path);
    if (!res?.ok) {
      setStatus(res?.error || 'Nu am putut importa șablonul layout');
      return;
    }
    selectedLayoutTemplateId = res.template_id || '';
    await loadLayoutTemplates();
    // Importul creează și un profil asociat — reîmprospătăm lista.
    await loadProfiles();
    savePrefs({ layoutTemplateId: selectedLayoutTemplateId });
    setStatus(`Șablon layout importat: ${res.template_id}` +
      (res.profile_name ? ` (profil: ${res.profile_name})` : ''));
  } catch (e) {
    reportActionError('Import șablon layout', e);
  }
}

async function deleteSelectedLayoutTemplate() {
  const id = $('#layout-template-select').value || '';
  if (!id) {
    setStatus('Alege un șablon layout de șters');
    return;
  }
  try {
    const res = await api.delete_layout_template(id);
    if (!res?.ok) {
      setStatus(res?.error || 'Nu am putut șterge șablonul layout');
      return;
    }
    if (selectedLayoutTemplateId === id) {
      selectedLayoutTemplateId = '';
      savePrefs({ layoutTemplateId: '' });
    }
    await loadLayoutTemplates();
    setStatus(`Șablon layout șters: ${id}`);
  } catch (e) {
    reportActionError('Ștergere șablon layout', e);
  }
}

function renderProfileSelect() {
  for (const selId of ['#profile-select', '#header-profile-select']) {
    const sel = $(selId);
    if (!sel) continue;
    sel.textContent = '';
    const placeholder = document.createElement('option');
    placeholder.value = '';
    placeholder.textContent = PROFILE_PLACEHOLDER;
    sel.appendChild(placeholder);
    for (const name of Object.keys(profiles).sort((a, b) => a.localeCompare(b, 'ro'))) {
      const opt = document.createElement('option');
      opt.value = name;
      opt.textContent = name;
      sel.appendChild(opt);
    }
  }
}

async function loadProfiles() {
  try {
    profiles = await api.list_profiles();
  } catch (e) {
    console.warn('list_profiles failed:', e);
    profiles = {};
  }
  renderProfileSelect();
}

function loadSelectedProfile() {
  const name = $('#profile-select').value;
  if (!name) {
    setStatus('Alege un profil de încărcat');
    return;
  }
  if (!profiles[name]) {
    setStatus('Profilul selectat nu există');
    return;
  }
  applyProfileSettings(profiles[name]);
  $('#header-profile-select').value = name;
  setStatus(`Profil încărcat: ${name}`);
}

async function importProfileJson() {
  try {
    const path = await api.pick_profile_json_file('Adaugă profil JSON');
    if (!path) {
      setStatus('Nu s-a selectat profil JSON');
      return;
    }
    const res = await api.import_profile_file(path);
    if (!res || !res.ok) {
      setStatus(res?.error || 'Nu am putut importa profilul JSON');
      return;
    }
    profiles = res.profiles || {};
    for (const normalization of (res.normalizations || [])) {
      showWarning(`⚠ ${normalization}`);
    }
    renderProfileSelect();
    if (res.template_id) {
      selectedLayoutTemplateId = res.template_id;
      await loadLayoutTemplates();
    }
    if (res.profile_name && profiles[res.profile_name]) {
      $('#profile-select').value = res.profile_name;
      $('#header-profile-select').value = res.profile_name;
      applyProfileSettings(profiles[res.profile_name]);
    } else {
      updateLayoutTemplateStatus();
      savePrefs(currentProfileSettings());
    }
    setStatus(`Profil adăugat: ${res.profile_name || selectedLayoutTemplateId}`);
  } catch (e) {
    reportActionError('Import profil JSON', e);
  }
}

function profileJsonFilename(name) {
  return `${String(name || 'profil_batchocr')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^a-z0-9._-]+/gi, '_')
    .replace(/^_+|_+$/g, '') || 'profil_batchocr'}.json`;
}

async function exportCurrentProfileJson() {
  try {
    if (!api.pick_export_profile_json_file || !api.export_profile_file) {
      setStatus('Exportul de profil JSON nu este disponibil în această versiune');
      return;
    }
    const current = $('#profile-select').value || '';
    const name = (window.prompt('Nume profil exportat', current || 'Profil BatchOCR') || '').trim();
    if (!name) {
      setStatus('Export profil anulat');
      return;
    }
    const path = await api.pick_export_profile_json_file(profileJsonFilename(name));
    if (!path) {
      setStatus('Export profil anulat');
      return;
    }
    const res = await api.export_profile_file(path, name, currentProfileSettings());
    if (!res || !res.ok) {
      setStatus(res?.error || 'Nu am putut exporta profilul JSON');
      return;
    }
    setStatus(`Profil exportat: ${res.profile_name || name}`);
  } catch (e) {
    reportActionError('Export profil JSON', e);
  }
}

async function saveCurrentProfile() {
  const current = $('#profile-select').value;
  const name = window.prompt('Nume profil', current || '');
  if (!name || !name.trim()) return;
  const res = await api.save_profile(name.trim(), currentProfileSettings());
  if (!res || !res.ok) {
    showWarning(`Nu am putut salva profilul: ${res?.error || 'eroare necunoscută'}`);
    return;
  }
  profiles = res.profiles || {};
  renderProfileSelect();
  $('#profile-select').value = name.trim();
  $('#header-profile-select').value = name.trim();
  setStatus(`Profil salvat: ${name.trim()}`);
}

async function deleteSelectedProfile() {
  const name = $('#profile-select').value;
  if (!name) return;
  const res = await api.delete_profile(name);
  if (!res || !res.ok) {
    showWarning(`Nu am putut șterge profilul: ${res?.error || 'eroare necunoscută'}`);
    return;
  }
  profiles = res.profiles || {};
  renderProfileSelect();
  setStatus(`Profil șters: ${name}`);
}

function currentHotFolderConfig(enabled = $('#hot-enabled').checked, includeSecrets = false) {
  return {
    enabled,
    folders: enabled ? [...sourceDirs] : [],
    destDir: getDestPath(),
    interval: Math.max(3, Math.min(3600, parseInt($('#hot-interval').value, 10) || 10)),
    settleSeconds: Math.max(1, Math.min(3600, parseInt($('#hot-settle').value, 10) || 8)),
    settings: currentProfileSettings({ includeSecrets }),
  };
}

async function loadHotFolderConfig() {
  try {
    const cfg = await api.get_hot_folder_config();
    $('#hot-enabled').checked = !!cfg.enabled;
    if (typeof cfg.interval === 'number') $('#hot-interval').value = cfg.interval;
    if (typeof cfg.settleSeconds === 'number') $('#hot-settle').value = cfg.settleSeconds;
    if (cfg.enabled && Array.isArray(cfg.folders) && cfg.folders.length > 0 && sourceDirs.length === 0) {
      sourceDirs = [...cfg.folders];
      await rescan();
    }
    updateHotStatus(cfg.enabled ? 'Hot folder activ' : 'Hot folder oprit');
  } catch (e) {
    console.warn('get_hot_folder_config failed:', e);
  }
}

async function saveHotFolderConfig() {
  const cfg = currentHotFolderConfig($('#hot-enabled').checked);
  const res = await api.save_hot_folder_config(cfg);
  if (!res || !res.ok) {
    showWarning(`Nu am putut salva hot folder: ${res?.error || 'eroare necunoscută'}`);
    return null;
  }
  updateHotStatus('Hot folder salvat');
  return res.config;
}

async function toggleHotFolders() {
  const shouldRun = $('#hot-enabled').checked;
  if (shouldRun && sourceDirs.length === 0) {
    $('#hot-enabled').checked = false;
    updateHotStatus('Adaugă un folder de scanner/sursă pentru hot folder');
    return;
  }
  // Cheia ajunge la backend doar pentru sesiunea curentă; configurația scrisă
  // pe disc este filtrată separat de ambele capete ale bridge-ului.
  const cfg = currentHotFolderConfig(shouldRun, shouldRun);
  let res;
  if (shouldRun) {
    res = await api.start_hot_folders(cfg);
  } else {
    try {
      const oldCfg = await api.get_hot_folder_config();
      const oldHotFolders = new Set(Array.isArray(oldCfg?.folders) ? oldCfg.folders : []);
      if (oldHotFolders.size) {
        sourceDirs = sourceDirs.filter((p) => !oldHotFolders.has(p));
        await rescan();
      }
    } catch (e) {
      console.warn('get_hot_folder_config before stop failed:', e);
    }
    res = await api.stop_hot_folders();
  }
  if (!res || !res.ok) {
    showWarning(`Hot folder error: ${res?.error || 'eroare necunoscută'}`);
    return;
  }
  updateHotStatus(shouldRun ? 'Hot folder activ' : 'Hot folder oprit');
}

async function startHotFoldersNow() {
  $('#hot-enabled').checked = true;
  await toggleHotFolders();
}

function updateHotStatus(text) {
  const el = $('#hot-status');
  if (el) el.textContent = text || '';
}

function startHotFolderPolling() {
  if (hotPollTimer) clearInterval(hotPollTimer);
  hotPollTimer = setInterval(async () => {
    try {
      const status = await api.get_hot_folder_status();
      if (!status.enabled) {
        updateHotStatus('Hot folder oprit');
        return;
      }
      const bits = ['Hot folder activ'];
      if (status.last_found) bits.push(`${status.last_found} noi`);
      if (status.last_scan) bits.push(`scan ${status.last_scan.split('T').pop()}`);
      if (status.last_error) bits.push(`eroare: ${status.last_error}`);
      updateHotStatus(bits.join(' · '));

      if (!isProcessing && status.phase && status.phase !== 'idle' && status.phase !== 'complete') {
        isProcessing = true;
        const btn = $('#btn-start');
        btn.textContent = '■  Oprește';
        btn.classList.add('running');
        selectedOutputFormats = getSelectedFormatsFromUI();
        if (!pollTimer) pollTimer = setInterval(pollStatus, 150);
      }
    } catch (e) {
      console.warn('get_hot_folder_status failed:', e);
    }
  }, 2000);
}

function enterProcessingState(statusText) {
  isProcessing = true;
  cancelRequested = false;
  const btn = $('#btn-start');
  btn.textContent = '■  Oprește';
  btn.disabled = false;
  btn.classList.add('running');
  const engineSelect = $('#engine-select');
  if (engineSelect) engineSelect.disabled = true;
  setStatus(statusText || 'Scanare fișiere...');
  $('#progress-bar').style.width = '0%';
  $('#progress-count').textContent = '';
  $('#progress-current').textContent = '';
  $('#file-list').textContent = '';
  $('#summary').textContent = '';
  // Fișiere list stays visible always
  fileNames = [];
  filePaths = [];
  fileStatuses = [];
  const selectedCount = scannedFiles.filter(f => f.selected).length;
  updateBatchStats({
    total: selectedCount,
    done: 0,
    queued: selectedCount,
    current: 'scanare fișiere...',
  });
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(pollStatus, 150);
}

function summarizeJob(job) {
  if (!job) return '';
  const counts = job.counts || {};
  const done = Number(job.done || 0);
  const total = Number(job.total || 0);
  const failed = Number(counts.failed || 0);
  const status = job.status || 'job';
  const bits = [`ultimul: ${status}`];
  if (total) bits.push(`${done}/${total}`);
  if (failed) bits.push(`${failed} eșuate`);
  return bits.join(' · ');
}

async function refreshJobHistoryStatus() {
  const el = $('#history-status');
  if (!el || !api) return;
  try {
    const active = await api.get_active_job();
    if (active && active.status === 'running') {
      lastHistoryJobId = active.id || '';
      const total = Number(active.total || 0);
      const done = Number(active.done || 0);
      el.textContent = total ? `activ: ${done}/${total}` : 'activ: scanare';
      return;
    }
    const history = await api.list_job_history(20);
    const latest = Array.isArray(history) && history.length ? history[0] : null;
    const failedJob = Array.isArray(history)
      ? history.find(job => Number(job?.counts?.failed || 0) > 0)
      : null;
    lastHistoryJobId = failedJob?.id || latest?.id || '';
    el.textContent = latest ? summarizeJob(latest) : 'fără istoric';
  } catch (e) {
    console.warn('job history refresh failed:', e);
    el.textContent = '';
  }
}

async function resumeActiveJob() {
  const active = await api.get_active_job();
  if (active?.settings?.formats) {
    selectedOutputFormats = [...active.settings.formats];
  }
  const res = await api.resume_active_job();
  if (!res || !res.ok) {
    $('#history-status').textContent = res?.error || 'nimic de reluat';
    return;
  }
  enterProcessingState(`Resume — ${res.count} fișiere`);
}

async function retryLastFailedJob() {
  const history = await api.list_job_history(20);
  const job = Array.isArray(history)
    ? history.find(item => Number(item?.counts?.failed || 0) > 0)
    : null;
  if (!job) {
    $('#history-status').textContent = 'nu există job cu eșuate';
    return;
  }
  lastHistoryJobId = job.id || '';
  if (job?.settings?.formats) {
    selectedOutputFormats = [...job.settings.formats];
  }
  const res = await api.retry_job(lastHistoryJobId, true);
  if (!res || !res.ok) {
    $('#history-status').textContent = res?.error || 'retry eșuat';
    return;
  }
  enterProcessingState(`Retry — ${res.count} fișiere`);
}

async function exportJobHistory(fmt) {
  if (!api) return;
  try {
    const destDir = await api.pick_folder(`Alege folder pentru export ${String(fmt).toUpperCase()} (Anulează = locația implicită)`);
    const res = await api.export_job_history(fmt, destDir || '');
    if (!res || !res.ok) {
      $('#history-status').textContent = res?.error || 'export eșuat';
      return;
    }
    const label = String(res.format || fmt || '').toUpperCase();
    $('#history-status').textContent = `${label} exportat: ${res.path}`;
  } catch (e) {
    console.warn('export_job_history failed:', e);
    $('#history-status').textContent = 'export eșuat';
  }
}

const ENGINE_HINTS = {
  os_native: 'OCR nativ al sistemului (Apple Vision pe macOS / Windows OCR pe Windows). Windows OCR folosește prima limbă cerută cu pachet instalat, câte una pe pagină.',
  tesseract: 'Clasic, paralelizat pe toate nucleele CPU. Cel mai precis pentru română cu diacritice complete (ă, â, î, ș, ț).',
  rapidocr: 'Model ONNX ales după alfabet: latin, chirilic sau grec. Combinațiile neacceptate sunt raportate. Modelul latin poate omite ă/ș/ț; pentru română folosește Tesseract sau Restaurare diacritice RO.',
  docling: 'Structură excelentă (tabele, liste, titluri). Pentru română alege automat Apple Vision (macOS) sau Tesseract.',
};

function updateEngineHint() {
  const val = $('#engine-select').value;
  $('#engine-hint').textContent = ENGINE_HINTS[val] || '';
  const doclingRow = $('#docling-options-row');
  if (doclingRow) doclingRow.style.display = val === 'docling' ? '' : 'none';
  const backend = $('#docling-ocr-backend');
  const appleOption = backend?.querySelector('option[value="os_native"]');
  if (appleOption) {
    appleOption.disabled = /Windows/i.test(productInfo?.osNativeLabel || '');
    appleOption.title = appleOption.disabled ? 'Apple Vision este disponibil numai pe macOS' : '';
    if (appleOption.disabled && backend.value === 'os_native') {
      backend.value = 'auto';
      showWarning('Backend-ul Apple Vision pentru Docling necesită macOS; pe acest sistem a fost selectat Auto.');
    }
  }
}

let compareRunToken = 0;

function getCompareTargetFile() {
  if (activeWorkbenchFile && activeWorkbenchFile.path) return activeWorkbenchFile.path;
  const selected = scannedFiles.find((f) => f.selected);
  if (selected && selected.path) return selected.path;
  if (scannedFiles.length && scannedFiles[0].path) return scannedFiles[0].path;
  return '';
}

function openEngineCompareModal() {
  const modal = $('#compare-modal');
  if (!modal) return;
  const targetPath = getCompareTargetFile();
  if (!targetPath) {
    showWarning('Adaugă și selectează mai întâi un fișier PDF sau imagine pentru a compara motoarele.');
    return;
  }
  closeSettingsDrawer();
  const pageInput = $('#compare-page-input');
  if (pageInput && inlinePreprocState && Number.isFinite(inlinePreprocState.page)) {
    pageInput.value = String(Math.max(1, inlinePreprocState.page));
  }
  const sub = $('#compare-modal-subtitle');
  if (sub) sub.textContent = `Fișier: ${targetPath.split(/[\\/]/).pop()}`;
  modal.hidden = false;
  void runEngineComparison();
}

function closeEngineCompareModal() {
  compareRunToken += 1;
  const runBtn = $('#btn-compare-run');
  if (runBtn) {
    runBtn.disabled = false;
    runBtn.textContent = 'Rulează';
  }
  const modal = $('#compare-modal');
  if (modal) modal.hidden = true;
}

function renderCompareCard(item) {
  const card = document.createElement('div');
  card.className = 'compare-card';
  const head = document.createElement('div');
  head.className = 'compare-card-head';
  const title = document.createElement('strong');
  title.textContent = item.label || item.engine;
  const meta = document.createElement('span');
  meta.className = 'subtle';
  const sec = (Number(item.elapsed_ms || 0) / 1000).toFixed(2);
  const confTxt = typeof item.avg_confidence === 'number'
    ? ` · încredere ${Math.round(item.avg_confidence * 100)}%`
    : '';
  meta.textContent = item.ok
    ? `${sec}s · ${item.words} cuv. · ${item.diacritics} diacritice${confTxt}`
    : `Eroare: ${item.error || 'indisponibil'}`;
  head.append(title, meta);

  const pre = document.createElement('pre');
  pre.className = 'compare-card-text';
  pre.textContent = item.ok ? (item.text || '(fără text)') : (item.error || 'Indisponibil');

  const useBtn = document.createElement('button');
  useBtn.type = 'button';
  useBtn.className = 'btn btn-primary';
  useBtn.textContent = `Folosește ${item.label || item.engine}`;
  useBtn.disabled = !item.ok;
  useBtn.addEventListener('click', () => {
    const sel = $('#engine-select');
    if (sel) {
      sel.value = item.engine;
      sel.dispatchEvent(new Event('change', { bubbles: true }));
      savePrefs({ engine: item.engine });
      updateEngineHint();
      renderInlinePreprocessToolbar();
    }
    setStatus(`Motor selectat din comparație: ${item.label || item.engine}`);
    closeEngineCompareModal();
  });

  card.append(head, pre, useBtn);
  return card;
}

async function runEngineComparison() {
  const targetPath = getCompareTargetFile();
  const grid = $('#compare-results-grid');
  const statusEl = $('#compare-modal-status');
  const runBtn = $('#btn-compare-run');
  if (!targetPath || !grid) return;

  const myToken = ++compareRunToken;
  const pageNo = Math.max(1, parseInt($('#compare-page-input')?.value, 10) || 1);
  const includeDocling = !!$('#compare-include-docling')?.checked;
  const enginesToRun = includeDocling
    ? ['os_native', 'tesseract', 'rapidocr', 'docling']
    : ['os_native', 'tesseract', 'rapidocr'];
  const labels = productInfo?.engineLabels || V4_DEFAULT_ENGINE_LABELS;
  const ocrLangs = getOcrLanguagesFromUI();
  const prepOpts = getPreprocessOptionsFromUI();
  const doclingBackend = $('#docling-ocr-backend')?.value || 'auto';

  if (runBtn) {
    runBtn.disabled = true;
    runBtn.textContent = 'Rulez...';
  }
  grid.textContent = '';

  let fileName = targetPath.split(/[\\/]/).pop();
  try {
    const previewEntry = await loadDurablePreviewState(targetPath);
    const rotation = Number(previewEntry?.rotations?.[String(pageNo)] || 0);
    for (let i = 0; i < enginesToRun.length; i++) {
      if (myToken !== compareRunToken) return;
      const engId = enginesToRun[i];
      const engLabel = labels[engId] || engId;
      if (statusEl) {
        statusEl.textContent = `Rulez ${engLabel} (${i + 1}/${enginesToRun.length}) pe pagina ${pageNo}...`;
      }
      const res = await api.compare_engines_on_page(
        targetPath,
        pageNo,
        [engId],
        ocrLangs,
        prepOpts,
        doclingBackend,
        engId === 'docling',
        rotation,
      );
      if (myToken !== compareRunToken) return;
      if (!res || !res.ok) {
        if (statusEl) statusEl.textContent = res?.error || 'Comparația a eșuat.';
        return;
      }
      if (res.file_name) fileName = res.file_name;
      for (const item of res.results || []) {
        grid.appendChild(renderCompareCard(item));
      }
    }
    if (myToken === compareRunToken && statusEl) {
      statusEl.textContent = `${fileName} · pagina ${pageNo} — comparație completă. Alege motorul dorit:`;
    }
  } catch (e) {
    if (myToken === compareRunToken && statusEl) {
      statusEl.textContent = `Eroare comparație: ${e?.message || e}`;
    }
  } finally {
    if (myToken === compareRunToken && runBtn) {
      runBtn.disabled = false;
      runBtn.textContent = 'Rulează';
    }
  }
}

function getDocxLevel() {
  const picked = document.querySelector('input[name="docx-level"]:checked');
  return picked ? parseInt(picked.value, 10) : 0;
}

function enforceOneFormat(e) {
  const txt = $('#fmt-txt');
  const docx = $('#fmt-docx');
  const html = $('#fmt-html');
  const md = $('#fmt-md');
  const json = $('#fmt-json');
  const pdf = $('#fmt-pdf');
  if (!txt?.checked && !docx?.checked && !html?.checked && !md?.checked && !json?.checked && !pdf?.checked) {
    // Reactivează cel care tocmai a fost debifat
    e.target.checked = true;
  }
}

// ── Drag & drop ──
// WebView2 NU expune file.path în JS — căile reale vin DOAR prin handlerul
// Python din main.py (`window.dom.document.events.drop`), care apoi le împinge
// înapoi în JS via `evaluate_js` → `window.__onNativeDrop(paths)`.
// JS aici face doar feedback vizual (CSS drag-over).

function setupDragAndDrop() {
  // Drag & drop is wired to the scanned-card (Fișiere list).
  // Header source-card catches native Python drops.
  const card = $('#scanned-card');
  if (!card) return;

  ['dragenter', 'dragover', 'drop'].forEach((ev) => {
    window.addEventListener(ev, (e) => e.preventDefault());
  });

  const clearDragOver = () => card.classList.remove('drag-over');

  card.addEventListener('dragenter', (e) => {
    e.preventDefault();
    card.classList.add('drag-over');
  });
  card.addEventListener('dragover', (e) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
  });
  card.addEventListener('dragleave', (e) => {
    if (e.target === card || !card.contains(e.relatedTarget)) {
      clearDragOver();
    }
  });
  card.addEventListener('drop', async (e) => {
    e.preventDefault();
    clearDragOver();
    // Add dropped paths from JS-level drop
    const entries = Array.from(e.dataTransfer.items || []);
    const paths = [];
    for (const item of entries) {
      const file = item.getAsFile ? item.getAsFile() : null;
      if (file) {
        const p = file.path || file.pywebviewFullPath || '';
        if (p) paths.push(p);
      }
    }
    if (paths.length) {
      await addSourcePaths(paths, 'surse');
    }
  });

  window.addEventListener('drop', clearDragOver);
  window.addEventListener('dragend', clearDragOver);
  window.addEventListener('mouseover', (e) => {
    if (!e.buttons && card.classList.contains('drag-over')) clearDragOver();
  });
}

// Callback apelat din Python (main.py `_wire_native_drag_drop` → `evaluate_js`)
// după ce user-ul trage fișiere/foldere în fereastră.
window.__onNativeDrop = async function(paths) {
  if (!Array.isArray(paths) || paths.length === 0) return;
  await addSourcePaths(paths, 'surse');
};

// ── Folder management ──

async function addFolder() {
  try {
    const path = await api.pick_folder('Alege un folder cu PDF-uri sau imagini');
    if (!path) {
      setStatus('Nu s-a selectat folder.');
      return;
    }
    await addSourcePaths([path], 'folder');
  } catch (e) {
    reportActionError('Adăugare folder', e);
  }
}

async function addHotFolder() {
  try {
    const path = await api.pick_folder('Alege un hot folder de urmărit');
    if (!path) return;
    await addSourcePaths([path], 'hot folder');
    $('#hot-enabled').checked = true;
    await toggleHotFolders();
  } catch (e) {
    reportActionError('Adăugare hot folder', e);
  }
}

async function addFiles() {
  try {
    const paths = await api.pick_files('Alege fișiere (PDF sau imagini)');
    if (!paths || paths.length === 0) {
      setStatus('Nu s-a selectat fișier.');
      return;
    }
    await addSourcePaths(paths, 'fișiere');
  } catch (e) {
    reportActionError('Adăugare fișiere', e);
  }
}

function removeFolder() {
  const selected = document.querySelectorAll('#source-list li.selected');
  selected.forEach((li) => {
    const idx = sourceDirs.indexOf(li.dataset.path);
    if (idx >= 0) sourceDirs.splice(idx, 1);
  });
  renderSourceList();
  rescan();
}

function clearSourcesAndScanList() {
  sourceDirs = [];
  scannedFiles = [];
  manuallyExcludedScanPaths = new Set();
  scanSeq++;
  clearRunResults();
  rescan();
  updateCanStart();
  selectWorkbenchFile();
}

function renderSourceList() {
  // Source list is now visualised as the scanned files list.
  // Kept for older call sites; source changes now call rescan explicitly.
}

async function rescan() {
  const seq = ++scanSeq;
  if (!isProcessing) clearRunResults();
  if (sourceDirs.length === 0) {
    scannedFiles = [];
    renderScannedList();
    updateCanStart();
    return;
  }
  const kindVal = $('#input-kind-select').value;
  const kinds = kindVal === 'both' ? ['pdf', 'image'] : [kindVal];
  try {
    const result = await api.scan_sources(sourceDirs, getDestPath(), kinds);
    if (seq !== scanSeq) return;
    const visibleResult = result.filter((f) => !manuallyExcludedScanPaths.has(scanPathKey(f.path)));
    // Preserve prior selection state for same paths (avoid clobbering when
    // user toggles filter).
    const prev = new Map(scannedFiles.map(f => [f.path, f.selected]));
    scannedFiles = visibleResult.map(f => ({
      ...f,
      selected: prev.has(f.path) ? prev.get(f.path) : true,
    }));
  } catch (e) {
    if (seq !== scanSeq) return;
    console.warn('scan_sources failed:', e);
    scannedFiles = [];
  }
  renderScannedList();
  updateCanStart();
  // Only auto-load preprocessing when idle (before OCR starts).
  // During/after processing, workbench mode is managed by updateFiles.
  const first = scannedFiles.find(f => f.selected) || scannedFiles[0];
  if (!isProcessing && workbenchMode !== 'post' && first) {
    selectWorkbenchFile({ path: first.path, name: first.rel || first.name, status: 'pending' });
    renderWorkbenchPreprocess();
  }
}

function renderScannedList() {
  const ul = $('#scanned-list');
  ul.textContent = '';
  if (scannedFiles.length === 0) {
    const li = document.createElement('li');
    li.className = 'placeholder';
    li.textContent = 'Trage fișiere sau foldere aici';
    ul.appendChild(li);
    syncToggleSelectionButton();
    if (!isProcessing) updateBatchStatsFromSelection();
    if (!isProcessing) selectWorkbenchFile();
    return;
  }
  syncToggleSelectionButton();
  updateScannedCount();
  if (!activeWorkbenchFile && scannedFiles[0]) {
    selectWorkbenchFile({
      path: scannedFiles[0].path,
      name: scannedFiles[0].rel || scannedFiles[0].name,
      status: 'pending',
    });
  }
  scannedFiles.forEach((f, idx) => {
    const li = document.createElement('li');
    li.draggable = true;
    li.dataset.idx = String(idx);
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = f.selected;
    cb.addEventListener('change', () => {
      scannedFiles[idx].selected = cb.checked;
      updateScannedCount();
      updateCanStart();
    });
    const label = document.createElement('span');
    label.textContent = f.rel;
    label.className = 'scanned-label';
    const removeBtn = document.createElement('button');
    removeBtn.type = 'button';
    removeBtn.className = 'btn-row-remove';
    removeBtn.textContent = '×';
    removeBtn.title = 'Elimină din fișiere de scanat';
    removeBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const removed = scannedFiles[idx];
      if (removed?.path) {
        manuallyExcludedScanPaths.add(scanPathKey(removed.path));
        removeExactSourcePath(removed.path);
      }
      scannedFiles.splice(idx, 1);
      renderScannedList();
      updateCanStart();
      const first = scannedFiles.find(item => item.selected) || scannedFiles[0];
      if (first) selectWorkbenchFile({ path: first.path, name: first.rel || first.name, status: 'pending' });
      else selectWorkbenchFile();
    });
    li.addEventListener('dragstart', (e) => {
      e.dataTransfer.setData('text/plain', String(idx));
      e.dataTransfer.effectAllowed = 'move';
    });
    li.addEventListener('dragover', (e) => {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
    });
    li.addEventListener('drop', (e) => {
      e.preventDefault();
      const from = parseInt(e.dataTransfer.getData('text/plain'), 10);
      const to = idx;
      if (!Number.isFinite(from) || from === to || from < 0 || from >= scannedFiles.length) return;
      const [moved] = scannedFiles.splice(from, 1);
      scannedFiles.splice(to, 0, moved);
      renderScannedList();
      updateCanStart();
    });
    li.addEventListener('click', (e) => {
      if (e.target !== cb && e.target !== removeBtn) {
        selectWorkbenchFile({ path: f.path, name: f.rel || f.name, status: 'pending' });
      }
    });

    li.appendChild(removeBtn);
    li.appendChild(cb);
    li.appendChild(label);
    ul.appendChild(li);
  });
}

function updateScannedCount() {
  const total = scannedFiles.length;
  const sel = scannedFiles.filter(f => f.selected).length;
  $('#scanned-count').textContent = total ? `(${sel} / ${total} selectate)` : '';
  if (!isProcessing) updateBatchStatsFromSelection();
}

function setAllSelected(val) {
  scannedFiles.forEach(f => { f.selected = val; });
  renderScannedList();
  updateCanStart();
}

function invertSelected() {
  scannedFiles.forEach(f => { f.selected = !f.selected; });
  renderScannedList();
  updateCanStart();
}

const DEST_DEFAULT_LABEL = 'lângă fișierele sursă (implicit)';

async function pickDest() {
  try {
    const path = await api.pick_folder('Alege folderul destinație');
    if (!path) return;
    const el = $('#dest-path');
    el.textContent = path;
    el.classList.remove('subtle');
    $('#btn-dest-clear').style.display = '';
    rescan();
  } catch (e) {
    reportActionError('Selectare destinație', e);
  }
}

function clearDest() {
  const el = $('#dest-path');
  el.textContent = DEST_DEFAULT_LABEL;
  el.classList.add('subtle');
  $('#btn-dest-clear').style.display = 'none';
  rescan();
}

function getDestPath() {
  const dest = $('#dest-path').textContent;
  return dest === DEST_DEFAULT_LABEL ? '' : dest;
}

function updateCanStart() {
  const sources = sourceDirs.length > 0;
  const hasSelection = scannedFiles.some(f => f.selected);
  const can = sources && hasSelection;
  $('#btn-start').disabled = !can;

  if (!sources) {
    setStatus('Adaugă cel puțin o sursă (folder, PDF sau imagine)');
    return;
  }
  if (scannedFiles.length === 0) {
    setStatus('Niciun fișier găsit în sursele adăugate');
    return;
  }
  if (!hasSelection) {
    setStatus('Bifează cel puțin un fișier');
    return;
  }
  const sel = scannedFiles.filter(f => f.selected).length;
  const destInfo = getDestPath() ? '' : ' → lângă fiecare sursă';
  setStatus(`Gata — ${sel} fișier${sel > 1 ? 'e' : ''}${destInfo}`);
}

// ── Processing ──

async function toggleProcessing() {
  try {
    if (isProcessing) {
      if (cancelRequested) return;
      cancelRequested = true;
      const btn = $('#btn-start');
      btn.textContent = 'Se oprește...';
      btn.disabled = true;
      await api.cancel_processing();
      setStatus('Oprire în curs — aștept finalizarea operației OCR curente');
      if (!pollTimer) pollTimer = setInterval(pollStatus, 150);
    } else {
      if (isStarting) return;
      isStarting = true;
      try { await startProcessing(); } finally { isStarting = false; }
    }
  } catch (e) {
    if (cancelRequested) {
      cancelRequested = false;
      const btn = $('#btn-start');
      btn.textContent = '■  Oprește';
      btn.disabled = false;
      setStatus(`Eroare oprire OCR: ${userErrorText(e)}`);
    } else if (isProcessing) {
      stopProcessing(`Eroare start OCR: ${userErrorText(e)}`);
    } else {
      setStatus(`Eroare start OCR: ${userErrorText(e)}`);
    }
    reportActionError('Start OCR', e);
  }
}

async function startProcessing() {
  if (inlinePostState?.dirty && !await saveInlineOcrEdits({ silent: true })) return;
  const saves = await Promise.all([...inlinePostStates.values()].map(state => state.saveQueue || Promise.resolve(true)));
  if (saves.includes(false) || [...inlinePostStates.values()].some(state => state.dirty)) {
    showWarning('Salvează editările OCR înainte de a porni o nouă procesare.');
    return;
  }
  persistActivePreprocessRegions();
  const manualSave = await flushManualSidecarSaves();
  if (!manualSave.ok) {
    const message = `OCR-ul nu pornește până nu se salvează zonele manuale: ${manualSave.error}`;
    setStatus(message);
    showWarning(message);
    return;
  }
  const activeSettings = jobSettingsDraft
    ? cloneSettingsObject(jobSettingsDraft)
    : currentProfileSettings({ includeSecrets: true });
  const engine = activeSettings.engine || $('#engine-select').value;
  if (engine === 'tesseract' && !tesseractAvailable) {
    setStatus('Tesseract nu e instalat — alege alt motor');
    showWarning('⚠ Tesseract nu e instalat. Schimbă motorul sau instalează Tesseract.');
    return;
  }

  const dest = getDestPath();
  const spell = typeof activeSettings.spell === 'boolean' ? activeSettings.spell : $('#spell-check').checked;
  const restoreDiacritics = typeof activeSettings.restoreDiacritics === 'boolean'
    ? activeSettings.restoreDiacritics
    : !!$('#restore-diacritics')?.checked;
  const formats = Array.isArray(activeSettings.formats) ? activeSettings.formats : getSelectedFormatsFromUI();
  if (formats.length === 0) {
    setStatus('Alege cel puțin un format de export');
    showWarning('Alege cel puțin un format de export: TXT, DOCX sau PDF căutabil.');
    return;
  }
  if (!jobSettingsDraft) saveFormatPrefs();

  const activeDocxLevel = Number(activeSettings.docxLevel);
  const docxLevel = formats.includes('docx')
    ? (Number.isFinite(activeDocxLevel) ? activeDocxLevel : getDocxLevel())
    : 0;
  if (!jobSettingsDraft) savePrefs({ docxLevel });
  const overwrite = typeof activeSettings.overwrite === 'boolean' ? activeSettings.overwrite : $('#overwrite').checked;
  const hfSettings = headerFooterSettingsFromObject(activeSettings);
  const pdfMode = activeSettings.pdfMode || $('#pdf-mode-select').value;
  const pdfTextPolicy = activeSettings.pdfTextPolicy || $('#pdf-text-policy-select').value;
  const pdfOptimize = activeSettings.pdfOptimize || $('#pdf-optimize-select').value;
  const preprocessingOptions = activeSettings.preprocess || getPreprocessOptionsFromUI();
  const anonymizeOptions = activeSettings.anonymize || getAnonymizeOptionsFromUI();
  const doclingOcrBackend = activeSettings.doclingOcrBackend || $('#docling-ocr-backend')?.value || 'auto';
  const ocrLanguages = activeSettings.ocrLanguages || getOcrLanguagesFromUI();
  const inputKindVal = activeSettings.inputKind || $('#input-kind-select').value;
  const joinHyphenatedLineBreaks = typeof activeSettings.joinHyphenatedLineBreaks === 'boolean'
    ? activeSettings.joinHyphenatedLineBreaks
    : ($('#join-hyphenated-lines')?.checked !== false);
  const inputKinds = inputKindVal === 'both' ? ['pdf', 'image'] : [inputKindVal];
  const selectedPaths = scannedFiles.filter(f => f.selected).map(f => f.path);
  if (selectedPaths.length === 0) {
    setStatus('Nicio sursă selectată');
    showWarning('Bifează cel puțin un fișier înainte de OCR.');
    return;
  }
  if (api.preflight_processing) {
    setStatus(`Verific motor OCR: ${engine}`);
    const preflight = await api.preflight_processing({
      sourceDirs,
      fileSelection: selectedPaths,
      outputFormats: formats,
      engineName: engine,
      doclingOcrBackend,
      ocrLanguages,
      inputKinds,
      anonymizeOptions,
    });
    if (!preflight || !preflight.ok) {
      const message = preflightIssueMessage(preflight);
      setStatus(message);
      showWarning(message);
      return;
    }
    const warningMessages = (preflight.warnings || []).map(w => w.message || String(w)).filter(Boolean);
    if (warningMessages.length) setStatus(warningMessages.join(' · '));
  }
  const doclingNeedsTesseract = engine === 'docling' && (
    doclingOcrBackend === 'tesseract'
    || (doclingOcrBackend === 'auto' && productInfo?.doclingBackend === 'tesseract')
  );
  if (engine === 'tesseract' || doclingNeedsTesseract) {
    setStatus(`Verific limbi OCR: ${ocrLanguages}`);
    const langRes = await api.ensure_tesseract_languages(ocrLanguages);
    if (!langRes || !langRes.ok) {
      const message = langRes?.error || 'Nu am putut descărca limbile OCR';
      setStatus(message);
      showWarning(message);
      return;
    }
    if (langRes.downloaded && langRes.downloaded.length) {
      $('#language-status').textContent = `descărcate: ${langRes.downloaded.join('+')}`;
    }
  }

  selectedOutputFormats = [...formats];
  inlinePostStates.clear();
  inlinePostState = null;
  statusRunRevision++;
  isProcessing = true;
  cancelRequested = false;
  const btn = $('#btn-start');
  btn.textContent = '■  Oprește';
  btn.disabled = false;
  btn.classList.add('running');
  const engineSelect = $('#engine-select');
  if (engineSelect) engineSelect.disabled = true;
  renderInlinePreprocessToolbar();
  setStatus('Scanare fișiere...');
  $('#progress-bar').style.width = '0%';
  $('#progress-count').textContent = '';
  $('#progress-current').textContent = '';
  $('#file-list').textContent = '';
  $('#summary').textContent = '';
  const selectedCount = selectedPaths.length;
  updateBatchStats({
    total: selectedCount,
    done: 0,
    queued: selectedCount,
    current: 'scanare fișiere...',
  });
  // Pre-Start lista de selecție și post-Start lista de status sunt mutual
  // exclusive — împart aceeași zonă vizuală.
  // Fișiere list stays visible always
  fileNames = [];
  filePaths = [];
  fileStatuses = [];

  // Read the shared durable page state, including changes from the popup.
  const previewState = {};
  for (const p of selectedPaths) {
    let entry;
    try { entry = await loadDurablePreviewState(p); }
    catch (error) { stopProcessing(`Selecția paginilor: ${userErrorText(error)}`); showWarning(userErrorText(error)); return; }
    if (!entry) continue;
    // Only send entries that actually customize something
    const hasPages = Array.isArray(entry.includedPages);
    const hasRotations = entry.rotations && Object.keys(entry.rotations).length > 0;
    if (!hasPages && !hasRotations) continue;
    previewState[p] = {
      included_pages: hasPages ? entry.includedPages : null,
      rotations: entry.rotations || {},
    };
  }
  const started = await api.start_processing(
    sourceDirs, dest, spell, formats, docxLevel, engine, overwrite,
    hfSettings.excludeHF, hfSettings.headerPct, hfSettings.footerPct,
    hfSettings.hfHeaderFirstOnly, hfSettings.hfFooterFirstOnly,
    inputKinds, previewState, selectedPaths,
    pdfMode, pdfTextPolicy, pdfOptimize, preprocessingOptions, ocrLanguages,
    anonymizeOptions, doclingOcrBackend,
    hfSettings.removeDetectedHF, joinHyphenatedLineBreaks,
    selectedLayoutTemplateId || '',
    restoreDiacritics,
  );
  if (started && started.ok === false) {
    if (String(started.error || '').toLowerCase().includes('already running')) {
      setStatus('Există deja o procesare activă — aștept finalizarea sau anularea ei');
      if (!pollTimer) pollTimer = setInterval(pollStatus, 150);
      return;
    }
    stopProcessing(started.error || 'Nu am putut porni procesarea');
    return;
  }

  pollTimer = setInterval(pollStatus, 150);
}

async function pollStatus() {
  if (pollInFlight) return;
  pollInFlight = true;
  try { await pollStatusOnce(); } finally { pollInFlight = false; }
}

async function pollStatusOnce() {
  const revision = statusRunRevision;
  let state;
  try {
    state = await api.get_status();
    if (revision !== statusRunRevision) return;
  } catch (e) {
    if (revision !== statusRunRevision) return;
    // Nu lăsăm o eroare de bridge să omoare polling-ul — UI-ul ar rămâne
    // blocat pe "processing" fără feedback. Continuăm să încercăm; anunțăm
    // utilizatorul o singură dată după ~3s de eșecuri consecutive.
    pollFailureCount += 1;
    console.warn('pollStatus failed:', e);
    if (pollFailureCount === 20) {
      setStatus(`Conexiune pierdută cu backend-ul: ${userErrorText(e)} — reîncerc...`);
    }
    return;
  }
  if (pollFailureCount >= 20) setStatus('Conexiune restabilită');
  pollFailureCount = 0;
  updateBatchStatsFromStatus(state);

  if (state.files && state.files.length && fileNames.length === 0) {
    setStatus(`Procesare ${state.total} fișiere...`);
    fileNames = state.files;
    filePaths = state.file_paths || [];
    fileStatuses = new Array(state.total).fill('pending');
    renderFileList(state.files, filePaths);
  }

  if (state.phase === 'discovered') {
    // Updates care au sosit în același tick cu discovered NU trebuie pierdute —
    // api.get_status le șterge după read, deci dacă nu le procesăm acum, se duc.
    if (state.updates && state.updates.length) updateFiles(state.updates);
  }

  if (state.phase === 'processing' || state.phase === 'complete') {
    updateFiles(state.updates);

    if (state.total > 0) {
      const pct = (state.done / state.total * 100).toFixed(1);
      $('#progress-bar').style.width = pct + '%';
      $('#progress-count').textContent = `${state.done}/${state.total}`;
      setStatus(`${state.done}/${state.total} procesate`);
    }

    if (state.current_file) {
      const currentEl = $('#progress-current');
      currentEl.textContent = state.current_file;
      currentEl.title = state.current_file;
      appendStatusLog(state.current_file, 'curent');
    }
  }

  if (state.phase === 'complete') {
    const wasCancelling = cancelRequested;
    stopProcessing(wasCancelling
      ? 'Anulat'
      : (`Finalizat — ${state.counts.completed} convertite` +
        (state.counts.failed > 0 ? `, ${state.counts.failed} eșuate` : '')));
    renderSummary(state.counts);
  }
}

function stopProcessing(status) {
  statusRunRevision++;
  isProcessing = false;
  cancelRequested = false;
  clearInterval(pollTimer);
  pollTimer = null;
  pollFailureCount = 0;
  const btn = $('#btn-start');
  btn.textContent = '▶  Start OCR';
  btn.disabled = false;
  btn.classList.remove('running');
  const engineSelect = $('#engine-select');
  if (engineSelect) engineSelect.disabled = false;
  setStatus(status);
  renderInlinePreprocessToolbar();
  if (!fileNames.length) updateBatchStatsFromSelection();
  // NU re-afișăm automat scanned-card: user-ul vrea să rămână vizibilă lista
  // de status ca să poată deschide preview-uri / fișiere generate. Expunem
  // un toggle explicit ca să poată modifica selecția când dorește.
  syncToggleSelectionButton();
}

function toggleScannedCard() {
  const card = $('#scanned-card');
  if (!card) return;
  const hidden = card.style.display === 'none';
  card.style.display = hidden ? '' : 'none';
  syncToggleSelectionButton();
}

function syncToggleSelectionButton() {
  const toggle = $('#btn-toggle-selection');
  if (!toggle) return;
  const card = $('#scanned-card');
  if (scannedFiles.length === 0) {
    toggle.style.display = 'none';
    return;
  }
  toggle.style.display = '';
  const hidden = card && card.style.display === 'none';
  toggle.textContent = hidden ? 'Modifică selecția' : 'Ascunde selecția';
}

// ── File list rendering (safe DOM methods) ──

function renderFileList(files, paths = []) {
  const container = $('#file-list');
  container.textContent = '';
  files.forEach((f, i) => container.appendChild(createFileRow(f, i, paths[i] || filePaths[i] || '')));
}

function createFileRow(name, i, path = '') {
  const row = document.createElement('div');
  row.className = 'file-row s-pending';
  row.dataset.idx = i;
  row.dataset.path = path;
  row.dataset.status = 'pending';
  row.addEventListener('click', () => {
    selectWorkbenchFile({
      path: row.dataset.path || filePaths[i] || path,
      name,
      status: row.dataset.status || fileStatuses[i] || 'pending',
    });
  });

  const file = document.createElement('span');
  file.className = 'col-file';
  file.textContent = name;
  file.title = name;

  const status = document.createElement('span');
  status.className = 'col-status';
  const statusIcon = document.createElement('span');
  statusIcon.className = 'status-icon';
  statusIcon.textContent = STATUS_ICONS.pending;
  const statusText = document.createElement('span');
  statusText.className = 'status-text-row';
  statusText.textContent = STATUS_LABELS.pending;
  statusText.title = STATUS_LABELS.pending;
  const progress = document.createElement('span');
  progress.className = 'row-progress';
  const progressFill = document.createElement('span');
  progressFill.className = 'row-progress-fill';
  progress.appendChild(progressFill);
  status.appendChild(statusIcon);
  status.appendChild(statusText);
  status.appendChild(progress);

  row.appendChild(file);
  row.appendChild(status);
  return row;
}

function updateFiles(updates) {
  if (!updates || updates.length === 0) return;
  const container = $('#file-list');
  const rows = container.querySelectorAll('.file-row');

  let lastRow = null;
  for (const u of updates) {
    if (u.index < 0 || u.index >= rows.length) continue;
    const row = rows[u.index];

    row.className = `file-row s-${u.status}`;
    row.dataset.status = u.status;
    if (!row.dataset.path && filePaths[u.index]) {
      row.dataset.path = filePaths[u.index];
    }
    const iconEl = row.querySelector('.status-icon');
    const textEl = row.querySelector('.status-text-row');
    const label = u.label || STATUS_LABELS[u.status] || u.status;
    if (iconEl) iconEl.textContent = STATUS_ICONS[u.status] || '○';
    if (textEl) {
      textEl.textContent = label;
      textEl.title = [label, u.error].filter(Boolean).join('\n');
    }
    const fillEl = row.querySelector('.row-progress-fill');
    let pct = null;
    if (fillEl) {
      const fallback = u.status === 'completed' || u.status === 'skipped' || u.status === 'empty'
        ? 100
        : u.status === 'processing' ? 45 : 0;
      pct = Number.isFinite(Number(u.progress)) ? Number(u.progress) : fallback;
      fillEl.style.width = `${Math.max(0, Math.min(100, pct))}%`;
    }
    const rowPath = row.dataset.path || filePaths[u.index];
    applyPreprocessProgressUpdate(u, rowPath);
    const progressText = pct === null ? '' : `${Math.round(pct)}%`;
    const statusLogKey = [
      u.status,
      label,
      progressText ? Math.floor((Number(pct) || 0) / 5) * 5 : '',
      u.error || '',
    ].join('|');
    if (fileStatusLogKeys[u.index] !== statusLogKey) {
      fileStatusLogKeys[u.index] = statusLogKey;
      const name = fileNames[u.index] || `#${u.index + 1}`;
      const detail = [
        `${name}: ${label}`,
        progressText,
        u.error,
        rowPath,
      ].filter(Boolean).join(' | ');
      appendStatusLog(detail, 'fișier');
    }
    if (isProcessing && rowPath && u.status === 'processing' && activeWorkbenchFile?.path !== rowPath) {
      selectWorkbenchFile({
        path: rowPath,
        name: fileNames[u.index],
        status: u.status,
      });
    }
    if (rowPath && (u.status === 'completed' || u.status === 'empty' || u.status === 'skipped')) {
      workbenchMode = 'post';
      selectWorkbenchFile({
        path: rowPath,
        name: fileNames[u.index],
        status: u.status,
      });
    }
    else if (activeWorkbenchFile?.path && activeWorkbenchFile.status !== u.status && activeWorkbenchFile.path === (row.dataset.path || filePaths[u.index])) {
      selectWorkbenchFile({
        path: row.dataset.path || filePaths[u.index],
        name: fileNames[u.index],
        status: u.status,
      });
    }

    fileStatuses[u.index] = u.status;
    lastRow = row;
  }
  // Un singur scrollIntoView per batch evită jitter-ul când se finalizează
  // multe fișiere odată (thread-pool concurrent).
  if (lastRow) lastRow.scrollIntoView({ block: 'nearest' });
}

function renderSummary(counts) {
  const el = $('#summary');
  el.textContent = '';

  const items = [
    { count: counts.completed, label: 'convertite', cls: 's-completed', icon: '✓' },
    { count: counts.skipped,   label: 'sărite',     cls: 's-skipped',   icon: '→' },
    { count: counts.empty,     label: 'goale',      cls: 's-empty',     icon: '○' },
    { count: counts.failed,    label: 'eșuate',     cls: 's-failed',    icon: '✗' },
  ];

  items.filter((i) => i.count > 0).forEach((i) => {
    const span = document.createElement('span');
    span.className = i.cls;
    span.textContent = `${i.icon} ${i.count} ${i.label}`;
    el.appendChild(span);
  });
}

// ── Helpers ──

function setStatus(text) {
  const el = $('#status-text');
  const value = String(text || '');
  el.textContent = value;
  el.title = value;
  appendStatusLog(value, 'status');
}

function showWarning(text) {
  const el = $('#warning');
  el.textContent = text;
  el.style.display = 'block';
}

init();
