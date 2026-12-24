import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {webcrypto} from 'node:crypto';
import {parseHTML} from 'linkedom';
import {inverseAffine, mapNormalizedRegion, updateRegionBounds, tableGridSegment, tableGridPercentAtPoint} from '../src/geometry-utils.mjs';

const plain = value => JSON.parse(JSON.stringify(value));
function close(actual, expected, eps=1e-8) {
  if (Array.isArray(expected)) {
    assert.equal(actual.length, expected.length);
    expected.forEach((value,index) => close(actual[index],value,eps));
  } else assert.ok(Math.abs(actual-expected) <= eps, `${actual} != ${expected}`);
}
const rect = region => ['x','y','w','h'].map(key => region[key]);
const rotations = [
  [90, [[0,-1,120],[1,0,0],[0,0,1]], [120,200], [60,30,25,20]],
  [180, [[-1,0,200],[0,-1,120],[0,0,1]], [200,120], [50,60,20,25]],
  [270, [[0,1,0],[-1,0,200],[0,0,1]], [120,200], [15,50,25,20]],
];
const canonical = {type:'table',source:'manual',x:30,y:15,w:20,h:25,rows:2,cols:2,rowLines:[0,35,100],colLines:[0,65,100]};
const skew = {source_size:[240,200],processed_size:[329,392],source_to_processed:[[0.0611,-1.7489,348],[1.7489,0.0611,-24],[0,0,1]]};

for (const [degrees,matrix,size,expected] of rotations) {
  test(`non-square page regions survive ${degrees} degree display rotation`, () => {
    const geometry = {source_size:[200,120],processed_size:size,source_to_processed:matrix};
    const mapped = mapNormalizedRegion(canonical,geometry);
    close(rect(mapped), expected);
    const restored = mapNormalizedRegion(mapped,geometry,true);
    close(rect(restored), rect(canonical));
    assert.deepEqual(restored.rowLines,canonical.rowLines);
    assert.deepEqual(restored.colLines,canonical.colLines);
  });
}

test('crop + deskew + upscale round trips use the polygon, avoiding envelope growth', () => {
  let region = {...canonical};
  for (let i=0;i<30;i++) region = mapNormalizedRegion(mapNormalizedRegion(region,skew),skew,true);
  close(rect(region),rect(canonical));
  close(region.quad,[[30,15],[50,15],[50,40],[30,40]]);
});

test('invalid transforms are rejected and real rectangle edits invalidate stale polygons', () => {
  assert.throws(() => inverseAffine([[1,0,0],[0,0,0],[0,0,1]]));
  assert.throws(() => inverseAffine([[1,0,0],[0,1,0],[1,0,1]]));
  assert.throws(() => mapNormalizedRegion(canonical,{...skew,source_size:[0,200]}));
  assert.throws(() => mapNormalizedRegion({...canonical,quad:[[1,2]]},skew));
  const region = {...canonical,quad:[[30,15],[50,15],[50,40],[30,40]]};
  assert.equal(updateRegionBounds(region,{x:30,y:15}),false);
  assert.ok(region.quad);
  assert.equal(updateRegionBounds(region,{x:31}),true);
  assert.equal(region.quad,undefined);
});

