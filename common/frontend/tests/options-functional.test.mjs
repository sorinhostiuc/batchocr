import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {webcrypto} from 'node:crypto';
import {parseHTML} from 'linkedom';

const plain=value=>JSON.parse(JSON.stringify(value));
function harness(file='main.js') {
  const html=readFileSync(new URL(file==='main.js'?'../index.html':'../preview.html',import.meta.url),'utf8');
  const {document,window}=parseHTML(html);
  Object.defineProperty(window.HTMLSelectElement.prototype,'value',{configurable:true,get(){return this.querySelector('option[selected]')?.value ?? this.querySelector('option')?.value ?? '';},set(value){
    for(const option of this.querySelectorAll('option')) option.toggleAttribute('selected',option.value===String(value));
  }});
  // Linkedom omits checked/select setters; provide the native control behavior.
  for (const input of document.querySelectorAll('input[type="checkbox"],input[type="radio"]')) {
    Object.defineProperty(input,'checked',{get(){return this.hasAttribute('checked');},set(value){
      if(value && this.type==='radio' && this.name) for(const other of document.querySelectorAll(`input[name="${this.name}"]`)) other.removeAttribute('checked');
      this.toggleAttribute('checked',!!value);
    }});
  }
  for (const select of document.querySelectorAll('select')) {
    Object.defineProperty(select,'value',{get(){return this.querySelector('option[selected]')?.value ?? this.querySelector('option')?.value ?? '';},set(value){
      for(const option of this.querySelectorAll('option')) option.toggleAttribute('selected',option.value===String(value));
    }});
  }
  const storage=new Map(),timers=new Map();let timerId=0;
  const context=vm.createContext({document,window,console,crypto:webcrypto,Event:window.Event,Node:window.Node,
    setTimeout:(fn)=>{timers.set(++timerId,fn);return timerId;},clearTimeout:id=>timers.delete(id),
    setInterval:()=>1,clearInterval:()=>{},requestAnimationFrame:()=>{},
    localStorage:{getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value)}});
  const strip=code=>code.replace(/^import[\s\S]*?from ['"][^'"]+['"];\s*/gm,'').replace(/^export /gm,'');
  for(const name of [...(file==='main.js'?['prefs-store.mjs','geometry-utils.mjs']:[]),'editor-utils.mjs',file]) {
    vm.runInContext(strip(readFileSync(new URL(`../src/${name}`,import.meta.url),'utf8')).replace(/\ninit\(\);\s*$/,''),context);
  }
  const run=code=>vm.runInContext(code,context);
  const calls=[];
  context.bridge={
    save_prefs:async payload=>{calls.push(['prefs',plain(payload)]);return {ok:true};},
    start_processing:async (...args)=>{calls.push(['start',plain(args)]);return {ok:true};},
    preflight_processing:async payload=>{calls.push(['preflight',plain(payload)]);return {ok:true};},
    ensure_tesseract_languages:async ()=>({ok:true}),list_tesseract_languages:async()=>['ron','eng'],
    list_user_dictionary_words:async()=>({ok:true,words:[]}),
    get_pdf_page_count:async()=>1, render_preprocessing_preview:async (...args)=>{calls.push(['preview',plain(args)]);return {error:'fixture'};},
  };
  if(file==='main.js') run('api=bridge; prefsMirrorReady=true; showWarning=()=>{}; setStatus=()=>{}; rescan=async()=>{};');
  else run('apiRef=bridge;');
  const event=(selector,type='change')=>{const el=typeof selector==='string'?document.querySelector(selector):selector;el.dispatchEvent(new window.Event(type,{bubbles:true}));};
  const notifyPreviewState=run('window.__batchocrPreviewStateChanged');
  return {document,window,context,storage,run,event,calls,timers,notifyPreviewState};
}

test('typed preprocessing numbers synchronize paired sliders before preview, persistence and job payload',async()=>{
  const h=harness();h.run('wirePersistence();');
  for(const [id,value,key] of [['denoise-h',18,'denoiseLevel'],['clahe-clip',3.4,'claheClipLimit'],['sharpen-strength',2.2,'sharpenStrength']]) {
    h.document.querySelector(`#prep-${id}-num`).value=String(value);h.event(`#prep-${id}-num`,'input');
    assert.equal(Number(h.document.querySelector(`#prep-${id}`).value),value);
    assert.equal(h.run(`getPreprocessOptionsFromUI().${key}`),value);
    assert.equal(h.run(`loadPrefs().preprocess.${key}`),value);
  }
  h.document.querySelector('#prep-denoise-h').value='7';h.event('#prep-denoise-h','input');
  assert.equal(h.document.querySelector('#prep-denoise-h-num').value,'7');
});