function harness() {
  const {document,window} = parseHTML('<html><body><div id="main-preview-result-body"></div><div id="warning"></div></body></html>');
  window.Element.prototype.setPointerCapture = () => {};
  const storage = new Map();
  const context = vm.createContext({document,window,console,crypto:webcrypto,setTimeout:()=>1,clearTimeout:()=>{},
    localStorage:{getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value)}});
  const strip = code => code.replace(/^import[\s\S]*?from ['"][^'"]+['"];\s*/gm,'').replace(/^export /gm,'');
  for (const name of ['geometry-utils.mjs','editor-utils.mjs','main.js']) {
    const code = readFileSync(new URL(`../src/${name}`,import.meta.url),'utf8');
    vm.runInContext(strip(code).replace(/\ninit\(\);\s*$/,''),context);
  }
  const run = code => vm.runInContext(code,context);
  const saved = {preprocess:[],anon:[]};
  context.bridge = {
    save_preprocess_regions:async (...args) => {saved.preprocess.push(plain(args[2]));return {ok:true};},
    save_anon_boxes:async (...args) => {saved.anon.push(plain(args[2]));return {ok:true};},
    load_anon_boxes:async () => ({ok:true,boxes:[{...canonical,label:'old label'}]}),
  };
  run('api=bridge; setStatus=()=>{}; showWarning=()=>{}; applyManualLabelsToOcrText=()=>{};');
  const stage = document.createElement('div');
  stage.className='inline-preview-stage';
  stage.getBoundingClientRect=()=>({left:0,top:0,width:200,height:100});
  document.querySelector('#main-preview-result-body').appendChild(stage);
  Object.assign(context,{stage,geometry:skew,manual:[plain(canonical)]});
  function event(el,type,x=50,y=20) {
    const ev=new window.Event(type,{bubbles:true});
    Object.assign(ev,{clientX:x,clientY:y,pointerId:1});
    el.dispatchEvent(ev);
  }
  return {context,document,run,saved,storage,stage,event,flush:()=>run('flushManualSidecarSaves()')};
}

test('preprocess overlay persists original coordinates after type confirmation and a stationary click', async () => {
  const h=harness();
  h.run('addPreprocessRegionsOverlay(stage,"source.pdf",1,{},manual,geometry)');
  const expected=mapNormalizedRegion(canonical,skew);
  let box=h.stage.querySelector('.editable-region');
  close(parseFloat(box.style.left),expected.x);
  h.event(box.querySelector('.region-type-button'),'click');
  await h.flush();
  close(rect(h.saved.preprocess.at(-1)[0]),rect(canonical));
  box=h.stage.querySelector('.editable-region');
  h.event(box,'pointerdown');h.event(box,'pointermove');h.event(box,'pointerup');
  await h.flush();
  close(rect(h.saved.preprocess.at(-1)[0]),rect(canonical));
  close(h.saved.preprocess.at(-1)[0].quad,[[30,15],[50,15],[50,40],[30,40]]);
});

test('preprocess drag replaces the previous quad, and deleted regions stay deleted on refresh', async () => {
  const h=harness();
  h.run('addPreprocessRegionsOverlay(stage,"source.pdf",1,{},manual,geometry)');
  const box=h.stage.querySelector('.editable-region');
  const original=mapNormalizedRegion(canonical,skew);
  h.event(box,'pointerdown');h.event(box,'pointermove',60,25);h.event(box,'pointerup',60,25);
  await h.flush();
  const moved={...original,x:original.x+5,y:original.y+5};delete moved.quad;
  close(h.saved.preprocess.at(-1)[0].quad,mapNormalizedRegion(moved,skew,true).quad);
  h.event(h.stage.querySelector('.anon-del'),'click');await h.flush();
  assert.deepEqual(h.saved.preprocess.at(-1),[]);
  h.stage.replaceChildren();
  h.run('addPreprocessRegionsOverlay(stage,"source.pdf",1,{tables:manual},manual,geometry)');
  assert.equal(h.stage.querySelectorAll('.editable-region').length,0);
});

test('preprocess resize persists the new rectangle instead of the old polygon', async () => {
  const h=harness();
  h.run('addPreprocessRegionsOverlay(stage,"source.pdf",1,{},manual,geometry)');
  const handle=h.stage.querySelector('.anon-resize.bottom-right');
  const original=mapNormalizedRegion(canonical,skew);
  h.event(handle,'pointerdown');h.event(handle,'pointermove',60,25);h.event(handle,'pointerup',60,25);
  await h.flush();
  const resized={...original,w:original.w+5,h:original.h+5};delete resized.quad;
  close(h.saved.preprocess.at(-1)[0].quad,mapNormalizedRegion(resized,skew,true).quad);
});