test('C zero survives UI read, durable preferences and imported profile round trip',async()=>{
  const h=harness();h.run('wirePersistence();');
  h.document.querySelector('#prep-adaptive-c').value='0';h.event('#prep-adaptive-c');
  await h.run('prefsSaveQueue');
  assert.equal(h.run('getPreprocessOptionsFromUI().adaptiveC'),0);
  assert.equal(h.calls.at(-1)[1].preprocess.adaptive_c,0);
  h.run('applyPreprocessToUI({adaptiveC:0});');
  assert.equal(h.run('currentProfileSettings().preprocess.adaptiveC'),0);
});

test('scanner operations remain editable when only image preprocessing is off',()=>{
  const h=harness();h.document.querySelector('#prep-enabled').checked=false;h.run('togglePreprocessControls();');
  for(const id of ['prep-dpi','prep-duplex-rotate','prep-skipblank','prep-splitblank','prep-split-ranges','prep-table-detect','prep-figure-detect','prep-stamp-detect','prep-remove-stamps']) assert.equal(h.document.querySelector('#'+id).disabled,false,id);
  assert.equal(h.document.querySelector('#prep-deskew').disabled,true);
});

test('start sends visible controls, selected pages and rotations with exact API types',async()=>{
  const h=harness();h.run('wirePersistence(); renderInlinePreprocessToolbar=()=>{}; updateBatchStats=()=>{};');
  h.document.querySelector('#engine-select').innerHTML='<option value="rapidocr" selected>RapidOCR</option>';
  const values={'#prep-adaptive-c':'0','#prep-denoise-h-num':'18','#header-pct':'0','#footer-pct':'9','#prep-duplex-rotate':'even180','#prep-split-ranges':'1-2;3-4','#pdf-mode-select':'pdfa','#pdf-text-policy-select':'redo_ocr','#pdf-optimize-select':'strong','#language-custom-input':'ron+deu'};
  for(const [id,value] of Object.entries(values)){h.document.querySelector(id).value=value;h.event(id);}
  for(const id of ['fmt-docx','fmt-html','fmt-md','fmt-json','fmt-pdf','exclude-hf','hf-footer-first-only','prep-skipblank','prep-splitblank','restore-diacritics']){h.document.querySelector('#'+id).checked=true;h.event('#'+id);}
  h.run('sourceDirs=["folder"]; scannedFiles=[{path:"selected.pdf",selected:true},{path:"excluded.pdf",selected:false}];');
  h.storage.set('batchocr.preview.v1',JSON.stringify({'selected.pdf':{includedPages:[2,4],rotations:{'2':90}},'excluded.pdf':{includedPages:[]}}));
  await h.run('startProcessing()');
  const args=h.calls.find(call=>call[0]==='start')[1];
  assert.deepEqual(args[3],['txt','docx','html','md','json','pdf']);
  assert.equal(args[5],'rapidocr');assert.equal(args[7],true);assert.equal(args[8],0);assert.equal(args[9],9);assert.equal(args[11],true);
  assert.deepEqual(args[13],{'selected.pdf':{included_pages:[2,4],rotations:{'2':90}}});assert.deepEqual(args[14],['selected.pdf']);
  assert.deepEqual(args.slice(15,18),['pdfa','redo_ocr','strong']);
  assert.equal(args[18].adaptiveC,0);assert.equal(args[18].denoiseLevel,18);assert.equal(args[18].duplexRotate,'even180');
  assert.equal(args[19],'ron+deu');assert.equal(args[25],true);
});

test('header/footer first-page-only preview does not mask subsequent pages',()=>{
  const h=harness();h.run('jobSettingsDraft={excludeHF:true,headerPct:10,footerPct:5,hfHeaderFirstOnly:true,hfFooterFirstOnly:false};workbenchMode="preprocess";');
  const stage=h.document.createElement('div');h.context.stage=stage;
  h.run('addHfExclusionOverlay(stage,2);');
  assert.equal(stage.querySelectorAll('.hf-exclude-band').length,1);
  assert.match(stage.querySelector('.hf-exclude-band').title,/Footer/);
});

test('explicit Auto paragraph command reflows current edits rather than reloading saved text',async()=>{
  const h=harness();
  const root=h.document.createElement('div');root.className='inline-ocr-page';root.dataset.pageIndex='0';
  root.innerHTML='<p data-para-id="a" data-bbox="[0,0,200,10]">Edited first line</p><p data-para-id="b" data-bbox="[0,12,200,10]">second line</p>';
  const state={path:'source.pdf',pageIdx:0,dirty:false,pendingEdits:{},sidecar:{pages:[{page:1,width_px:200,height_px:200,__edited:true,paragraphs:[{id:'a',text:'Edited first line',bbox:[0,0,200,10],html:'Edited first line'},{id:'b',text:'second line',bbox:[0,12,200,10],html:'second line'}]}]}};
  root.__editorState=state;h.document.querySelector('#main-preview-result-body').appendChild(root);h.context.state=state;
  h.run('inlinePostState=state;workbenchMode="post";paragraphSensitivity=0;renderInlinePostToolbar=()=>{};renderSourcePageInline=async()=>null;wireInlinePostScroll=()=>{};');
  h.context.bridge.load_sidecar=async()=>{throw new Error('must use edited text');};
  await h.run('autoMergePage()');
  assert.equal(h.document.querySelectorAll('.inline-ocr-page p').length,1);
  assert.equal(h.document.querySelector('.inline-ocr-page p').textContent,'Edited first line second line');
  assert.equal(state.dirty,true);
});

test('every preprocessing toggle reaches saved job options in both directions and survives restoration',()=>{
  const h=harness();h.run('wirePersistence();');
  const fields={enabled:'enabled',autorotate:'autoRotate',autocrop:'autoCrop','punch-holes':'removePunchHoles',deskew:'deskew',denoise:'denoise',binarize:'binarize',clahe:'clahe',sharpen:'sharpen','illum-norm':'illumNorm','morph-open':'morphOpen','morph-repair':'morphRepair','table-detect':'tableDetect','figure-detect':'figureDetect','stamp-detect':'stampDetect','remove-stamps':'removeStamps',skipblank:'skipBlankPages',splitblank:'splitOnBlankPages'};
  for(const [id,key] of Object.entries(fields)) for(const value of [false,true]) {
    h.document.querySelector('#prep-'+id).checked=value;h.event('#prep-'+id);
    assert.equal(h.run(`currentProfileSettings().preprocess.${key}`),value,id);
    assert.equal(h.run(`loadPrefs().preprocess.${key}`),value,id);
    h.document.querySelector('#prep-'+id).checked=!value;h.run('applyPreprocessToUI(loadPrefs().preprocess);');
    assert.equal(h.document.querySelector('#prep-'+id).checked,value,id);
  }
  for(const [id,key,value] of [['denoise-method','denoiseMethod','nlm'],['binarize-method','binarizeMethod','otsu'],['adaptive-block','adaptiveBlockSize','51'],['morph-open-kernel','morphOpenKernel','5'],['morph-repair-kernel','morphRepairKernel','3'],['dpi','dpi','600']]) {
    h.document.querySelector('#prep-'+id).value=value;h.event('#prep-'+id);
    assert.equal(String(h.run(`currentProfileSettings().preprocess.${key}`)),value,id);
  }
});

test('all anonymization categories and naming mode preserve explicit false values',()=>{
  const h=harness();h.run('wirePersistence();');
  for(const [id,key] of [['enabled','enabled'],['name','name'],['cnp','cnp'],['address','address'],['phone','phone'],['email','email'],['id-series','idSeries']]) for(const value of [true,false]) {
    h.document.querySelector('#anon-'+id).checked=value;h.event('#anon-'+id);
    assert.equal(h.run(`currentProfileSettings().anonymize.${key}`),value,id);
    assert.equal(h.run(`loadPrefs().anonymize.${key}`),value,id);
  }
  h.document.querySelector('#anon-name-mode').value='rules';h.event('#anon-name-mode');
  assert.equal(h.run('currentProfileSettings().anonymize.nameMode'),'rules');
});