test('anonymization labels preserve geometry, resizing changes it, and deletion survives reload', async () => {
  const h=harness();
  await h.run('addAnonymizationOverlay(stage,"source.pdf",1,geometry)');
  const label=h.stage.querySelector('.anon-label-input');label.value='new label';h.event(label,'input');
  await h.flush();
  close(rect(h.saved.anon.at(-1)[0]),rect(canonical));
  assert.equal(h.saved.anon.at(-1)[0].label,'new label');
  const handle=h.stage.querySelector('.anon-resize.bottom-right');
  h.event(handle,'pointerdown');h.event(handle,'pointermove',60,25);h.event(handle,'pointerup',60,25);
  await h.flush();
  const displayed=mapNormalizedRegion(canonical,skew);
  const resized={...displayed,w:displayed.w+5,h:displayed.h+5};delete resized.quad;
  close(h.saved.anon.at(-1)[0].quad,mapNormalizedRegion(resized,skew,true).quad);
  h.event(h.stage.querySelector('.anon-del'),'click');await h.flush();
  assert.deepEqual(h.saved.anon.at(-1),[]);
  h.stage.replaceChildren();
  await h.run('addAnonymizationOverlay(stage,"source.pdf",1,geometry)');
  assert.equal(h.stage.querySelectorAll('.anon-box').length,0);
});

test('cropped-away detections do not become phantom editable boxes', () => {
  const h=harness();
  assert.equal(h.run('_detectedRegionsToEditable({tables:[{x:0,y:20,w:0,h:10}]}).length'),0);
});

test('rotated table row dividers display vertically and drag in original selection axes', async () => {
  const h=harness();
  h.context.geometry={source_size:[200,120],processed_size:[120,200],source_to_processed:rotations[0][1]};
  h.run('addPreprocessRegionsOverlay(stage,"source.pdf",1,{},manual,geometry)');
  const line=h.stage.querySelector('.table-grid-line.row');
  close(Number(line.getAttribute('x1')),65);
  close(Number(line.getAttribute('x2')),65);
  close(Number(line.getAttribute('y1')),0);
  close(Number(line.getAttribute('y2')),100);
  h.event(line,'pointerdown',152.5,40);
  h.event(line,'pointermove',145,40);
  h.event(line,'pointerup',145,40);
  await h.flush();
  close(h.saved.preprocess.at(-1)[0].rowLines,[0,50,100]);
  close(rect(h.saved.preprocess.at(-1)[0]),rect(canonical));
});

test('deskewed grid drag coordinates follow both transformed axes', () => {
  const region=mapNormalizedRegion(canonical,skew);
  for (const axis of ['row','col']) {
    const endpoints=tableGridSegment(region,axis,37);
    const midpoint=endpoints[0].map((value,i)=>(value+endpoints[1][i])/2);
    close(tableGridPercentAtPoint(region,axis,midpoint),37);
  }
});

test('editing OCR text retains source quadrilateral until the bounding box changes', () => {
  const h=harness();
  const root=h.document.createElement('div');
  root.innerHTML='<p data-para-id="word">edited text</p>';
  const original={id:'word',text:'before',bbox:[10,20,30,40],bbox_quad:[[10,20],[39,21],[40,60],[11,59]],confidence:92};
  Object.assign(h.context,{root,original});
  let result=h.run('collectEditorParagraphs(root,[original])[0]');
  assert.deepEqual(plain(result.bbox_quad),original.bbox_quad);
  assert.equal(result.confidence,92);
  root.firstElementChild.dataset.bbox='[11,20,30,40]';
  result=h.run('collectEditorParagraphs(root,[original])[0]');
  assert.equal(result.bbox_quad,undefined);
  assert.deepEqual(plain(result.bbox),[11,20,30,40]);
});

test('explicit detector refresh displays new suggestions alongside confirmed zones without duplicates',()=>{
  const h=harness();
  h.context.detected={tables:[{x:30,y:15,w:20,h:25},{x:60,y:65,w:20,h:15}]};
  h.run('addPreprocessRegionsOverlay(stage,"source.pdf",1,detected,manual,null,true)');
  assert.equal(h.stage.querySelectorAll('.editable-region').length,2);
  h.stage.__clearPreprocessRegions();
  h.stage.replaceChildren();
  h.run('addPreprocessRegionsOverlay(stage,"source.pdf",1,detected,manual,null)');
  assert.equal(h.stage.querySelectorAll('.editable-region').length,0);
  h.stage.replaceChildren();
  h.run('addPreprocessRegionsOverlay(stage,"source.pdf",1,detected,[],null,true)');
  assert.equal(h.stage.querySelectorAll('.editable-region').length,2);
});