test('alphabetical list survives editor save and font controls increment repeatedly',()=>{
  const h=harness();const root=h.document.createElement('div');
  root.innerHTML='<ol style="list-style-type:lower-alpha"><li>first</li><li>second</li></ol>';h.context.root=root;
  assert.deepEqual(plain(h.run('collectEditorParagraphs(root,[])')).map(item=>item.text),['a. first','b. second']);
  let size=3;h.document.queryCommandValue=()=>String(size);
  h.document.execCommand=(command,_ui,value)=>{if(command==='fontSize')size=Number(value);};
  h.run('workbenchMode="post";scheduleInlineOcrAutosave=()=>{};applyInlineRichCommand("fontUp");applyInlineRichCommand("fontUp");');
  assert.equal(size,5);h.run('applyInlineRichCommand("fontDown");');assert.equal(size,4);
});

test('page range entry immediately persists exact inclusion without rewriting unfinished typing',()=>{
  const h=harness('preview.js');h.run('currentFile={path:"book.pdf"};thumbs=Array.from({length:8},(_,i)=>({page:i+1}));included=new Set();wireToolbar();');
  const input=h.document.querySelector('#preview-range-input');input.value='1-3; 5, 7';h.event(input,'input');
  assert.deepEqual(JSON.parse(h.storage.get('batchocr.preview.v1'))['book.pdf'].includedPages,[1,2,3,5,7]);
  input.value='1-';h.event(input,'input');assert.equal(input.value,'1-');
  assert.deepEqual(Array.from(h.run('parseRange("2x,0,9,4-5",8)')),[4,5]);
});

test('standalone threshold zero finds no suspects and chosen DPI reaches rendering',async()=>{
  const h=harness('preview.js');
  h.run('saveConfidenceThreshold(0);postState={sidecar:{pages:[{words:[{id:"w",text:"word",confidence:10}]}]}};');
  assert.equal(h.run('collectSuspects().length'),0);
  h.run('preprocState={file:{path:"book.pdf"},options:{dpi:450},pageIdx:0,totalPages:1};wirePreprocessAutoScroll=()=>{};');
  await h.run('showPreprocessPage(0)');
  assert.equal(h.calls.find(call=>call[0]==='preview')[1][3],450);
});

test('obsolete rotated thumbnail cannot overwrite a new file or newer rotation',async()=>{
  const h=harness('preview.js');let resolve;
  h.context.bridge.render_thumbnail=()=>new Promise(done=>{resolve=done;});
  h.run('currentFile={path:"old.pdf"};thumbs=[{page:1,data_uri:"old"}];included=new Set([1]);');
  const pending=h.run('rotateOne(1)');
  assert.equal(JSON.parse(h.storage.get('batchocr.preview.v1'))['old.pdf'].rotations['1'],90);
  h.run('currentFile={path:"new.pdf"};thumbs=[{page:1,data_uri:"new"}];rotations={};');
  resolve({page:1,data_uri:'stale'});await pending;
  assert.equal(h.run('thumbs[0].data_uri'),'new');
});

test('F4 advances beyond the last uncertain paragraph to the next page',async()=>{
  const h=harness();h.window.HTMLElement.prototype.scrollIntoView=()=>{};
  h.document.querySelector('#main-preview-result-body').innerHTML='<p class="ocr-low-conf">first</p>';
  h.run('workbenchMode="post";inlinePostState={pageIdx:0,sidecar:{pages:[{paragraphs:[{text:"first",conf:0.5}]},{paragraphs:[{text:"second",conf:0.5}]}]}};activateInlineLinkFromElement=()=>{};navigateInlinePostPage=async idx=>{inlinePostState.pageIdx=idx;document.querySelector("#main-preview-result-body").innerHTML="<p class=ocr-low-conf>second</p>";lowConfCursorIndex=-1;};');
  await h.run('jumpToLowConfidenceItem(1)');assert.equal(h.run('inlinePostState.pageIdx'),0);
  await h.run('jumpToLowConfidenceItem(1)');assert.equal(h.run('inlinePostState.pageIdx'),1);
  assert.equal(h.document.querySelector('.ocr-low-conf-active').textContent,'second');
});

test('inline toolbar edits affect the next job without overwriting saved defaults',async()=>{
  const h=harness();h.document.querySelector('#engine-select').innerHTML='<option value="rapidocr" selected>RapidOCR</option>';
  h.run('wirePersistence();productInfo=normalizeProductInfo({});cachePrefs(currentProfileSettings());workbenchMode="preprocess";ensureJobSettingsDraft();renderWorkbenchPreprocess=async()=>{};');
  function toggle(category,label,checked) {
    h.run(`inlinePreprocessActiveCategory=${JSON.stringify(category)};renderInlinePreprocessToolbar();`);
    const wrapper=[...h.document.querySelectorAll('#inline-mode-toolbar label')].find(el=>el.textContent===label);
    assert.ok(wrapper,`${category}:${label}`);const input=wrapper.querySelector('input');input.checked=checked;h.event(input);
  }
  toggle('export','DOCX',true);toggle('hf','Ignoră Header/Footer',true);toggle('export','Unește despărțiri',false);
  toggle('preprocess','Auto-crop',true);toggle('anonymize','Anonimizare',true);
  const draft=plain(h.run('jobSettingsDraft'));
  assert.deepEqual(draft.formats,['txt','docx']);assert.equal(draft.excludeHF,true);assert.equal(draft.joinHyphenatedLineBreaks,false);
  assert.equal(draft.preprocess.autoCrop,true);assert.equal(draft.anonymize.enabled,true);
  const defaults=plain(h.run('loadPrefs()'));
  assert.deepEqual(defaults.formats,['txt']);assert.equal(defaults.excludeHF,false);assert.equal(defaults.preprocess.autoCrop,false);assert.equal(defaults.anonymize.enabled,false);
});

test('popup page controls reach Start across isolated WebView localStorage and survive restart',async()=>{
  const main=harness(),popup=harness('preview.js');const saved=new Map();
  for(const client of [main,popup]) {
    client.context.bridge.load_preview_state=async path=>({ok:true,found:saved.has(path),state:plain(saved.get(path)||{includedPages:null,rotations:{}})});
    client.context.bridge.save_preview_state=async(path,state)=>{
      saved.set(path,plain(state));
      main.notifyPreviewState(path,plain(state));
      return {ok:true,state:plain(state)};
    };
  }
  main.document.querySelector('#engine-select').innerHTML='<option value="rapidocr" selected>RapidOCR</option>';
  main.run('sourceDirs=["folder"];scannedFiles=[{path:"book.pdf",selected:true}];renderInlinePreprocessToolbar=()=>{};updateBatchStats=()=>{};');
  main.storage.set('batchocr.preview.v1',JSON.stringify({'book.pdf':{includedPages:[1,2,3,4],rotations:{}}}));
  popup.run('currentFile={path:"book.pdf"};thumbs=Array.from({length:4},(_,i)=>({page:i+1}));included=new Set([2,4]);rotations={"2":90};persist();');
  await popup.run('previewStateSaveQueue');
  assert.deepEqual(JSON.parse(main.storage.get('batchocr.preview.v1'))['book.pdf'],{includedPages:[2,4],rotations:{'2':90}});
  main.storage.clear(); // simulate a new origin / WebView data cleanup
  await main.run('startProcessing()');
  const args=main.calls.find(call=>call[0]==='start')[1];
  assert.deepEqual(args[13],{'book.pdf':{included_pages:[2,4],rotations:{'2':90}}});
  popup.run('included=new Set();rotations={};persist();');await popup.run('previewStateSaveQueue');
  const state=await main.run('loadDurablePreviewState("book.pdf")');
  assert.deepEqual(plain(state.includedPages),[]);
});

test('engine comparison uses the current saved page rotation for every engine',async()=>{
  const h=harness();h.run('activeWorkbenchFile={path:"book.pdf"};');
  h.storage.set('batchocr.preview.v1',JSON.stringify({'book.pdf':{includedPages:[2],rotations:{'2':270}}}));
  h.document.querySelector('#compare-page-input').value='2';
  const calls=[];h.context.bridge.compare_engines_on_page=async(...args)=>{calls.push(args);return {ok:true,results:[]};};
  await h.run('runEngineComparison()');
  assert.equal(calls.length,3);for(const args of calls) {assert.equal(args[1],2);assert.equal(args[7],270);}
});

test('editing an anonymization label stores the rule without rewriting cached OCR',async()=>{
  const h=harness();const state={path:'book.pdf',dirty:false,sidecar:{pages:[{text:'Alice',paragraphs:[{id:'p',text:'Alice',html:'<b>Alice</b>'}],words:[{text:'Alice'}]}]}};
  h.context.state=state;h.run('inlinePostState=state;workbenchMode="preprocess";');
  h.context.bridge.load_anon_boxes=async()=>({ok:true,boxes:[{x:10,y:20,w:30,h:10,label:''}]});
  let saved;h.context.bridge.save_anon_boxes=async(_path,_page,boxes)=>{saved=plain(boxes);return {ok:true};};
  const stage=h.document.createElement('div');h.context.stage=stage;await h.run('addAnonymizationOverlay(stage,"book.pdf",1)');
  const label=stage.querySelector('.anon-label-input');label.value='Alice';h.event(label,'input');await h.run('flushManualSidecarSaves()');
  assert.equal(saved[0].label,'Alice');assert.equal(state.sidecar.pages[0].paragraphs[0].text,'Alice');assert.equal(state.sidecar.pages[0].paragraphs[0].html,'<b>Alice</b>');assert.equal(state.dirty,false);
});

test('selection buttons invert file and page choices and DOCX levels preserve zero',()=>{
  const h=harness();h.run('scannedFiles=[{path:"a.pdf",name:"a.pdf",selected:true},{path:"b.pdf",name:"b.pdf",selected:false}];renderScannedList=()=>{};updateCanStart=()=>{};');
  h.run('setAllSelected(false)');assert.deepEqual(plain(h.run('scannedFiles.map(file=>file.selected)')),[false,false]);
  h.run('invertSelected()');assert.deepEqual(plain(h.run('scannedFiles.map(file=>file.selected)')),[true,true]);
  h.run('wirePersistence();');
  for(const value of [0,1,2,3]) {
    const input=h.document.querySelector(`input[name="docx-level"][value="${value}"]`);input.checked=true;h.event(input);
    assert.equal(h.run('currentProfileSettings().docxLevel'),value);assert.equal(h.run('loadPrefs().docxLevel'),value);
  }
  const popup=harness('preview.js');popup.run('currentFile={path:"book.pdf"};thumbs=[1,2,3].map(page=>({page}));included=new Set([1,3]);wireToolbar();');
  popup.event('#preview-btn-invert','click');assert.deepEqual(Array.from(popup.run('included')),[2]);
  popup.event('#preview-btn-all','click');assert.deepEqual(Array.from(popup.run('included')),[1,2,3]);
  popup.event('#preview-btn-none','click');assert.deepEqual(Array.from(popup.run('included')),[]);
});

test('standalone zoom buttons clamp the actual view state and fit requests a fresh fit',()=>{
  const h=harness('preview.js');h.run('postState={zoom:1,pageIdx:0,sidecar:{pages:[{page:1,paragraphs:[]}]}};showPostPage=async()=>{};wirePostToolbar();');
  h.event('#preview-zoom-in','click');assert.equal(h.run('postState.zoom'),1.25);
  for(let i=0;i<30;i++)h.event('#preview-zoom-in','click');assert.equal(h.run('postState.zoom'),4);
  for(let i=0;i<30;i++)h.event('#preview-zoom-out','click');assert.equal(h.run('postState.zoom'),0.25);
  h.event('#preview-zoom-fit','click');assert.equal(h.run('postState.needsFit'),true);
});

test('a sparse built-in profile resets omitted filters and exclusions instead of inheriting the previous profile',()=>{
  const h=harness();
  h.run(`applyPreprocessToUI({removeStamps:true,tableDetect:true,figureDetect:true,stampDetect:true,autoCrop:true,clahe:true,adaptiveC:0,denoiseLevel:29,upscale:2});
    applyAnonymizeToUI({enabled:true,name:false,phone:false});
    document.querySelector('#hf-header-first-only').checked=true;
    document.querySelector('#remove-detected-hf').checked=true;
    document.querySelector('#docling-ocr-backend').value='tesseract';
    applyProfileSettings({formats:['txt','docx','pdf'],docxLevel:1,spell:true,excludeHF:true,headerPct:4,footerPct:4,preprocess:{enabled:true,autoRotate:true,deskew:true,denoise:true,binarize:true,dpi:300}});`);
  const p=plain(h.run('currentProfileSettings()'));
  for(const key of ['removeStamps','tableDetect','figureDetect','stampDetect','autoCrop','clahe']) assert.equal(p.preprocess[key],false,key);
  assert.equal(p.preprocess.adaptiveC,15);assert.equal(p.preprocess.denoiseLevel,5);assert.equal(p.preprocess.upscale,1);
  assert.equal(p.hfHeaderFirstOnly,false);assert.equal(p.removeDetectedHF,false);assert.equal(p.doclingOcrBackend,'auto');
  assert.equal(p.anonymize.enabled,false);assert.equal(p.anonymize.name,true);assert.equal(p.anonymize.phone,true);
});

test('saving and applying a complete profile restores the exact job settings, including false and zero',async()=>{
  const h=harness();
  h.document.querySelector('#engine-select').innerHTML='<option value="tesseract">Tesseract</option><option value="docling" selected>Docling</option>';
  h.run(`applyPreprocessToUI({enabled:false,adaptiveC:0,removeStamps:true,tableDetect:true,duplexRotate:'odd180',dpi:450});
    applyAnonymizeToUI({enabled:true,name:false,name_mode:'rules',phone:false});
    applyFormatsToUI(['html','json','pdf']);
    document.querySelector('#docling-ocr-backend').value='rapidocr';
    document.querySelector('#header-pct').value='0';
    document.querySelector('#hf-footer-first-only').checked=true;
    document.querySelector('#language-custom-input').value='ron+deu';
    selectedLayoutTemplateId='layout-fixture';`);
  const expected=plain(h.run('currentProfileSettings()'));
  h.window.prompt=()=> 'Saved fixture';
  let saved;
  h.context.bridge.save_profile=async(name,settings)=>{saved=plain(settings);return {ok:true,profiles:{[name]:saved}};};
  await h.run('saveCurrentProfile()');
  assert.deepEqual(saved,expected);
  h.run('applyProfileSettings({});');
  h.document.querySelector('#profile-select').value='Saved fixture';
  h.run('loadSelectedProfile();');
  assert.deepEqual(plain(h.run('currentProfileSettings()')),expected);
});

test('Windows hides an unusable Docling Apple backend and reports imported selection fallback',()=>{
  const h=harness();let warning='';h.context.reportWarning=message=>{warning=message;};
  h.run(`showWarning=reportWarning; productInfo=normalizeProductInfo({osNativeLabel:'Windows OCR'});
    document.querySelector('#docling-ocr-backend').value='os_native'; updateEngineHint();`);
  assert.equal(h.document.querySelector('#docling-ocr-backend option[value="os_native"]').disabled,true);
  assert.equal(h.document.querySelector('#docling-ocr-backend').value,'auto');
  assert.match(warning,/macOS/);
  h.run(`productInfo=normalizeProductInfo({osNativeLabel:'Apple Vision'}); updateEngineHint();`);
  assert.equal(h.document.querySelector('#docling-ocr-backend option[value="os_native"]').disabled,false);
});

test('Accept applies to the word, Ignore applies to one occurrence, and dictionary failure remains suspect',async()=>{
  const h=harness('preview.js');h.window.getSelection=()=>({toString:()=>''});
  h.run(`postState={pageIdx:0,activeWordId:'w1',sidecar:{pages:[
    {words:[{id:'w1',text:'termen',confidence:20},{id:'w2',text:'altul',confidence:20}]},
    {words:[{id:'w3',text:'termen',confidence:20}]}]}};
    postState.currentPage=postState.sidecar.pages[0];goToSuspect=async()=>{};`);
  await h.run('ignoreActiveSuspect()');
  assert.deepEqual(plain(h.run('collectSuspects().map(w=>w.wordId)')),['w2','w3']);
  h.run('_ignoredSuspects.clear();');await h.run('acceptActiveSuspect()');
  assert.deepEqual(plain(h.run('collectSuspects().map(w=>w.wordId)')),['w2']);
  h.run('_acceptedWords.clear();');
  const requested=[];h.context.bridge.add_user_dictionary_word=async word=>{requested.push(word);return {ok:false,error:'write failed'};};
  await h.run('addActiveWordToDictionary()');
  assert.equal(h.run('collectSuspects().length'),3);assert.equal(h.document.querySelector('#preview-add-word').textContent,'Eroare');
  h.context.bridge.add_user_dictionary_word=async word=>{requested.push(word);return {ok:true};};
  await h.run('addActiveWordToDictionary()');
  assert.deepEqual(requested,['termen','termen']);assert.deepEqual(plain(h.run('collectSuspects().map(w=>w.wordId)')),['w2']);
});
