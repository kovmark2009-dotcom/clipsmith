const $ = s => document.querySelector(s);
const STEPS = ["Ingest","Transcribe","Find moments","AI score","Reframe & render"];
const STAGE2STEP = {download:0,ingest:0,audio:0,transcribe:1,energy:2,scenes:2,candidates:2,score:3,editor:3,metadata:3,render:4,done:5};
let uploadedPath = null, currentJob = null, pollTimer = null, trimOffset = 0;
let jobBusy = false, jobHook = null;   // a queued run waits on jobHook when the job ends
let pendingSpikes = null;   // live mode: [[t0,t1],…] windows to clip instead of searching

function parseTime(s){ s=(s||'').trim(); if(!s) return null;
  if(!/^(\d+(\.\d+)?|\d{1,2}(:\d{1,2}){1,2}(\.\d+)?)$/.test(s)) return NaN;
  return s.split(':').reduce((a,p)=>a*60+parseFloat(p),0); }

/* theme — the saved choice is already applied by the inline script in <head> */
$('#themeBtn').onclick = () => {
  /* dark is the default look; the toggle only ever flips between the two
     explicit choices, so a fresh page with no saved preference starts dark */
  const cur = document.documentElement.dataset.theme || 'dark';
  const next = cur==='light'?'dark':'light';
  document.documentElement.dataset.theme = next;
  try{ localStorage.setItem('cs-theme', next); }catch(e){}
};

function toast(msg){ const t=$('#toast'); t.textContent=msg; t.classList.add('show'); clearTimeout(t._t); t._t=setTimeout(()=>t.classList.remove('show'),2600); }
function show(id){
  ['heroSec','pickSec','liveSec','runSec','resSec','libSec'].forEach(s=>$('#'+s).classList.toggle('hidden', s!==id));
  $('#err').classList.add('hidden');
  // a hidden iframe keeps pulling a live stream off the network, so once the
  // session is over we drop it as soon as the live panel leaves the screen
  if(id!=='liveSec' && $('#lpFrame') && (!liveState || liveState.status!=='watching')) lpStop();
  // the buffer view must not keep playing audio in another tab
  if(id!=='liveSec'){ const tv=$('#tvVideo'); if(tv && !tv.paused) tv.pause(); }
  // same for the library grid — a hidden <video> would keep its audio going
  if(id!=='libSec') document.querySelectorAll('#libGrid video').forEach(v=>{ if(!v.paused) v.pause(); });
  window.scrollTo({top:0,behavior:'smooth'});
}
function fail(msg){ clearInterval(runTick); $('#ring') && $('#ring').classList.remove('stalled');
  $('#err').textContent='⚠ '+msg; $('#err').classList.remove('hidden'); $('#go').disabled=false; $('#go').textContent='Get clips ✂';
  jobBusy = false; endJob('error'); }

/* A run ending is the only signal a queued batch has that it may start the next
   one, so every exit path — finished, failed, or refused before it started — has
   to say so exactly once. The hook clears itself for that reason. */
function endJob(kind){ const h = jobHook; jobHook = null; if(h) h(kind); }

/* file upload */
$('#drop').onclick = () => $('#file').click();
$('#drop').ondragover = e => { e.preventDefault(); $('#drop').classList.add('over'); };
$('#drop').ondragleave = () => $('#drop').classList.remove('over');
$('#drop').ondrop = e => { e.preventDefault(); $('#drop').classList.remove('over'); if(e.dataTransfer.files[0]) uploadFile(e.dataTransfer.files[0]); };
/* The dropzone is small; the page isn't. Drag a file anywhere and the whole
   screen becomes the target. The overlay is visual only (pointer-events:none),
   and the window drop stands down for anything the dropzone already handled. */
let dragDepth = 0;
const hasFiles = e => e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files');
window.addEventListener('dragenter', e => { if(!hasFiles(e)) return; dragDepth++; $('#dropOver').classList.remove('hidden'); });
window.addEventListener('dragover', e => { if(hasFiles(e)) e.preventDefault(); });
window.addEventListener('dragleave', () => { if(--dragDepth <= 0){ dragDepth = 0; $('#dropOver').classList.add('hidden'); } });
window.addEventListener('drop', e => {
  if(!hasFiles(e) || e.defaultPrevented) return;
  e.preventDefault(); dragDepth = 0; $('#dropOver').classList.add('hidden');
  if(e.dataTransfer.files[0]) uploadFile(e.dataTransfer.files[0]);
});
$('#file').onchange = e => { if(e.target.files[0]) uploadFile(e.target.files[0]); };
async function uploadFile(f){
  toast('Uploading '+f.name+'…');
  const fd = new FormData(); fd.append('file', f);
  try{
    const r = await fetch('/api/upload',{method:'POST',body:fd}); const j = await r.json();
    if(!r.ok) throw new Error(j.detail||'upload failed');
    uploadedPath = j.path; $('#src').value=''; $('#drop').innerHTML='✅ <b>'+f.name+'</b> ready — click to change';
  }catch(err){ toast('Upload failed: '+err.message); }
}

/* load models — and use the same call to tell you in the header whether the
   model server is up, because "it produced no clips" and "LM Studio was
   never started" look identical from the progress bar */
function brainState(ok, txt, tip){
  const b = $('#brain'); if(!b) return;
  b.classList.toggle('ok', ok === true);
  b.classList.toggle('bad', ok === false);
  $('#brainTxt').textContent = txt;
  b.title = tip;
}
async function loadModels(){
  brainState(null, 'checking the model server…', 'Asking the local model server what it has loaded.');
  try{
    const j = await (await fetch('/api/models')).json();
    const sel = $('#model'); sel.innerHTML='';
    (j.models||[]).forEach(m=>{ const o=document.createElement('option'); o.value=o.textContent=m; if(m===j.default) o.selected=true; sel.appendChild(o); });
    if(j.ok){
      brainState(true, (j.default||'').split('/').pop(),
                 `LM Studio at ${j.base_url} · ${(j.models||[]).length} model(s) loaded · click to re-check`);
    }else{
      brainState(false, 'model server offline',
                 `${j.base_url} did not answer.\nStart LM Studio's server, then click here.\n\n${j.error||''}`);
      toast('LM Studio not reachable — start its server');
    }
  }catch(e){
    $('#model').innerHTML='<option>qwen/qwen3.8-27b</option>';
    brainState(false, 'model server unreachable', 'ClipSmith could not ask the model server. Click to retry.');
  }
}
$('#brain').onclick = loadModels;
loadModels();
jobHist();                      // recent runs live on the home screen too
try{ $('#src').focus({preventScroll:true}); }catch(e){}   // the URL box is the first thing to touch

/* run: Get clips → probe source → section picker → begin job */
$('#go').onclick = startRun;
$('#src').addEventListener('keydown', e=>{ if(e.key==='Enter') startRun(); });
let pick = {src:null, duration:null, from:0, to:0, token:null, thumbs:0};

async function startRun(){
  const src = uploadedPath || $('#src').value.trim();
  if(!src){ toast('Add a URL, file path, or drop a video'); return; }
  $('#go').disabled=true; $('#go').textContent='Checking…'; $('#err').classList.add('hidden');
  try{
    const r = await fetch('/api/probe',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({src})});
    const j = await r.json();
    if(!r.ok) throw new Error(typeof j.detail==='string'? j.detail : 'could not read source');
    openPicker(src, j);
  }catch(err){ fail(err.message); }
}

function openPicker(src, j){
  pick = {src, duration:j.duration||null, from:0, to:j.duration||0, token:j.preview_token};
  $('#pickTitle').textContent = j.title || '';
  $('#pickDur').textContent = pick.duration? fmt(pick.duration)+' long' : 'length unknown';
  const v = $('#pickVid');
  if(pick.token){ v.src='/api/preview/'+pick.token; $('#pickVidWrap').classList.remove('hidden'); }
  else { v.removeAttribute('src'); v.load(); $('#pickVidWrap').classList.add('hidden'); }
  $('#tl').classList.toggle('hidden', !pick.duration);
  $('#pickNote').textContent = pick.duration? 'Drag the handles, type exact times, or mark from the playhead.'
                                            : 'Length unknown — type From/To manually (4800, 80:00 or 1:20:00).';
  $('#strip').innerHTML=''; pick.thumbs=0; hideFrame();
  resetFraming();
  renderTicks();
  if(pick.duration){ syncInputs(); renderBar(); } else { $('#pickFrom').value=''; $('#pickTo').value=''; }
  if(pick.token) loadThumbs(pick.token);
  show('pickSec'); $('#go').disabled=false; $('#go').textContent='Get clips ✂';
}

function renderTicks(){
  document.querySelectorAll('#tl .tick,#tl .ticklabel').forEach(n=>n.remove());
  if(!pick.duration) return;
  for(let q=1;q<4;q++){
    const t=document.createElement('div'); t.className='tick'; t.style.left=(q*25)+'%'; $('#tl').prepend(t);
    const l=document.createElement('div'); l.className='ticklabel'; l.style.left=(q*25)+'%'; l.textContent=fmt(pick.duration*q/4); $('#tl').prepend(l);
  }
}
function pct(v){ return pick.duration? Math.min(100,Math.max(0,v/pick.duration*100)) : 0; }

async function loadThumbs(token, tries){
  try{
    const j = await (await fetch(`/api/thumbs/${token}`)).json();
    if(j.ready){
      pick.thumbs = j.count;
      document.querySelectorAll('#tl .tick,#tl .ticklabel').forEach(n=>n.remove());
      const s=$('#strip'); s.innerHTML='';
      for(let i=0;i<j.count;i++){ const im=document.createElement('img');
        im.src=`/api/thumbs/${token}/${i}`; im.loading='lazy'; im.alt=''; s.appendChild(im); }
    } else if(!j.failed && (tries||0)<120){ setTimeout(()=>loadThumbs(token,(tries||0)+1), 1000); }
  }catch(e){ /* strip stays hidden; bar still works */ }
}
function showFrame(t){
  if(!pick.thumbs) return;
  const iv = pick.duration/pick.thumbs;
  const idx = Math.max(0, Math.min(pick.thumbs-1, Math.floor(t/iv)));
  $('#fprevImg').src = `/api/thumbs/${pick.token}/${idx}`;
  $('#fprevT').textContent = fmt(t);
  $('#fprev').style.left = Math.min(88, Math.max(12, pct(t)))+'%';
  $('#fprev').style.transform = 'translateX(-50%)';
  $('#fprev').style.display = 'block';
}
function hideFrame(){ $('#fprev').style.display='none'; }
function renderBar(){
  $('#tlSel').style.left=pct(pick.from)+'%'; $('#tlSel').style.width=(pct(pick.to)-pct(pick.from))+'%';
  $('#hFrom').style.left=pct(pick.from)+'%'; $('#hTo').style.left=pct(pick.to)+'%';
  $('#tipFrom').textContent=fmt(pick.from); $('#tipTo').textContent=fmt(pick.to);
}
function syncInputs(){ $('#pickFrom').value=fmt(pick.from); $('#pickTo').value=fmt(pick.to); }

let dragging=null;
function barTime(e){ const r=$('#tl').getBoundingClientRect(); return Math.min(1,Math.max(0,(e.clientX-r.left)/r.width))*pick.duration; }
$('#tl').addEventListener('pointerdown', e=>{
  if(!pick.duration) return;
  const t=barTime(e);
  dragging = Math.abs(t-pick.from)<=Math.abs(t-pick.to)? 'from':'to';
  $('#tl').setPointerCapture(e.pointerId); moveDrag(t); showFrame(t);
});
$('#tl').addEventListener('pointermove', e=>{ const t=barTime(e);
  if(dragging) moveDrag(t);
  showFrame(t); });
$('#tl').addEventListener('pointerup', ()=>{ if(dragging){ dragging=null; hideFrame(); const v=$('#pickVid');
  if(pick.token){ try{ v.currentTime=pick.from; }catch(_){} } sectionChanged(); } });
$('#tl').addEventListener('pointerleave', ()=>{ if(!dragging) hideFrame(); });
function moveDrag(t){
  if(dragging==='from') pick.from=Math.max(0, Math.min(t, pick.to-5));
  else pick.to=Math.min(pick.duration, Math.max(t, pick.from+5));
  syncInputs(); renderBar();
}
$('#setFrom').onclick=()=>{ const c=$('#pickVid').currentTime; if(pick.duration&&isFinite(c)){ pick.from=Math.min(c, pick.to-5); syncInputs(); renderBar(); sectionChanged(); } };
$('#setTo').onclick=()=>{ const c=$('#pickVid').currentTime; if(pick.duration&&isFinite(c)){ pick.to=Math.max(c, pick.from+5); syncInputs(); renderBar(); sectionChanged(); } };
/* I / O set the in and out points at the playhead — quicker than dragging handles */
document.addEventListener('keydown', e => {
  if($('#pickSec').classList.contains('hidden')) return;
  const t = e.target; if(t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
  if(e.key === 'i' || e.key === 'I') $('#setFrom').click();
  else if(e.key === 'o' || e.key === 'O') $('#setTo').click();
});
['pickFrom','pickTo'].forEach(id=>$('#'+id).addEventListener('change', ()=>{
  if(!pick.duration) return;
  const f=parseTime($('#pickFrom').value), t=parseTime($('#pickTo').value);
  if(Number.isNaN(f)||Number.isNaN(t)){ toast('Use 4800, 80:00 or 1:20:00'); syncInputs(); return; }
  pick.from=Math.max(0,Math.min(f, pick.duration-5)); pick.to=Math.min(pick.duration,Math.max(t, pick.from+5));
  syncInputs(); renderBar(); sectionChanged();
}));
$('#pickBack').onclick = ()=> show('heroSec');
$('#clipWhole').onclick = ()=> beginJob(pick.src, null, null);
$('#clipSection').onclick = ()=>{
  let tf=pick.from, tt=pick.to;
  if(!pick.duration){
    tf=parseTime($('#pickFrom').value); tt=parseTime($('#pickTo').value);
    if(Number.isNaN(tf)||Number.isNaN(tt)){ toast('Use 4800, 80:00 or 1:20:00'); return; }
    if(tt==null || tf==null){ toast('Enter both From and To'); return; }
    if(tt<=tf){ toast('"To" must be after "From"'); return; }
  } else if(tf<=0.5 && tt>=pick.duration-0.5){
    return beginJob(pick.src, null, null);   // whole thing selected → skip the trim step
  }
  if(tt-tf<10){ toast('Section is under 10 s — too short to clip'); return; }
  beginJob(pick.src, tf, tt);
};

/* framing: face tracking vs manual region box vs facecam+gameplay split */
let reframeMode = 'face', regionBox = null, regionReady = false;
let faceBox = null, gameBox = null, frameUrl = null;
let frameReq = 0, frameLoading = false, pendingRefresh = false, frameRefreshT = null;
const FRAME_NOTE = {
  face:'Follows whoever is talking. On <b>gaming / stream</b> content it also <b>finds your facecam by itself</b> and stacks it over the gameplay — no drawing needed.',
  action:'Watches the <b>pixel motion</b> and pans the 9:16 window to wherever the action is — fights, cars, plays, crowd shots. It\'s a manual region that picks itself: nothing to draw, and the crop glides instead of snapping.',
  region:'Drag a 9:16 box on the frame below — every clip crops exactly that area, no tracking.',
  split:'Face cam on top ⅓, gameplay on bottom ⅔. You can leave the boxes as-is — Auto framing finds the facecam by itself; draw only to override.'
};
function setReframeMode(m){
  reframeMode = m;
  document.querySelectorAll('#reframeSeg button,#reframeSeg2 button')
    .forEach(b=>b.classList.toggle('on', b.dataset.mode===m));
  $('#regionWrap').classList.toggle('hidden', m!=='region');
  $('#splitWrap').classList.toggle('hidden', m!=='split');
  $('#frameNote').innerHTML = FRAME_NOTE[m]||'';
  if(m==='region' || m==='split'){ if(!frameUrl) loadRegionFrame(); else applyFrame(); }
}
document.querySelectorAll('#reframeSeg button,#reframeSeg2 button').forEach(b=> b.onclick = () => setReframeMode(b.dataset.mode));
setReframeMode('face');

/* the framing frames follow the picked section: re-grab at the new midpoint
   (debounced — for URLs each grab downloads a slice, so only on commit) */
function sectionChanged(){
  if(reframeMode!=='region' && reframeMode!=='split') return;
  if(frameLoading){ pendingRefresh = true; return; }
  clearTimeout(frameRefreshT);
  frameRefreshT = setTimeout(refreshFrame, 600);
}
async function refreshFrame(){
  if(!frameUrl) return;
  const t = pick.duration ? (pick.from+pick.to)/2 : 0;
  const tok = ++frameReq;
  const stages = reframeMode==='split' ? ['#s1stage','#s2stage'] : ['#rstage'];
  stages.forEach(s=>$(s).classList.add('busy'));
  try{
    const r = await fetch('/api/frame',{method:'POST',headers:{'Content-Type':'application/json'},
                                        body:JSON.stringify({src:pick.src, time:t})});
    if(!r.ok) throw new Error('frame failed');
    const url = URL.createObjectURL(await r.blob());
    if(tok!==frameReq) return;                       // a newer section won the race
    frameUrl = url;
    stages.forEach(s=>$(s).classList.remove('busy'));
    applyFrame();                                    // repaint frames; boxes keep their spots
    toast('Framing frame moved to the new section');
  }catch(err){
    if(tok!==frameReq) return;
    stages.forEach(s=>$(s).classList.remove('busy'));
    toast('Could not refresh the framing frame — keeping the old one');
  }
}
async function loadRegionFrame(){
  const t = pick.duration ? (pick.from+pick.to)/2 : 0;
  const tok = ++frameReq;
  const stages = reframeMode==='split' ? ['#s1stage','#s2stage'] : ['#rstage'];
  frameLoading = true;
  stages.forEach(s=>$(s).classList.add('busy'));
  try{
    const r = await fetch('/api/frame',{method:'POST',headers:{'Content-Type':'application/json'},
                                        body:JSON.stringify({src:pick.src, time:t})});
    if(!r.ok){ const j = await r.json().catch(()=>({})); throw new Error(j.detail||'frame failed'); }
    if(tok!==frameReq) return;
    frameUrl = URL.createObjectURL(await r.blob());
    regionReady = true;
    frameLoading = false;
    stages.forEach(s=>$(s).classList.remove('busy'));
    applyFrame();
    if(pendingRefresh){ pendingRefresh = false; sectionChanged(); }   // section moved mid-load
  }catch(err){
    frameLoading = false; pendingRefresh = false;
    stages.forEach(s=>$(s).classList.remove('busy'));
    toast('Could not grab a frame — staying on face tracking');
    setReframeMode('face');
  }
}
function applyFrame(){
  if(!frameUrl) return;
  if(reframeMode==='region'){
    $('#rimg').src = frameUrl;
    if(regionBox) drawBox(); else $('#rimg').onload = defaultBox;
  } else if(reframeMode==='split'){
    if($('#s1img').getAttribute('src')!==frameUrl){ $('#s1img').src=frameUrl; $('#s2img').src=frameUrl; }
    if(!faceBox) faceBox = {x:0.68, y:0.03, w:0.29, h:0.26};   // typical top-right facecam
    if(!gameBox) gameBox = {x:0, y:0, w:1, h:1};
    s1ed.draw(); s2ed.draw();
  }
}
function stageSize(){ const r=$('#rstage').getBoundingClientRect(); return {w:r.width, h:r.height}; }
function defaultBox(){
  const {w,h} = stageSize(); if(!w||!h) return;
  let bw = Math.min(w*0.6, h*0.92*9/16), bh = bw*16/9;
  regionBox = {x:(w-bw)/2/w, y:(h-bh)/2/h, w:bw/w, h:bh/h};
  drawBox();
}
function drawBox(){
  const {w,h} = stageSize(), b = $('#rbox');
  if(!regionBox){ b.classList.add('hidden'); return; }
  b.classList.remove('hidden');
  b.style.left=(regionBox.x*w)+'px'; b.style.top=(regionBox.y*h)+'px';
  b.style.width=(regionBox.w*w)+'px'; b.style.height=(regionBox.h*h)+'px';
}
let rdrag = null;
$('#rstage').addEventListener('pointerdown', e=>{
  if(!regionReady) return;
  const r = $('#rstage').getBoundingClientRect();
  const px = Math.min(r.width, Math.max(0, e.clientX-r.left)), py = Math.min(r.height, Math.max(0, e.clientY-r.top));
  $('#rstage').setPointerCapture(e.pointerId);
  if(e.target.id==='rhd') rdrag = {mode:'resize', sx:px, sy:py, o:{...regionBox}};
  else if(e.target.id==='rbox') rdrag = {mode:'move', sx:px, sy:py, o:{...regionBox}};
  else { rdrag = {mode:'draw', sx:px, sy:py}; regionBox = null; drawBox(); }
});
$('#rstage').addEventListener('pointermove', e=>{
  if(!rdrag) return;
  const r = $('#rstage').getBoundingClientRect(), W = r.width, H = r.height;
  const px = Math.min(W, Math.max(0, e.clientX-r.left)), py = Math.min(H, Math.max(0, e.clientY-r.top));
  if(rdrag.mode==='draw'){
    let bw = Math.max(60, Math.abs(px-rdrag.sx)), bh = bw*16/9;
    if(bh > H){ bh = H; bw = bh*9/16; }
    let x = Math.max(0, Math.min(Math.min(rdrag.sx,px), W-bw));
    let y = Math.max(0, Math.min(Math.min(rdrag.sy,py), H-bh));
    regionBox = {x:x/W, y:y/H, w:bw/W, h:bh/H};
  } else if(rdrag.mode==='move'){
    const o = rdrag.o;
    let x = Math.min(Math.max(0, o.x*W + (px-rdrag.sx)), W-o.w*W);
    let y = Math.min(Math.max(0, o.y*H + (py-rdrag.sy)), H-o.h*H);
    regionBox = {x:x/W, y:y/H, w:o.w, h:o.h};
  } else {
    const o = rdrag.o;
    let bw = Math.max(60, px-o.x*W), bh = bw*16/9;
    bw = Math.min(bw, W-o.x*W);
    if(bh > H-o.y*H){ bh = H-o.y*H; bw = bh*9/16; }
    regionBox = {x:o.x, y:o.y, w:bw/W, h:bh/H};
  }
  drawBox();
});
$('#rstage').addEventListener('pointerup', ()=>{ rdrag = null; });

/* split mode: free-aspect box editor, one instance per stage */
function splitEditor(stageId, boxId, hdId, key){
  const stage = document.getElementById(stageId), box = document.getElementById(boxId);
  let drag = null;
  const get = () => key==='face' ? faceBox : gameBox;
  const set = (v) => { if(key==='face') faceBox = v; else gameBox = v; };
  function draw(){
    const v = get(); if(!v){ box.classList.add('hidden'); return; }
    const r = stage.getBoundingClientRect();
    box.classList.remove('hidden');
    box.style.left=(v.x*r.width)+'px'; box.style.top=(v.y*r.height)+'px';
    box.style.width=(v.w*r.width)+'px'; box.style.height=(v.h*r.height)+'px';
    drawComposite();
  }
  stage.addEventListener('pointerdown', e=>{
    if(!frameUrl || !get()) return;
    const r = stage.getBoundingClientRect();
    const px = Math.min(r.width, Math.max(0, e.clientX-r.left)), py = Math.min(r.height, Math.max(0, e.clientY-r.top));
    stage.setPointerCapture(e.pointerId);
    if(e.target.id===hdId) drag = {mode:'resize', sx:px, sy:py, o:{...get()}};
    else if(e.target.id===boxId) drag = {mode:'move', sx:px, sy:py, o:{...get()}};
    else { drag = {mode:'draw', sx:px, sy:py}; set(null); draw(); }
  });
  stage.addEventListener('pointermove', e=>{
    if(!drag) return;
    const r = stage.getBoundingClientRect(), W = r.width, H = r.height;
    const px = Math.min(W, Math.max(0, e.clientX-r.left)), py = Math.min(H, Math.max(0, e.clientY-r.top));
    if(drag.mode==='draw'){
      let bw = Math.max(50, Math.abs(px-drag.sx)), bh = Math.max(36, Math.abs(py-drag.sy));
      let x = Math.max(0, Math.min(Math.min(drag.sx,px), W-bw));
      let y = Math.max(0, Math.min(Math.min(drag.sy,py), H-bh));
      set({x:x/W, y:y/H, w:bw/W, h:bh/H});
    } else if(drag.mode==='move'){
      const o = drag.o;
      let x = Math.min(Math.max(0, o.x*W + (px-drag.sx)), W-o.w*W);
      let y = Math.min(Math.max(0, o.y*H + (py-drag.sy)), H-o.h*H);
      set({x:x/W, y:y/H, w:o.w, h:o.h});
    } else {
      const o = drag.o;
      let bw = Math.min(Math.max(50, px-o.x*W), W-o.x*W);
      let bh = Math.min(Math.max(36, py-o.y*H), H-o.y*H);
      set({x:o.x, y:o.y, w:bw/W, h:bh/H});
    }
    draw();
  });
  stage.addEventListener('pointerup', ()=>{ drag = null; });
  return {draw};
}
const s1ed = splitEditor('s1stage','s1box','s1hd','face');
const s2ed = splitEditor('s2stage','s2box','s2hd','game');

/* live composite: exactly what the renderer produces — the face box cover-fitted
   into the top third of the 9:16 output, the gameplay box into the bottom two-thirds */
function drawComposite(){
  const cv = $('#compPreview'); if(!cv) return;
  const ctx = cv.getContext('2d'), W = cv.width, H = cv.height;
  ctx.fillStyle = '#000'; ctx.fillRect(0, 0, W, H);
  if(reframeMode!=='split' || !faceBox || !gameBox) return;
  const img = $('#s1img');
  if(!img.getAttribute('src')) return;
  if(!img.complete || !img.naturalWidth){ img.addEventListener('load', drawComposite, {once:true}); return; }
  const iw = img.naturalWidth, ih = img.naturalHeight, third = Math.round(H/3);
  const cover = (bx, dy, dh) => {
    let sx=bx.x*iw, sy=bx.y*ih, sw=bx.w*iw, sh=bx.h*ih;
    if(sw/sh > W/dh){ const nw=sh*W/dh; sx+=(sw-nw)/2; sw=nw; }
    else            { const nh=sw*dh/W; sy+=(sh-nh)/2; sh=nh; }
    ctx.drawImage(img, sx, sy, sw, sh, 0, dy, W, dh);
  };
  cover(faceBox, 0, third);
  cover(gameBox, third, H-third);
  ctx.strokeStyle = 'rgba(255,255,255,.6)'; ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(0, third+0.5); ctx.lineTo(W, third+0.5); ctx.stroke();
}
$('#swapPanels').onclick = ()=>{
  if(!faceBox || !gameBox){ toast('Draw both boxes first'); return; }
  const t = faceBox; faceBox = gameBox; gameBox = t;
  s1ed.draw(); s2ed.draw();
  toast('Swapped — face cam box ↔ gameplay box');
};

window.addEventListener('resize', ()=>{
  if(reframeMode==='region') drawBox();
  if(reframeMode==='split'){ s1ed.draw(); s2ed.draw(); }
});
function resetFraming(){
  reframeMode='face'; regionBox=null; regionReady=false;
  faceBox=null; gameBox=null; frameUrl=null;
  clearTimeout(frameRefreshT); pendingRefresh=false; frameLoading=false; frameReq++;
  setReframeMode('face');
  $('#regionWrap').classList.add('hidden'); $('#splitWrap').classList.add('hidden');
  $('#rimg').removeAttribute('src'); $('#rbox').classList.add('hidden');
  $('#s1img').removeAttribute('src'); $('#s2img').removeAttribute('src');
  $('#s1box').classList.add('hidden'); $('#s2box').classList.add('hidden');
  const cv = $('#compPreview');
  if(cv){ const c = cv.getContext('2d'); c.fillStyle = '#000'; c.fillRect(0, 0, cv.width, cv.height); }
}

function clampArr(b){
  if(!b) return null;
  let w = Math.min(Math.max(b.w, 0.06), 1), h = Math.min(Math.max(b.h, 0.06), 1);
  let x = Math.min(Math.max(b.x, 0), 1-w), y = Math.min(Math.max(b.y, 0), 1-h);
  return [x, y, w, h];
}

function beginJob(src, tf, tt){
  if(!driveQueue) batchClips = null;   // a single run starts a fresh grid
  if(reframeMode==='region' && !regionBox){
    toast('Still grabbing the framing frame — give it a second, then hit Get clips again');
    return;
  }
  if(reframeMode==='split' && (!faceBox || !gameBox)){
    toast('Still grabbing the framing frames — give it a second, then hit Get clips again');
    return;
  }
  $('#go').disabled=true; $('#go').textContent='Working…'; $('#err').classList.add('hidden');
  const body = { src, max_clips:pendingSpikes ? Math.max(+$('#maxClips').value, pendingSpikes.length)
                                               : +$('#maxClips').value,
                 clip_min:+$('#clipMin').value, clip_max:+$('#clipMax').value,
                 whisper:$('#whisper').value, model:$('#model').value||null, emojis:$('#emojis').checked,
                 trim_start:tf, trim_end:tt,
                 reframe_mode:reframeMode,
                 region:(reframeMode==='face'||reframeMode==='action') ? null : clampArr(reframeMode==='split' ? faceBox : regionBox),
                 region2:reframeMode==='split' ? clampArr(gameBox) : null,
                 style:pendingSpikes && $('#style').value==='auto' ? 'gaming' : $('#style').value,
                 spikes:pendingSpikes,
                 res:$('#res').value, auto_zoom:$('#zoom').checked, music:$('#music').checked,
                 cta:$('#cta').value.trim(),
                 // the campaign's watermark, when the rules named one
                 wm_url:(campRules && campRules.wm_url) || null,
                 wm_pos:(campRules && campRules.wm_pos) || null,
                 wm_scale:(campRules && campRules.wm_scale != null) ? +campRules.wm_scale : null,
                 wm_opacity:(campRules && campRules.wm_opacity != null) ? +campRules.wm_opacity : null };
  pendingSpikes = null;   // one-shot: a later normal run must not inherit the windows
  jobBusy = true;
  startRunPanel(src);
  show('runSec');
  fetch('/api/jobs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    .then(async r=>{ const j=await r.json(); if(!r.ok) throw new Error(typeof j.detail==='string'? j.detail : 'could not start');
                     currentJob=j.job_id; poll(); })
    .catch(err=>fail(err.message));
}

/* progress: the backend writes {stage,pct,message,ts} to progress.json and
   promises pct never moves backwards. Everything else here — elapsed, ETA,
   per-stage timings, the stall warning — is measured in the browser, because
   the server has no idea when the UI started looking at it. */
const RING_C = 2 * Math.PI * 46;
const STAGE_LABEL = {download:'Downloading the source', ingest:'Reading the video',
  audio:'Pulling out the audio', transcribe:'Transcribing', energy:'Listening for energy peaks',
  scenes:'Finding the cuts', candidates:'Picking candidate moments', score:'Scoring with the model',
  editor:'Choosing the best', metadata:'Writing titles and tags',
  render:'Reframing and rendering', done:'Finished'};
let runT0 = 0, runTick = null, runTs = 0, runPct = 0, runStep = -1, runStepT = [], runLastMsg = '';

function setRing(p){
  const c = $('#ringVal');
  c.style.strokeDasharray = RING_C;
  c.style.strokeDashoffset = RING_C * (1 - Math.max(0, Math.min(1, p)));
}

function logLine(msg){
  if(!msg || msg === runLastMsg) return;
  runLastMsg = msg;
  const d = document.createElement('div');
  const t = new Date();
  d.innerHTML = `<time>${String(t.getHours()).padStart(2,'0')}:${String(t.getMinutes()).padStart(2,'0')}:${String(t.getSeconds()).padStart(2,'0')}</time><span></span>`;
  d.lastChild.textContent = msg;
  const box = $('#runLog');
  box.appendChild(d);                       // the log is column-reverse: newest ends up on top
  while(box.children.length > 40) box.removeChild(box.firstChild);
}

function startRunPanel(src){
  runT0 = Date.now(); runTs = 0; runPct = 0; runStep = -1; runStepT = []; runLastMsg = '';
  $('#runLog').innerHTML = '';
  const isUrl = /^https?:\/\//i.test(src);
  const nm = isUrl ? (decodeURIComponent(src.replace(/^https?:\/\/[^/]*\//, '').replace(/\?.*$/, '')) || src)
                   : src.split(/[\\/]/).pop();
  $('#runIco').textContent = isUrl ? '🔗' : '🎬';
  $('#runSrc').textContent = nm || src;
  $('#runSrc').title = src;
  $('#runStage').textContent = 'Queued';
  $('#runEta').textContent = '';
  $('#ring').classList.remove('stalled');
  setRing(0); $('#pct').textContent = '0%'; $('#bar').style.width = '0%';
  renderSteps(-1); logLine('Job queued');
  clearInterval(runTick); runTick = setInterval(runClock, 1000); runClock();
}

function runClock(){
  const secs = (Date.now() - runT0) / 1000;
  $('#runElapsed').textContent = fmt(secs);
  // progress.json only updates when a stage moves, so a quiet ts means ffmpeg is
  // grinding on a long pass — say so instead of letting the ring look broken.
  const stalled = runTs > 0 && (Date.now() / 1000 - runTs) > 25;
  $('#ring').classList.toggle('stalled', stalled);
  $('#runEta').textContent = stalled ? ' · this step takes a while, still working'
    : (runPct > 0.05 ? ' · ≈ ' + fmt(secs * (1 / runPct - 1)) + ' left' : '');
}

function renderSteps(active){
  $('#steps').innerHTML = STEPS.map((s,i)=>{
    const cls = i<active?'done':(i===active?'active':'');
    const inner = i<active?'✓':(i===active?'●':i+1);
    const a = runStepT[i], b = runStepT[i+1];
    const dur = (i<active && a && b > a) ? `<span class="dur">${fmt((b-a)/1000)}</span>` : '';
    return `<div class="step ${cls}"><span class="n">${inner}</span><span class="lb">${s}${dur}</span></div>`;
  }).join('');
}

async function poll(){
  try{
    const j = await (await fetch(`/api/jobs/${currentJob}/progress`)).json();
    const p = j.progress||{};
    runPct = Math.max(0, Math.min(1, p.pct||0));
    const pc = (runPct*100).toFixed(0)+'%';
    setRing(runPct); $('#pct').textContent=pc; $('#bar').style.width=pc;
    if(p.ts) runTs = p.ts;
    if(p.message) logLine(p.message);
    const st = STAGE2STEP[p.stage] ?? 0;
    if(st !== runStep){
      runStep = st; if(!runStepT[st]) runStepT[st] = Date.now();
      renderSteps(st);
      const label = STAGE_LABEL[p.stage] || STEPS[Math.min(st, STEPS.length-1)];
      $('#runStage').textContent = label;
      if(st >= 0) logLine('▸ ' + label);
    }
    runClock();
    if(j.status==='running'){ pollTimer=setTimeout(poll,1000); }
    else if(j.status==='done'){
      clearInterval(runTick); runStep = 5; renderSteps(5); setRing(1);
      $('#pct').textContent='100%'; $('#bar').style.width='100%';
      $('#runStage').textContent='Finished'; $('#runEta').textContent='';
      $('#ring').classList.remove('stalled');
      logLine('✓ Done in '+fmt((Date.now()-runT0)/1000));
      jobBusy = false; setTimeout(showResults,500); endJob('done');
    }
    else { clearInterval(runTick); jobBusy = false; fail(j.error||'The run failed. Check the terminal for details.'); }
  }catch(err){ pollTimer=setTimeout(poll,2000); }
}

async function showResults(){
  clearInterval(runTick);
  await ytStatus();
  const j = await (await fetch(`/api/jobs/${currentJob}/result`)).json();
  const clips = j.clips||[];
  for(const c of clips) c._trim = j.trim_start||0;
  // an archive batch keeps every video's clips on one screen instead of replacing
  // them video by video — that is the whole point of "Clip whole"
  if(batchClips) batchClips = batchClips.concat(clips);
  const shown = batchClips || clips;
  lastClips = shown;   // kept so editing a campaign rule can re-mark them in place
  trimOffset = j.trim_start||0;
  let head = batchClips
    ? `${shown.length} clips from the batch so far`
    : `${clips.length} clip${clips.length!==1?'s':''} from a ${fmt(j.video_duration)} video`;
  if(!batchClips && (trimOffset>0 || j.trim_end!=null))
    head += ` · section ${fmt(trimOffset)}–${j.trim_end!=null?fmt(j.trim_end):'end'}`;
  $('#rtitle').textContent = head;
  const za = $('#dlAll');
  if(za){
    if(batchClips) za.classList.add('hidden');          // a batch spans jobs — no single zip
    else { za.href = `/api/jobs/${currentJob}/zip`; za.classList.remove('hidden'); }
  }
  $('#grid').innerHTML = shown.map(card).join('') || '<p style="color:var(--muted)">No clips were produced.</p>';
  campStrip(shown);
  jobHist();
  show('resSec'); $('#go').disabled=false; $('#go').textContent='Get clips ✂';
}

/* Earlier runs stay one click away. The grid holds one run at a time — and a batch
   replaces it video by video — so a strip of finished jobs keeps every earlier
   video's clips downloadable instead of lost behind the newest run. */
async function jobHist(){
  try{
    const j = await (await fetch('/api/jobs')).json();
    const rows = (j.jobs || []).filter(x => x.job_id !== currentJob).slice(0, 12);
    const btns = rows.map(r =>
          `<button class="btn ghost" style="padding:4px 10px;font-size:12px;margin:2px"
             onclick="openJob('${esc(r.job_id)}')" title="${esc(r.video)} — ${r.clips} clips">${esc(r.video)} · ${r.clips}</button>`).join('');
    const box = $('#jobHist');
    if(box){
      box.innerHTML = rows.length ? `<span class="lbl">Earlier runs</span> ` + btns : '';
      box.classList.toggle('hidden', !rows.length);
    }
    const hb = $('#homeHist');
    if(hb){
      hb.innerHTML = rows.length ? `<span class="lbl">Recent runs — click to reopen</span> ` + btns : '';
      hb.classList.toggle('hidden', !rows.length);
    }
  }catch(e){ /* history is a convenience, never an error worth shouting about */ }
}
async function openJob(jid){
  clearInterval(rehookTimer); rehookTimer = null;
  currentJob = jid;
  await showResults();
  jobHist();
  toast('Showing that run\'s clips — download and post work off it');
}

/* ── clip library: every finished clip on disk, sorted by day or creator ──
   The live-session registry is in memory, so without this a clip cut during
   yesterday's watch is invisible after a restart even though its mp4 is still
   on disk. /api/library scans work/ fresh each time — nothing to sync. */
let libRows = [], libSort = 'new', libKind = 'all';

function libOpen(){ show('libSec'); libLoad(); }
async function libLoad(){
  const box = $('#libGrid');
  box.innerHTML = '<p class="pmsg">Scanning the disk…</p>';
  try{
    const j = await (await fetch('/api/library')).json();
    libRows = j.clips || [];
  }catch(e){
    box.innerHTML = '<p class="pmsg">Library scan failed: ' + esc(e.message || e) + '</p>';
    return;
  }
  libRender();
}
function libVisible(){ return libRows.filter(r => libKind === 'all' || r.kind === libKind); }
function libZipHref(extra){
  const q = new URLSearchParams();
  for(const [k, v] of Object.entries(extra)) if(v) q.set(k, v);
  return '/api/library/zip?' + q.toString();
}
function libRender(){
  const rows = libVisible();
  const creators = new Set(rows.map(r => r.creator));
  $('#libCount').textContent = rows.length
    ? `${rows.length} clip${rows.length !== 1 ? 's' : ''} · ${creators.size} creator${creators.size !== 1 ? 's' : ''}`
    : '';
  const za = $('#libZipAll');
  if(rows.length){
    // zip the current view: the kind filter, plus the creator when the view is one
    const extra = {kind: libKind === 'all' ? '' : libKind};
    if(libSort === 'creator' && creators.size === 1) extra.creator = rows[0].creator;
    za.href = libZipHref(extra);
    za.classList.remove('hidden');
  }else za.classList.add('hidden');
  const grid = $('#libGrid');
  if(!rows.length){
    grid.innerHTML = '<p class="pmsg">Nothing saved yet — clip a video or watch a live stream, '
      + 'and the finished clips land here to keep.</p>';
    return;
  }
  if(libSort === 'creator'){
    const groups = {};
    rows.forEach(r => { (groups[r.creator] = groups[r.creator] || []).push(r); });
    grid.innerHTML = Object.entries(groups)
      .sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]))
      .map(([name, rs]) => libGroup(name, rs)).join('');
  }else if(libSort === 'day'){
    // one section per day, newest day first — clips of the same session land
    // together, and each section carries its own "download all" for that day
    const groups = {};
    rows.forEach(r => { (groups[r.date || ''] = groups[r.date || ''] || []).push(r); });
    grid.innerHTML = Object.entries(groups)
      .sort((a, b) => b[0].localeCompare(a[0]))
      .map(([date, rs]) => libDayGroup(date, rs)).join('');
  }else{
    const sorted = [...rows].sort((a, b) => libSort === 'old' ? a.ts - b.ts : b.ts - a.ts);
    grid.innerHTML = '<div class="grid">' + sorted.map(r => libCard(r)).join('') + '</div>';
  }
}
function libGroup(name, rs){
  rs = [...rs].sort((a, b) => b.ts - a.ts);
  const days = [...new Set(rs.map(r => r.date))].sort();
  const span = days.length > 1 ? `${days[0]} → ${days[days.length - 1]}` : (days[0] || '');
  const href = libZipHref({kind: libKind === 'all' ? '' : libKind, creator: name});
  return `<div class="libgroup">
    <div class="fglabel" style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;text-transform:none;letter-spacing:0;font-size:13px">
      <b style="color:var(--text);font-size:14px">👤 ${esc(name)}</b>
      <span>${rs.length} clip${rs.length !== 1 ? 's' : ''}${span ? ' · ' + esc(span) : ''}</span>
      <a class="dl" href="${href}" style="padding:5px 12px;font-size:12px">⬇ Download all</a>
    </div>
    <div class="grid" style="margin-top:10px">${rs.map(r => libCard(r)).join('')}</div>
  </div>`;
}
const DAY_NAMES = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
function dayLabel(s){
  const [y, m, d] = String(s || '').split('-').map(Number);
  if(!y || !m || !d) return 'Undated';
  const dt = new Date(y, m - 1, d);
  // fixed English names: the UI is English even on a machine whose locale
  // would spell the same date out differently
  const name = `${DAY_NAMES[dt.getDay()]}, ${MONTH_NAMES[m - 1]} ${d}, ${y}`;
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const diff = Math.round((today - dt) / 86400000);
  if(diff === 0) return 'Today — ' + name;
  if(diff === 1) return 'Yesterday — ' + name;
  return name;
}
function libDayGroup(date, rs){
  rs = [...rs].sort((a, b) => b.ts - a.ts);
  const href = date ? libZipHref({kind: libKind === 'all' ? '' : libKind, date}) : '';
  return `<div class="libgroup">
    <div class="fglabel" style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;text-transform:none;letter-spacing:0;font-size:13px">
      <b style="color:var(--text);font-size:14px">📅 ${esc(dayLabel(date))}</b>
      <span>${rs.length} clip${rs.length !== 1 ? 's' : ''}</span>
      ${href ? `<a class="dl" href="${href}" style="padding:5px 12px;font-size:12px">⬇ Download all</a>` : ''}
    </div>
    <div class="grid" style="margin-top:10px">${rs.map(r => libCard(r, true)).join('')}</div>
  </div>`;
}
function libCard(r, hideDate){
  const url = '/api/library/clip?id=' + encodeURIComponent(r.id);
  const fname = r.id.split('/').pop();
  const b = r.breakdown || {};
  const own = (r.hashtags || []).map(t => String(t).replace(/^#/, ''));
  const tags = own.map(t => `<span class="tag">#${esc(t)}</span>`).join('');
  const tagStr = own.map(t => '#' + t).join(' ');
  return `<div class="card clip">
    <div class="vwrap">
      <video controls preload="metadata" src="${url}"></video>
      <div class="score" style="--sc:${scoreColor(r.score || 0)};--p:${r.score || 0}">${r.score || 0}<small>/99</small></div>
      <div class="tchip">⏱ ${fmt(r.duration || 0)} · ${r.kind === 'live' ? '🔴 live' : '📼 VOD'}</div>
    </div>
    <div class="cbody">
      <h3 title="${esc(r.source || '')}">${esc(r.title || fname)}</h3>
      <div class="tags" style="margin-top:6px">
        <span class="tag">👤 ${esc(r.creator || '?')}</span>
        ${hideDate ? '' : `<span class="tag">📅 ${esc(r.date || '')}</span>`}
      </div>
      ${r.hook ? `<div class="hookline"><span class="hl">On-screen hook</span><b>${esc(r.hook)}</b></div>` : ''}
      <div class="bd" style="margin-top:8px">
        <div class="m"><span>Hook ${b.hook || 0}</span>${bar(b.hook || 0)}</div>
        <div class="m"><span>Flow ${b.flow || 0}</span>${bar(b.flow || 0)}</div>
        <div class="m"><span>Value ${b.value || 0}</span>${bar(b.value || 0)}</div>
        <div class="m"><span>Trend ${b.trend || 0}</span>${bar(b.trend || 0)}</div>
      </div>
      ${tags ? `<div class="tags" style="margin-top:8px">${tags}</div>` : ''}
      <div class="cfoot">
        <a class="dl" href="${url}" download>⬇ Download</a>
        <button onclick="copyMeta('${encodeURIComponent(r.title || '').replace(/'/g, '%27')}','${encodeURIComponent(tagStr).replace(/'/g, '%27')}')">Copy title</button>
        ${postButtons(fname, r.title || '', tagStr, '', '', r.id)}
      </div>
    </div>
  </div>`;
}
$('#libBtn').onclick = libOpen;
$('#libBack').onclick = () => show('heroSec');
$('#libRefresh').onclick = libLoad;
$('#libSort').onchange = e => { libSort = e.target.value; libRender(); };
document.querySelectorAll('#libChips .chip').forEach(b => b.onclick = () => {
  document.querySelectorAll('#libChips .chip').forEach(x => x.classList.toggle('on', x === b));
  libKind = b.dataset.kind; libRender();
});

function scoreColor(s){ return s>=70?'var(--green)':s>=50?'var(--amber)':'var(--red)'; }
function fmt(sec){ sec=Math.max(0,Math.round(sec||0)); const h=Math.floor(sec/3600), m=Math.floor(sec%3600/60), s=sec%60;
  return h ? h+':'+String(m).padStart(2,'0')+':'+String(s).padStart(2,'0') : m+':'+String(s).padStart(2,'0'); }
function esc(t){ return (t||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
function bar(v){ return `<div class="mini"><i style="width:${Math.round((v/25)*100)}%"></i></div>`; }

/* which job a clip came from — a batch grid holds clips from several runs, and
   posting or re-cutting must go to that clip's own job, not the last one started */
const clipJob = c => { const m = /\/api\/jobs\/([^/]+)\//.exec(c.url || ''); return m ? m[1] : currentJob; };

function card(c){
  const b=c.breakdown||{};
  const v=campCheck(c);                       // null unless campaign rules are set
  const added=v ? v.added : [];
  const own=(c.hashtags||[]).map(t=>String(t).replace(/^#/,''));
  const list=v ? (v.first ? [...added,...own] : [...own,...added]) : own;
  const tags=list.map(t=>`<span class="tag">#${esc(t)}${added.includes(t.toLowerCase())?' ✓':''}</span>`).join('');
  const tagStr=list.map(t=>'#'+t).join(' ');
  let chip='', verdict='';
  // opening-pattern chip, length sanity, and the A/B alternates the model wrote —
  // measured off 34k viral clips: showcase/number/contrarian openers win, story
  // setups lose, and a weak opening is recoverable by re-cutting the banner alone
  const HT = {showcase:'SHOWCASE', expert:'EXPERT', contrarian:'CONTRARIAN',
              number:'NUMBER', imperative:'COMMAND', story:'⚠ STORY-SETUP'};
  const dur = Math.max(0, (c.end || 0) - (c.start || 0));
  const chips = [];
  if(c.hook_type) chips.push(`<span class="hchip${c.hook_type === 'story' ? ' weak' : ''}">${HT[c.hook_type] || esc(c.hook_type)}</span>`);
  if(dur > 60) chips.push('<span class="hchip warnchip">⚠ viral tier runs 30-45 s</span>');
  if(c.rehook && c.rehook.status === 'rendering') chips.push('<span class="hchip">↻ re-cutting the hook…</span>');
  if(c.rehook && c.rehook.status === 'error') chips.push(`<span class="hchip weak">↻ re-cut failed: ${esc(c.rehook.msg || '')}</span>`);
  const alts = (c.hook_alts || []).map(a =>
    `<button class="hchip alt" title="re-render this clip with this hook" onclick="rehookClip(${c.id},'${encodeURIComponent(a.hook)}','${encodeURIComponent((a.highlight || []).join('|'))}','${encodeURIComponent(c.url)}')">↻ ${esc(a.hook)}</button>`).join('');
  const hookmeta = (chips.length || alts)
    ? `<div class="hookmeta">${chips.join('')}${alts ? `<span class="albl">A/B the opening:</span>${alts}` : ''}</div>` : '';
  if(v){
    const cls=v.bad.length?'no':v.warn.length?'warn':'ok';
    const label=v.bad.length?'✕ not eligible':v.warn.length?'⚠ check first':'✓ eligible';
    chip=`<div class="elig ${cls}">${label}</div>`;
    const bits=[...v.bad.map(x=>`✕ ${esc(x)}`),...v.warn.map(x=>`⚠ ${esc(x)}`),
                ...added.map(t=>`#${esc(t)} added${v.first?' first':''} for you`)];
    verdict=`<div class="eligline ${cls}">${bits.length?bits.join('<br>'):'hits every rule ClipSmith can check'}</div>`;
  }
  return `<div class="card clip">
    <div class="vwrap">
      <video controls preload="metadata" src="${c.url}${c.rehook && c.rehook.ts ? '?v=' + Math.round(c.rehook.ts) : ''}"></video>
      <div class="score" style="--sc:${scoreColor(c.score)};--p:${c.score}">${c.score}<small>/99</small></div>
      ${c.facecam ? '<div class="fcchip">🔀 facecam auto-stacked</div>' : ''}
      <div class="tchip">⏱ ${fmt(c.start + (c._trim != null ? c._trim : trimOffset))}</div>
      ${chip}
    </div>
    <div class="cbody">
      <h3>${esc(c.title)}</h3>
      ${verdict}
      ${c.hook_text ? `<div class="hookline"><span class="hl">On-screen hook</span><b>${esc(c.hook_text)}</b></div>` : ''}
      ${hookmeta}
      <p class="reason">${esc(c.reason)}</p>
      <div class="bd">
        <div class="m"><span>Hook ${b.hook||0}</span>${bar(b.hook||0)}</div>
        <div class="m"><span>Flow ${b.flow||0}</span>${bar(b.flow||0)}</div>
        <div class="m"><span>Value ${b.value||0}</span>${bar(b.value||0)}</div>
        <div class="m"><span>Trend ${b.trend||0}</span>${bar(b.trend||0)}</div>
      </div>
      <div class="tags">${tags}</div>
      <div class="cfoot">
        <a class="dl" href="${c.url}" download>⬇ Download</a>
        <button onclick="copyMeta('${encodeURIComponent(c.title)}','${encodeURIComponent(tagStr)}')">Copy title</button>
        ${postButtons(c.url.split('/').pop(), c.title, tagStr, '', clipJob(c))}
      </div>
    </div>
  </div>`;
}
function copyMeta(t,h){ const title=decodeURIComponent(t), tags=decodeURIComponent(h);
  navigator.clipboard.writeText(title+'\n\n'+tags).then(()=>toast('Title + hashtags copied')); }

/* Hook A/B: swap the burned-in banner and re-render just that clip — the body
   never changes, so a weak opening is fixed in one ffmpeg pass, not a new run. */
let rehookTimer = null, rehookJob = null;
async function rehookClip(id, encHook, encWords, encUrl){
  const hook = decodeURIComponent(encHook || '');
  const words = decodeURIComponent(encWords || '').split('|').filter(Boolean);
  const m = /\/api\/jobs\/([^/]+)\//.exec(decodeURIComponent(encUrl || ''));
  rehookJob = m ? m[1] : currentJob;
  try{
    const r = await fetch(`/api/jobs/${rehookJob}/rehook`, {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({id, hook, words})});
    if(!r.ok){ const j = await r.json().catch(() => ({}));
      throw new Error(typeof j.detail === 'string' ? j.detail : 'HTTP ' + r.status); }
    toast('Re-cutting that clip with the new hook…');
    pollRehook();
  }catch(e){ toast('Re-cut failed: ' + (e.message || e)); }
}
function pollRehook(){
  clearInterval(rehookTimer);
  rehookTimer = setInterval(async () => {
    try{
      const r = await fetch(`/api/jobs/${rehookJob || currentJob}/result`);
      if(!r.ok) return;
      const j = await r.json();
      if(batchClips){
        // merge the refreshed clips back into the batch grid by their own url
        const fresh = {};
        for(const c of j.clips || []) fresh[c.url] = c;
        batchClips = batchClips.map(c => {
          const f = fresh[c.url];
          if(!f) return c;
          f._trim = c._trim;
          return f;
        });
        lastClips = batchClips;
      }else lastClips = j.clips;
      const busy = lastClips.some(c => c.rehook && c.rehook.status === 'rendering');
      $('#grid').innerHTML = lastClips.map(card).join('');
      campStrip(lastClips);
      if(!busy){
        clearInterval(rehookTimer); rehookTimer = null;
        const done = lastClips.find(c => c.rehook && c.rehook.status === 'done');
        const err = lastClips.find(c => c.rehook && c.rehook.status === 'error');
        if(done) toast('Clip re-cut with the new hook ✓');
        if(err) toast('Re-cut failed: ' + ((err.rehook && err.rehook.msg) || ''));
      }
    }catch(e){ /* server momentarily busy — keep polling */ }
  }, 2500);
}

/* source tabs: video/URL vs Drive inbox vs Twitch live vs campaign boards */
document.querySelectorAll('#srcTabs button').forEach(b => b.onclick = () => {
  document.querySelectorAll('#srcTabs button').forEach(x => x.classList.toggle('on', x === b));
  $('#vodTab').classList.toggle('hidden', b.dataset.tab !== 'vod');
  $('#driveTab').classList.toggle('hidden', b.dataset.tab !== 'drive');
  $('#liveTab').classList.toggle('hidden', b.dataset.tab !== 'live');
  $('#campTab').classList.toggle('hidden', b.dataset.tab !== 'camp');
  if(b.dataset.tab === 'live'){ $('#liveCh').focus(); suggestFor($('#liveCh').value); }
  if(b.dataset.tab === 'camp' && campBoard.kind !== $('#campBoard').value) loadBoard($('#campBoard').value);
  if(b.dataset.tab === 'drive') driveRefresh();
});

/* --------------------------------------------------- Drive inbox */
/* The Mac cannot hand a 2 GB recording to the PC — nothing is shared between the
   two machines and ClipSmith only listens on 127.0.0.1 — so a Google Drive folder
   is the bridge: drop it there, pull it here. drive.readonly only, so the worst
   this connection can do is read a file that is sitting in the folder you chose. */
let driveState = {}, driveFiles = [], drivePull = null, driveGot = {}, drivePullTimer = null;
let driveError = '';   // why the last Drive read failed — shown, never swallowed
let driveZip = {};    // zip file id -> its members, fetched only when you open one
let driveQueue = null;  // the archive currently being clipped, video by video

const dSize = b => !b ? '' : b > 1e9 ? (b / 1e9).toFixed(2) + ' GB'
       : b > 1e6 ? (b > 1e8 ? Math.round(b / 1e6) : (b / 1e6).toFixed(1)) + ' MB'
                 : Math.round(b / 1e3) + ' KB';
function dAgo(iso){
  const t = Date.parse(iso || ''); if(!t) return '';
  const m = Math.max(0, Math.round((Date.now() - t) / 60000));
  return m < 1 ? 'just now' : m < 60 ? m + ' min ago'
       : m < 1440 ? Math.round(m / 60) + ' h ago' : Math.round(m / 1440) + ' d ago';
}

async function driveRefresh(){
  try{ driveState = await (await fetch('/api/drive/status')).json(); }
  catch(e){ $('#driveBody').innerHTML = '<div class="dempty">ClipSmith is not answering.</div>'; return; }
  driveRender();
  if(driveState.connected && driveState.folder){
    try{
      const r = await fetch('/api/drive/files');
      const j = await r.json().catch(() => ({}));   // one read: the body only answers once
      driveFiles = r.ok ? (j.files || []) : [];
      driveError = r.ok ? '' : (j.detail || 'Could not list that folder');
      if(driveError) toast(driveError);
    }
    catch(e){ driveFiles = []; driveError = ''; }
    driveList();
  }
}

function driveRender(){
  const box = $('#driveBody'); if(!box) return;
  if(!driveState.configured){
    box.innerHTML = `<div class="dempty">The Drive inbox rides on the same Google keys that upload to
      YouTube, and <b>CLIPSMITH_YT_CLIENT_ID</b> / <b>CLIPSMITH_YT_CLIENT_SECRET</b> are not in
      <code>.env</code> yet — so there is nothing to connect with.</div>`;
    return;
  }
  if(!driveState.connected){
    box.innerHTML = `<div class="dstat"><span class="who"><b>Not connected yet</b>
        <i>One Google sign-in, read-only. It asks the same Google account that already uploads to
        YouTube for one more permission.</i></span>
        <button class="btn" id="driveConn">Connect Drive</button></div>
      <div class="pmsg" style="margin-top:10px">If Google answers <i>redirect_uri_mismatch</i>, this
        address is missing from the OAuth client under <b>Authorized redirect URIs</b>:
        <span class="dcode">${esc(driveState.redirect || 'http://localhost:8080/oauth/drive')}</span></div>`;
    $('#driveConn').onclick = driveConnect;
    return;
  }
  box.innerHTML = `<div class="dstat"><span class="who">
      ${driveState.folder_name ? `<b>Inbox: ${esc(driveState.folder_name)}</b>`
        : driveState.folder ? '<b>Inbox: folder set</b>' : '<b>No folder chosen yet</b>'}
      <i>${esc(driveState.user || 'Google Drive')} · read-only</i></span>
      <button class="btn ghost" id="driveRef" title="Ask Drive what is in the folder now">↻ Refresh</button>
      <button class="btn ghost" id="driveRe">Disconnect</button></div>
    <div class="dfolder"><input class="input" id="driveLink" autocomplete="off"
        placeholder="Paste the Drive folder link — https://drive.google.com/drive/folders/…">
      <button class="btn" id="driveSet">Set folder</button>
      <button class="btn ghost" id="drivePickBtn" title="Choose a folder from your Drive instead of pasting a link">📂 Pick</button></div>
    <div id="drivePick" class="hidden"></div>
    <div id="driveList"></div>`;
  $('#driveRef').onclick = driveRefresh;
  $('#driveRe').onclick = driveForget;
  $('#driveSet').onclick = driveSetFolder;
  $('#drivePickBtn').onclick = drivePick;
  $('#driveLink').addEventListener('keydown', e => { if(e.key === 'Enter') driveSetFolder(); });
  driveList();
}

/* picking from a list beats copying a link on the other machine — which is the
   whole reason these two machines are talking in the first place. Folder names
   and paths only; this never reads what is inside them. */
async function drivePick(){
  const box = $('#drivePick'); if(!box) return;
  if(!box.classList.contains('hidden')){ box.innerHTML = ''; box.classList.add('hidden'); return; }
  $('#drivePickBtn').disabled = true;
  let rows = [];
  try{
    const r = await fetch('/api/drive/folders'); const j = await r.json();
    if(!r.ok) throw new Error(j.detail || 'could not read the folder list');
    rows = j.folders || [];
  }
  catch(e){ toast(e.message); $('#drivePickBtn').disabled = false; return; }
  $('#drivePickBtn').disabled = false;
  box.classList.remove('hidden');
  box.innerHTML = rows.length
    ? rows.map(f => `<div class="drow"><span class="fn"><b>${esc(f.name)}</b><i>${esc(f.where)}</i>
        </span><button class="btn ghost" data-fid="${esc(f.id)}">Use this</button></div>`).join('')
    : '<div class="dempty">No folders in this Drive yet — make one, then pick again.</div>';
  box.querySelectorAll('[data-fid]').forEach(b => b.onclick = async () => {
    b.disabled = true;
    const r = await fetch('/api/drive/folder', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({link: b.dataset.fid})});
    const j = await r.json().catch(() => ({}));
    if(!r.ok){ b.disabled = false; toast(j.detail || 'Could not use that folder'); return; }
    await driveRefresh();
    toast('Inbox is now ' + (j.folder_name || 'that folder'));
  });
}

function driveList(){
  const box = $('#driveList'); if(!box) return;
  // An expired or revoked token reads as an empty folder otherwise — say what Google
  // actually answered and how to get past it.
  if(driveError){
    box.innerHTML = `<div class="dempty">Drive could not be read: ${esc(driveError)}. ${
      /expired|revoked|connect it again/i.test(driveError)
        ? 'Hit <b>Disconnect</b> above and connect again — Google hands out refresh tokens that die.'
        : 'Hit ↻ Refresh to try again.'}</div>`;
    return;
  }
  if(!driveState.folder){
    box.innerHTML = `<div class="dempty">Make a folder in Drive — call it <b>ClipSmith Inbox</b> — then
      hit <b>📂 Pick</b> above and choose it. Anything you drop in there lands in this list.</div>`;
    return;
  }
  if(!driveFiles.length){
    box.innerHTML = '<div class="dempty">That folder is empty — nothing dropped in yet.</div>';
    return;
  }
  const queue = driveQueue ? `<div class="dstat"><span class="who">
      <b>Working through ${esc(driveQueue.name)}</b>
      <i>${driveQueue.i + 1} of ${driveQueue.list.length} · ${
        esc((driveQueue.list[driveQueue.i] || {}).base || 'wrapping up')}</i></span>
      <button class="btn ghost" id="driveQx">Stop</button></div>` : '';
  box.innerHTML = queue + driveFiles.map(f => {
    const open = f.zip ? `<button class="btn ghost" data-zip="${esc(f.id)}">${
        driveZip[f.id] ? '▾ close' : '▸ open'}</button>` : '';
    // On an archive "Clip whole" means the whole archive: every video inside it,
    // one after another. That is what dropping a whole episode in there means.
    const all = f.zip ? `<button class="btn ghost" data-all="${esc(f.id)}" title="Clip every video inside this archive, one after another">⚡ Clip whole</button>` : '';
    const row = driveRow(f.id, f.name, [dSize(f.size), dAgo(f.modified)].filter(Boolean).join(' · '),
                          f.ok, f.why, f.id, '', open + all);
    let inside = '';
    if(f.zip && driveZip[f.id]){
      const good = driveZip[f.id].filter(m => m.ok);
      inside = good.length ? good.map(m => driveRow(f.id + '|' + m.name, m.base,
                 dSize(m.size), true, '', f.id, m.name)).join('')
        : `<div class="drow in"><span class="fn"><i>nothing in there ClipSmith can read</i></span></div>`;
    }
    return row + inside;
  }).join('');
  box.querySelectorAll('[data-pull]').forEach(b =>
    b.onclick = () => drivePullFile(b.dataset.pull, b.dataset.member || ''));
  box.querySelectorAll('[data-clip]').forEach(b => b.onclick = () => driveClip(b.dataset.clip));
  box.querySelectorAll('[data-whole]').forEach(b => b.onclick = () => {
    const key = b.dataset.whole;
    if(driveGot[key]){ driveClip(key, 1); return; }
    // not on this machine yet: pull it first, and the pull's own completion
    // hands it straight to the run (drivePullFile carries the flag through)
    drivePullFile(key, '', 1);
  });
  box.querySelectorAll('[data-all]').forEach(b => b.onclick = () => driveClipZip(b.dataset.all));
  box.querySelectorAll('[data-zip]').forEach(b => b.onclick = () => driveOpenZip(b.dataset.zip));
  const qx = $('#driveQx');
  if(qx) qx.onclick = () => { driveQueue = null; driveList();
                              toast('Stopped — the run already going keeps going'); };
}

/* one row, whether it is a file in the folder or a video inside a zip — the only
   difference is that a member needs its archive and its name to be pulled */
function driveRow(key, name, sub, ok, why, fid, member, extra){
  const have = driveGot[key];
  const busy = drivePull && drivePull.file_id === fid && (drivePull.member || '') === member;
  // "Clip whole" is the one-click path: it pulls first if needed, then runs the
  // entire recording past the AI without stopping at the section picker. It sits
  // on a loose file only — inside an archive the archive row owns that button,
  // because there "whole" means every video in it, and a member row is one video.
  const loose = member === '' && !driveFiles.some(x => x.id === key && x.zip);
  const whole = loose ? `<button class="btn ghost" data-whole="${esc(key)}" title="${
      have ? 'Let the AI pick the best moments from the whole file'
           : 'Download it first, then let the AI pick from the whole file'}">⚡ Clip whole</button>` : '';
  let btn = '';
  if(busy) btn = '<button class="btn ghost" disabled>Downloading…</button>';
  else if(member === '' && !ok) btn = '';
  else btn = (have ? `<button class="btn ghost" data-clip="${esc(key)}">Clip this</button>`
                   : `<button class="btn" data-pull="${esc(fid)}"${
                       member ? ` data-member="${esc(member)}"` : ''}>Pull</button>`) + whole;
  return `<div class="drow${member ? ' in' : (ok ? '' : ' off')}"><span class="fn">
      <b>${esc(name)}</b><i>${have ? 'on this machine ✓ · ' : ''}${esc(ok ? sub : (why || 'not something ClipSmith can read'))}</i>
      ${busy ? `<span class="dbar"><i style="width:${Math.round((drivePull.pct || 0) * 100)}%"></i></span>` : ''}
    </span>${extra || ''}${btn}</div>`;
}

/* opening a zip costs one range request for its index, not the whole archive */
async function driveOpenZip(id){
  if(driveZip[id]){ delete driveZip[id]; driveList(); return; }
  const b = document.querySelector(`[data-zip="${CSS.escape(id)}"]`);
  if(b){ b.disabled = true; b.textContent = 'reading…'; }
  const r = await fetch('/api/drive/zip/' + encodeURIComponent(id));
  const j = await r.json().catch(() => ({}));
  if(!r.ok){ toast(j.detail || 'Could not read that archive'); driveList(); return; }
  driveZip[id] = j.members || [];
  driveList();
}

async function driveConnect(){
  const r = await fetch('/api/drive/connect');
  const j = await r.json().catch(() => ({}));
  if(!r.ok || !j.url){ toast(j.detail || 'Could not start the Google sign-in'); return; }
  window.open(j.url, '_blank');
  toast('Sign in to Google in the new tab, then come back here');
  for(let i = 0; i < 40; i++){                 // the tab lands the code on /oauth/drive; notice it
    await new Promise(r => setTimeout(r, 2000));
    try{
      const s = await (await fetch('/api/drive/status')).json();
      if(s.connected){
        await driveRefresh();
        toast(s.user ? 'Drive connected as ' + s.user : 'Drive connected');
        return;
      }
    }catch(e){}
  }
}

async function driveForget(){
  if(!confirm('Disconnect ClipSmith from Google Drive? Nothing is deleted anywhere — '
              + 'you can connect it again any time.')) return;
  await fetch('/api/drive/forget', {method: 'POST'});
  driveFiles = []; driveGot = {};
  await driveRefresh();
  toast('Drive disconnected');
}

async function driveSetFolder(){
  const link = $('#driveLink').value.trim();
  if(!link){ toast('Paste the folder link first'); return; }
  $('#driveSet').disabled = true;
  const r = await fetch('/api/drive/folder', {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({link})});
  const j = await r.json().catch(() => ({}));
  $('#driveSet').disabled = false;
  if(!r.ok){ toast(j.detail || 'Could not use that link'); return; }
  $('#driveLink').value = '';
  await driveRefresh();
  toast('Inbox is now ' + (j.folder_name || 'that folder'));
}

/* Pull one thing and wait for it — resolves with the local path, or null if it
   could not be fetched. Waiting is what lets a batch queue the next video after
   the previous one has actually landed. One download at a time (there is one
   progress bar), so a second request says so rather than quietly replacing the
   pull already running, which looks like a dead button. */
function drivePullWait(id, member){
  const key = member ? id + '|' + member : id;
  return new Promise(done => {
    if(drivePull && (drivePull.file_id !== id || (drivePull.member || '') !== (member || ''))){
      toast('Already pulling a file — one at a time. Wait for it to land, then try again.');
      done(null); return;
    }
    const me = drivePull = {pid: '', file_id: id, member: member || '', pct: 0};
    driveList();                       // the row shows Downloading… straight away
    fetch('/api/drive/pull', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({file_id: id, member: member || ''})})
      .then(r => r.json().catch(() => ({})).then(j => [r, j]))
      .then(([r, j]) => {
        if(!r.ok || !j.pull_id){
          if(drivePull === me) drivePull = null;
          driveList(); toast(j.detail || 'Could not start the download'); done(null); return;
        }
        me.pid = j.pull_id;
        driveList();
        clearInterval(drivePullTimer);
        drivePullTimer = setInterval(async () => {
          let s = null;
          try{ s = await (await fetch('/api/drive/pull/' + me.pid)).json(); }
          catch(e){ return; }
          me.pct = s.pct || 0;
          driveList();
          if(s.status === 'done'){
            clearInterval(drivePullTimer);
            driveGot[key] = s.path;
            if(drivePull === me) drivePull = null;
            driveList(); done(s.path);          // straight into a run — that was the point
          }else if(s.status === 'error'){
            clearInterval(drivePullTimer);
            if(drivePull === me) drivePull = null;
            driveList(); toast('Download failed: ' + (s.error || 'unknown error')); done(null);
          }
        }, 900);
      });
  });
}

async function drivePullFile(id, member, whole){
  const path = await drivePullWait(id, member);
  if(path) driveClip(member ? id + '|' + member : id, whole);
}

/* Hand the downloaded file to the normal flow: same drop-zone state, same probe,
   same section picker, same advanced options. The key is either a file id or an
   archive id plus the member path, which is also the label worth showing.
   With `whole` the picker is skipped entirely — trim_start/trim_end go null, which
   is exactly what "Clip whole video" sends, so the AI scans the entire recording. */
function driveClip(key, whole){
  const path = driveGot[key]; if(!path) return;
  uploadedPath = path; $('#src').value = '';
  const label = key.includes('|') ? key.split('|')[1].split('/').pop()
    : ((driveFiles.find(x => x.id === key) || {}).name || 'Drive file');
  $('#drop').innerHTML = '✅ <b>' + esc(label) + '</b> from Drive — ' +
    (whole ? 'running the whole thing' : 'click to change');
  document.querySelector('#srcTabs button[data-tab="vod"]').click();
  if(whole){ toast('Clipping the whole of ' + label + ' — this runs unattended');
             beginJob(path, null, null); }
  else startRun();
}

/* "Clip whole" on an archive means the archive: every video inside it, one after
   another. They must not overlap — transcription and rendering are CPU-only here,
   so two at once would only make both slower and mix their progress into one ring.
   Each video is pulled only when its own turn comes, so a six-part episode does
   not fill the disk before it starts. */
async function driveClipZip(id){
  if(driveQueue){ toast('Already working through ' + driveQueue.name + ' — stop it first'); return; }
  if(jobBusy){ toast('A run is already going — wait for it to finish, then start the archive'); return; }
  let members = driveZip[id];
  if(!members){
    const r = await fetch('/api/drive/zip/' + encodeURIComponent(id));
    const j = await r.json().catch(() => ({}));
    if(!r.ok){ toast(j.detail || 'Could not read that archive'); return; }
    driveZip[id] = members = j.members || [];
    driveList();
  }
  const okList = members.filter(m => m.ok);
  if(!okList.length){ toast('Nothing in that archive ClipSmith can read'); return; }
  // resume: videos an earlier run already clipped stay out of the queue, so
  // pressing Clip whole again after a reload picks up where it stopped instead
  // of cutting the same footage twice
  const norm = s => String(s || '').toLowerCase().replace(/[^a-z0-9]/g, '');
  let have = new Set();
  try{
    const j = await (await fetch('/api/jobs')).json();
    have = new Set((j.jobs || []).map(r => norm(r.video)));
  }catch(e){ /* no history known — clip everything */ }
  const list = okList.filter(m => !have.has(norm(m.base)));
  const skipped = okList.length - list.length;
  if(!list.length){ toast('Every video in that archive is already clipped — '
    + 'their clips are under "Earlier runs" above the grid'); return; }
  if(skipped) toast(skipped + ' already clipped earlier — clipping the other ' + list.length);
  batchClips = [];
  driveQueue = {id, list, i: 0,
                name: (driveFiles.find(x => x.id === id) || {}).name || 'the archive'};
  driveList();
  toast(list.length + ' videos in ' + driveQueue.name + ' — clipping them one after another');
  driveQueueStep();
}

async function driveQueueStep(){
  const q = driveQueue; if(!q) return;
  if(q.i >= q.list.length){
    const n = q.list.length;
    driveQueue = null; driveList();
    toast((q.bad ? 'Went through all ' + n + ' from ' + q.name + ' — ' + q.bad + ' did not make it'
                : 'Done — all ' + n + ' from ' + q.name + ' have been clipped') +
          (batchClips && batchClips.length ? ` — ${batchClips.length} clips ready to download below` : ''));
    return;
  }
  // the framing boxes can be cleared while a batch runs; a run started without
  // them would be refused by beginJob and leave the batch waiting for nothing
  if(reframeMode === 'region' && !regionBox){ driveQueue = null; driveList();
    toast('Stopped — the framing frame is gone. Start it again when it is back.'); return; }
  if(reframeMode === 'split' && (!faceBox || !gameBox)){ driveQueue = null; driveList();
    toast('Stopped — the framing frames are gone. Start it again when they are back.'); return; }
  const m = q.list[q.i], key = q.id + '|' + m.name;
  driveList();
  let path = driveGot[key];
  if(!path) path = await drivePullWait(q.id, m.name);
  if(!path){ q.i++; q.bad = (q.bad || 0) + 1; toast('Skipped ' + m.base + ' — could not download it');
             driveList(); return driveQueueStep(); }
  driveGot[key] = path;
  uploadedPath = path; $('#src').value = '';
  $('#drop').innerHTML = '✅ <b>' + esc(m.base) + '</b> from Drive — running the whole thing';
  document.querySelector('#srcTabs button[data-tab="vod"]').click();
  toast('Clipping ' + (q.i + 1) + ' of ' + q.list.length + ' — ' + m.base);
  const how = await new Promise(res => { jobHook = res; beginJob(path, null, null); });
  q.i++;
  if(how === 'error'){ q.bad = (q.bad || 0) + 1;
                       toast(m.base + ' did not finish — moving on to the next one'); }
  await new Promise(r => setTimeout(r, 1500));   // let this one's results paint first
  return driveQueueStep();
}

/* --------------------------------------------------- campaign boards */
/* Ranked Content Rewards boards (rasaltechsolutions.com) + each campaign's public
   brief. Read-only: ClipSmith never posts anything to those sites. */
let campBoard = {kind: '', rows: []}, campLast = null;
const money = v => v == null ? '—'
  : v >= 1000 ? '$' + (v / 1000).toFixed(v >= 10000 ? 0 : 1).replace(/\.0$/, '') + 'K'
  : '$' + (+v).toFixed(2);

$('#campBoard').onchange = () => loadBoard($('#campBoard').value);
$('#campRefresh').onclick = () => loadBoard($('#campBoard').value, 1);

async function loadBoard(kind, refresh){
  $('#campList').innerHTML = '<div class="pmsg">Loading the ' + esc(kind) + ' board…</div>';
  $('#campBrief').classList.add('hidden'); $('#campBrief').innerHTML = '';
  campLast = null;
  try{
    const r = await fetch(`/api/campaigns?board=${kind}` + (refresh ? '&refresh=1' : ''));
    if(!r.ok) throw new Error((await r.json()).detail || ('HTTP ' + r.status));
    const j = await r.json();
    campBoard = {kind: j.kind, rows: j.rows || []};
    renderBoard(j);
  }catch(e){
    campBoard = {kind: kind, rows: []};
    $('#campList').innerHTML = `<div class="pmsg">Couldn't load the board — ${esc(String(e.message || e))}
      (needs internet). <button class="btn ghost" onclick="loadBoard('${kind}',1)">Try again</button></div>`;
  }
}

function renderBoard(j){
  const s = j.stats || {};
  $('#campStats').innerHTML = [
    [s.live != null ? s.live : null, 'live campaigns', ''],
    [s.median_per_1k != null ? '$' + s.median_per_1k.toFixed(2) : null, 'median / 1K', ''],
    [s.highest_per_1k != null ? '$' + s.highest_per_1k.toFixed(2) : null, 'best / 1K', 'hot'],
    [s.unpaid ? money(s.unpaid) : null, 'unpaid budget', ''],
  ].filter(x => x[0] != null).map(([v, k, cls]) =>
    `<div class="lstat ${cls}"><div class="v">${v}</div><div class="k">${k}</div></div>`).join('');

  const rows = (j.rows || []).map((c, i) => `
    <div class="camprow" data-i="${i}">
      <div class="rk">${c.rank}</div>
      <div class="nm"><b>${esc(c.name)}</b><span>${esc([c.funder !== c.name ? c.funder : '',
        c.niche, (c.platforms || []).join(' / ')].filter(Boolean).join(' · '))}</span></div>
      <div class="pay"><b>${money(c.pays_per_1k)}</b>
        <span>per 1K · ${money(c.budget_left)} left · ${c.clippers} in</span></div>
    </div>`).join('');

  $('#campList').innerHTML =
    (j.intro ? `<div class="pmsg">${esc(j.intro)}${j.updated ? ' · updated ' + esc(j.updated) : ''}</div>` : '')
    + (rows || '<div class="pmsg">No campaigns on this board right now.</div>')
    + `<div class="pmsg" style="margin-top:12px">Ranked by <a href="${esc(j.source)}" target="_blank"
        rel="noopener">Rasal Tech Solutions</a> (hourly). Click one to read what it pays and its rules.</div>`;
  document.querySelectorAll('#campList .camprow').forEach(r =>
    r.onclick = () => openBrief(j.rows[+r.dataset.i], r));
}

async function openBrief(row, el){
  document.querySelectorAll('#campList .camprow').forEach(x => x.classList.toggle('on', x === el));
  const box = $('#campBrief');
  box.classList.remove('hidden'); campLast = null;
  if(!row.url){
    box.innerHTML = `<div class="brief"><h3>${esc(row.name)}</h3>
      <div class="pmsg">The board doesn't link this one, so there's nothing to read here.</div></div>`;
    return;
  }
  box.innerHTML = '<div class="brief"><div class="pmsg">Reading the brief…</div></div>';
  try{
    const r = await fetch('/api/campaigns/brief?url=' + encodeURIComponent(row.url));
    if(!r.ok) throw new Error((await r.json()).detail || ('HTTP ' + r.status));
    const b = await r.json();
    campLast = {row: row, brief: b};
    renderBrief(row, b);
  }catch(e){
    box.innerHTML = `<div class="brief"><h3>${esc(row.name)}</h3>
      <div class="pmsg">Couldn't open the brief — ${esc(String(e.message || e))}.</div>
      <div class="bact"><a class="btn ghost" href="${esc(row.url)}" target="_blank" rel="noopener">Open it yourself ↗</a></div></div>`;
  }
  box.scrollIntoView({behavior: 'smooth', block: 'nearest'});
}

function renderBrief(row, b){
  const rates = (b.rates || []).map(rt =>
    `<div class="rt">${esc(rt.platform)}<b>${money(rt.pays_per_1k)} / 1K</b>${money(rt.min_payout)} min · ${money(rt.max_payout)} max</div>`).join('');
  const rules = (b.rules || []).map(x => `<li>${esc(x)}</li>`).join('');
  $('#campBrief').innerHTML = `<div class="brief">
    <h3>${esc(b.title || row.name)}</h3>
    ${b.requirements ? `<div class="pmsg">${esc(b.requirements)}</div>` : ''}
    <div class="rate">${rates || `<div class="rt">pays<b>${money(b.pays_per_1k ?? row.pays_per_1k)} / 1K</b></div>`}</div>
    ${b.budget_total ? `<div class="pmsg">Budget ${money(b.budget_total)}${b.budget_left ? ' — ' + money(b.budget_left) + ' still unpaid' : ''}.</div>` : ''}
    ${rules ? `<div class="hookline" style="margin-top:12px"><span class="hl">What they approve against</span><ul style="margin:4px 0 0;padding-left:18px">${rules}</ul></div>` : ''}
    <div class="bact">
      <button class="btn" onclick="useCampaign()">✂ Clip for this</button>
      <a class="btn ghost" href="${esc(b.url)}" target="_blank" rel="noopener">Campaign page ↗</a>
    </div></div>`;
}

/* Take a campaign's rules into the Video/URL tab. The brief's own wording goes into
   the rules box below Get clips and gets read like anything you paste in yourself,
   so both paths end up with the same settings and the same eligibility marks. */
function useCampaign(){
  if(!campLast) return;
  const b = campLast.brief, row = campLast.row;
  document.querySelector('#srcTabs button[data-tab="vod"]').click();
  const text = [(b.rules || []).join('\n'), b.requirements || ''].filter(Boolean).join('\n').trim();
  const note = $('#campNote');
  note.classList.remove('hidden');
  note.innerHTML = `<span class="hl">Clipping for ${esc(row.name)}</span> — `
    + `${(b.rules || []).length} rule(s) in the brief. `
    + `<a href="${esc(b.url)}" target="_blank" rel="noopener">check them before you submit ↗</a>`;
  if(!text){ toast('That brief has no rules written on it — paste them in yourself'); $('#src').focus(); return; }
  $('#campText').value = text;
  $('details.adv').open = true;
  const cd = $('#campDetails'); if(cd) cd.open = true;
  $('#campBox').scrollIntoView({behavior: 'smooth', block: 'center'});
  readCampRules();
}

/* ------------------------------------------------- campaign eligibility
   A campaign only pays for videos that hit its rules, so the rules go in here, the
   run is set to match them, and every finished clip is measured against them again.
   What no setting can cover — the paid-promotion label, a follower minimum, whose
   footage it is — is kept as a list to tick off by hand rather than dropped. */
let campRules = null, campPrev = null, campTicks = {}, lastClips = [], batchClips = null;

const CAMP_KNOBS = ['clipMin', 'clipMax', 'res', 'cta', 'style', 'maxClips', 'music'];

/* The knobs this run had before the campaign touched them, so clear puts them back. */
function campSnap(){
  if(campPrev) return;
  campPrev = {};
  CAMP_KNOBS.forEach(k => { const el = $('#' + k);
    if(el) campPrev[k] = el.type === 'checkbox' ? el.checked : el.value; });
}
function campRestore(){
  if(!campPrev) return;
  CAMP_KNOBS.forEach(k => { const el = $('#' + k); if(!el) return;
    if(el.type === 'checkbox') el.checked = campPrev[k]; else el.value = campPrev[k]; });
  campPrev = null;
}

/* Push the rules onto the run knobs, clamped to what the app can export or cut. */
function campApply(){
  const r = campRules; if(!r) return;
  campSnap();
  // 180 s is as long as the picker goes, both ways — a campaign asking for a 90 s
  // minimum is a real thing on the YouTube boards.
  if(r.min_s != null) $('#clipMin').value = Math.min(180, Math.max(5, Math.round(r.min_s)));
  if(r.max_s != null){ const lo = +$('#clipMin').value || 5;
    $('#clipMax').value = Math.max(Math.min(180, Math.round(r.max_s)), lo + 5); }
  if(r.min_height != null){
    const pick = [...$('#res').options].find(o => +o.value >= r.min_height);
    $('#res').value = pick ? pick.value : '1440';   // 1440 is as big as this app goes
  }
  if(r.cta) $('#cta').value = r.cta.slice(0, 48);
  if(r.style) $('#style').value = r.style;
  if(r.max_clips != null) $('#maxClips').value = Math.min(12, Math.max(1, r.max_clips));
  if(r.music != null) $('#music').checked = !!r.music;
}

/* Things the campaign asks for that this app structurally cannot deliver. */
function campHard(r){
  const out = [];
  if(!r) return out;
  if(r.vertical === false) out.push('they want a horizontal file — ClipSmith only makes vertical');
  if(r.captions === false) out.push('they want no captions — ClipSmith always burns them in');
  return out;
}

function campSay(why){
  campDriveLine();
  const st = $('#campState');
  if(!campRules){
    st.textContent = 'not set'; st.classList.remove('on');
    $('#campWhy').textContent = ''; $('#campClear').classList.add('hidden');
    return;
  }
  st.textContent = 'in use'; st.classList.add('on');
  $('#campWhy').textContent = why || '';
  $('#campClear').classList.remove('hidden');
  const cd = $('#campDetails'); if(cd) cd.open = true;   // rules are set — unfold the panel
}

/* The rules are typed on the Video/URL tab, but a Drive clip jumps to that tab and
   runs with the same knobs, so a batch pulled from the inbox follows them too. Say so
   on the Drive tab itself rather than making you go back and check. */
function campDriveLine(){
  const box = $('#driveCamp'); if(!box) return;
  box.classList.add('hidden'); box.innerHTML = '';
  if(!campRules) return;
  const r = campRules, bits = [];
  if(r.min_s != null || r.max_s != null) bits.push(`${r.min_s ?? '…'}–${r.max_s ?? '…'} s`);
  if(r.min_height != null) bits.push(`${r.min_height}p`);
  if(r.style) bits.push(r.style);
  if(r.music === false) bits.push('no music'); else if(r.music) bits.push('music on');
  if((r.hashtags || []).length)
    bits.push(r.hashtags.map(t => '#' + t).join(' ') + (r.hashtags_first ? ' first' : ''));
  if(r.mention) bits.push('must mention ' + r.mention);
  if(r.cta) bits.push(`outro “${r.cta}”`);
  if(r.wm_url) bits.push('watermark ' + (r.wm_pos || 'bottom-right').split('_').join('-'));
  box.innerHTML = `<div class="campi">🎯 <b>Campaign rules in use</b>${
      bits.length ? ' — ' + esc(bits.join(' · ')) : ''}. Clips pulled from Drive run with
    these too. <button class="btn ghost" style="padding:4px 10px;font-size:12px"
    id="driveCampEdit">change them</button></div>`;
  box.classList.remove('hidden');
  $('#driveCampEdit').onclick = () =>
    document.querySelector('#srcTabs button[data-tab="vod"]').click();
}

/* The rules as small editable controls: what the brief said, and what you can still
   change before the run. Only the things it actually mentioned are shown. */
function campFields(){
  const box = $('#campFields'), r = campRules;
  if(!r){ box.classList.add('hidden'); box.innerHTML = ''; return; }
  const num = (k, v, lo, hi) => `<input type="number" data-k="${k}" min="${lo}" max="${hi}" value="${v ?? ''}">`;
  const chk = (k, label, on) => `<label class="cf"><input type="checkbox" data-k="${k}"${on ? ' checked' : ''}> <b>${label}</b></label>`;
  const rows = [];
  if(r.min_s != null || r.max_s != null)
    rows.push(`<div class="cf"><b>Length</b>${num('min_s', r.min_s, 3, 900)} to ${num('max_s', r.max_s, 3, 900)} s</div>`);
  if(r.min_height != null){
    const ladder = [720, 1080, 1440, 2160];
    if(!ladder.includes(r.min_height)) ladder.push(r.min_height);
    rows.push(`<div class="cf"><b>At least</b><select data-k="min_height">${ladder.map(h =>
      `<option value="${h}"${h === r.min_height ? ' selected' : ''}>${h}p</option>`).join('')}</select></div>`);
  }
  if(r.vertical != null) rows.push(chk('vertical', 'Vertical 9:16', r.vertical));
  if(r.captions != null) rows.push(chk('captions', 'Captions burned in', r.captions));
  if(r.music != null) rows.push(chk('music', 'Background music', r.music));
  if(r.style) rows.push(`<div class="cf"><b>Style</b><select data-k="style">${
      ['gaming', 'talking'].map(s => `<option value="${s}"${s === r.style ? ' selected' : ''}>${s}</option>`).join('')
    }</select></div>`);
  if(r.max_clips != null) rows.push(`<div class="cf"><b>Clips needed</b>${num('max_clips', r.max_clips, 1, 12)}</div>`);
  if(r.min_score != null) rows.push(`<div class="cf"><b>Score floor</b>${num('min_score', r.min_score, 1, 99)}</div>`);
  if(r.cta) rows.push(`<div class="cf"><b>Must say</b><input type="text" data-k="cta" maxlength="48" value="${esc(r.cta)}"></div>`);
  if(r.mention) rows.push(`<div class="cf"><b>Must mention</b><input type="text" data-k="mention" maxlength="40" value="${esc(r.mention)}"></div>`);
  if((r.hashtags || []).length){
    rows.push(`<div class="cf"><b>Must carry</b><input type="text" data-k="hashtags" value="${esc(r.hashtags.map(t => '#' + t).join(' '))}"></div>`);
    rows.push(chk('hashtags_first', 'Those tags lead', r.hashtags_first));
  }
  if((r.ban || []).length)
    rows.push(`<div class="cf"><b>Never use</b><input type="text" data-k="ban" value="${esc(r.ban.join(', '))}"></div>`);
  if(r.wm_url){
    const spots = ['top_left', 'top_center', 'top_right', 'center',
                   'bottom_left', 'bottom_center', 'bottom_right'];
    rows.push(`<div class="cf"><b>Watermark</b><input type="text" data-k="wm_url" style="min-width:220px" value="${esc(r.wm_url)}"></div>`);
    rows.push(`<div class="cf"><b>Place</b><select data-k="wm_pos">${spots.map(p =>
      `<option value="${p}"${p === (r.wm_pos || 'bottom_right') ? ' selected' : ''}>${p.split('_').join(' ')}</option>`).join('')}</select></div>`);
    rows.push(`<div class="cf"><b>Width %</b>${num('wm_scale', r.wm_scale, 3, 40)}</div>`);
    rows.push(`<div class="cf"><b>Opacity %</b>${num('wm_opacity', r.wm_opacity, 10, 100)}</div>`);
  }
  const hard = campHard(r), man = [...hard, ...(r.manual || [])];
  box.innerHTML = `<div class="cfrow">${rows.join('')}</div>`
    + (r.notes ? `<div class="campi">${esc(r.notes)}</div>` : '')
    + (man.length ? `<div class="cfman"><span class="lbl">Still yours to do</span>`
        + man.map(m => `<div class="mi"><i>${hard.includes(m) ? '⛔' : '✋'}</i><span>${esc(m)}</span></div>`).join('')
        + '</div>' : '');
  box.classList.remove('hidden');
}

/* One finished clip measured against the rules. bad = they would not pay for it,
   warn = a person has to look, added = tags we put on for them, first = those tags
   have to lead the list rather than just be in it. */
function campCheck(c){
  const r = campRules; if(!r) return null;
  const bad = [], warn = [];
  const d = Math.max(0, (c.end || 0) - (c.start || 0));
  if(r.min_s != null && d < r.min_s - 0.4) bad.push(`runs ${Math.round(d)} s — they want at least ${Math.round(r.min_s)} s`);
  if(r.max_s != null && d > r.max_s + 0.4) bad.push(`runs ${Math.round(d)} s — they want at most ${Math.round(r.max_s)} s`);
  const res = +$('#res').value || 0;
  if(r.min_height != null && res < r.min_height) bad.push(`exported at ${res}p — they want ${r.min_height}p`);
  if(r.min_score != null && (c.score || 0) < r.min_score) bad.push(`scores ${c.score} — your floor is ${r.min_score}`);
  const cta = ($('#cta').value || '').trim().toLowerCase();
  if(r.cta && cta !== r.cta.trim().toLowerCase()) warn.push(`the outro has to say “${r.cta}”`);
  const own = (c.hashtags || []).map(t => String(t).toLowerCase().replace(/^#/, ''));
  const added = (r.hashtags || []).filter(t => !own.includes(t));
  // What gets posted is the title plus the tags, so that is where a brand mention has
  // to show up — #sourjackspartner counts, "SourJacks" and "Sour Jacks" are the same.
  if(r.mention){
    const flat = s => String(s || '').toLowerCase().replace(/[^a-z0-9]/g, '');
    const hay = flat(c.title) + ' ' + flat(own.concat(added).join(' '));
    if(!hay.includes(flat(r.mention))) warn.push(`the caption has to mention ${r.mention}`);
  }
  // A forbidden word matches on word boundaries: "ai" must not fire on "hair".
  for(const b of (r.ban || [])){
    const rx = new RegExp('(^|[^a-z0-9])' + b.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '($|[^a-z0-9])', 'i');
    const inTitle = rx.test(c.title || '');
    const inTags = own.concat(added).some(t => String(t).toLowerCase() === b);
    if(inTitle || inTags) warn.push(`the rules forbid "${b}" — it shows up in the title or tags`);
  }
  return {bad, warn, added, first: !!r.hashtags_first};
}

/* The verdict for the whole run, above the clips. */
function campStrip(clips){
  const box = $('#campCheck');
  if(!campRules || !clips.length){ box.classList.add('hidden'); box.innerHTML = ''; return; }
  const vs = clips.map(campCheck);
  const ok = vs.filter(v => v && !v.bad.length && !v.warn.length).length;
  const no = vs.filter(v => v && v.bad.length).length;
  const look = vs.filter(v => v && !v.bad.length && v.warn.length).length;
  const hard = campHard(campRules), man = campRules.manual || [];
  const done = man.filter(m => campTicks[m]).length;
  box.innerHTML = `<div class="cchk">
    <h4>🎯 Against the campaign's rules</h4>
    <div class="sum"><b>${ok} of ${clips.length}</b> clip${clips.length !== 1 ? 's' : ''} hit every rule ClipSmith can check${
      no ? `, ${no} ${no === 1 ? 'does not' : 'do not'}` : ''}${
      look ? `, ${look} ${look === 1 ? 'needs' : 'need'} a look` : ''}.</div>
    ${hard.length ? `<div class="sum" style="color:var(--red)">Not achievable here: ${hard.map(esc).join(' · ')}.</div>` : ''}
    ${man.length ? `<ul>${man.map((m, i) => `<li class="${campTicks[m] ? 'done' : ''}">
        <input type="checkbox" data-m="${i}"${campTicks[m] ? ' checked' : ''} onchange="campTick(this)">
        <span>${esc(m)}</span></li>`).join('')}</ul>
      <div class="sum" id="campTickSum">your side: ${done} of ${man.length} ticked${
        done === man.length ? ' ✓' : ''}</div>` : ''}
  </div>`;
  box.classList.remove('hidden');
}
function campTick(el){
  const m = (campRules.manual || [])[+el.dataset.m]; if(m == null) return;
  campTicks[m] = el.checked;
  el.closest('li').classList.toggle('done', el.checked);
  const all = campRules.manual || [], n = all.filter(x => campTicks[x]).length;
  const s = $('#campTickSum');
  if(s) s.textContent = `your side: ${n} of ${all.length} ticked${n === all.length ? ' ✓' : ''}`;
}

/* Re-mark the clips already on screen after a rule is edited. */
function campRefreshResults(){
  if(!lastClips.length || $('#resSec').classList.contains('hidden')) return;
  $('#grid').innerHTML = lastClips.map(card).join('');
  campStrip(lastClips);
}

async function readCampRules(){
  const text = $('#campText').value.trim();
  if(text.length < 12){ toast('Paste what the campaign requires first'); return; }
  const btn = $('#campRead');
  btn.disabled = true; btn.textContent = 'Reading…'; $('#campWhy').textContent = 'with your local model…';
  try{
    const r = await fetch('/api/campaign/rules', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text})});
    if(!r.ok){ const j = await r.json().catch(() => ({}));
      throw new Error(typeof j.detail === 'string' ? j.detail : 'HTTP ' + r.status); }
    const j = await r.json();
    campRules = j.rules; campTicks = {};
    campFields(); campApply(); campSay(j.why); campRefreshResults();
    toast('Rules read — the run is set to match them');
  }catch(e){
    $('#campWhy').textContent = '';
    toast('Could not read the rules: ' + (e.message || e));
  }finally{
    btn.disabled = false; btn.textContent = 'Read the rules →';
  }
}

$('#campRead').onclick = readCampRules;

/* A campaign's rules often live in a Google Doc rather than on the brief page. Pull
   the doc's text in, then read it exactly like anything pasted by hand. */
async function campFetchDoc(){
  const url = $('#campDoc').value.trim();
  if(!url){ toast('Paste a Google Docs link first'); return; }
  const btn = $('#campDocGo');
  btn.disabled = true; btn.textContent = 'Fetching…'; $('#campWhy').textContent = 'reading the doc…';
  try{
    const r = await fetch('/api/campaign/doc', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({url})});
    if(!r.ok){ const j = await r.json().catch(() => ({}));
      throw new Error(typeof j.detail === 'string' ? j.detail : 'HTTP ' + r.status); }
    const j = await r.json();
    $('#campText').value = j.text;
    await readCampRules();
  }catch(e){
    $('#campWhy').textContent = '';
    toast('Could not read that doc: ' + (e.message || e));
  }finally{
    btn.disabled = false; btn.textContent = 'Fetch doc →';
  }
}
$('#campDocGo').onclick = campFetchDoc;
$('#campClear').onclick = () => {
  campRules = null; campTicks = {}; campRestore();
  campFields(); campSay(); campRefreshResults();
  toast('Rules cleared — your own settings are back');
};
$('#campFields').addEventListener('input', ev => {
  const el = ev.target.closest('[data-k]'); if(!el || !campRules) return;
  const k = el.dataset.k;
  if(el.type === 'checkbox') campRules[k] = el.checked;
  else if(el.type === 'number') campRules[k] = el.value === '' ? null : Math.max(0, +el.value);
  else if(k === 'hashtags') campRules[k] = el.value.toLowerCase().split(/[\s,]+/)
      .map(t => t.replace(/^#/, '')).filter(Boolean).slice(0, 12);
  else if(k === 'ban') campRules[k] = el.value.split(/,\s*/)
      .map(t => t.trim().toLowerCase().replace(/^#/, '')).filter(Boolean).slice(0, 12);
  else campRules[k] = el.value;
  campApply();
  campRefreshResults();
});

/* --------------------------------------------------- youtube uploads */
/* Nothing posts anywhere until you add OAuth keys in .env and click Connect. */
/* posting targets — YouTube, TikTok and Instagram all work the same way here:
   a status endpoint, a consent link and one "send this clip" call. Each stays
   hidden until its keys are in .env, so nothing shows up half-set-up. */
const POST = {
  yt: {name: 'YouTube', icon: '⬆', state: {}, conn: false,
       status: '/api/youtube/status', connect: '/api/youtube/connect',
       post: '/api/youtube/upload'},
  tt: {name: 'TikTok', icon: '♪', state: {}, conn: false,
       status: '/api/tiktok/status', connect: '/api/tiktok/connect',
       post: '/api/tiktok/post'},
  ig: {name: 'Instagram', icon: '◎', state: {}, conn: false,
       status: '/api/instagram/status', connect: '/api/instagram/connect',
       post: '/api/instagram/post'},
};
let ytConn = false, ttConn = false, igConn = false;

async function ytStatus(){
  for(const k of Object.keys(POST)){
    try{ POST[k].state = await (await fetch(POST[k].status)).json(); }
    catch(e){ POST[k].state = {configured: false, connected: false}; }
    POST[k].conn = !!(POST[k].state.configured && POST[k].state.connected);
  }
  ytConn = POST.yt.conn; ttConn = POST.tt.conn; igConn = POST.ig.conn;
  renderAccounts();
  return POST.yt.state;
}

/* One chip per platform: the icon, the account it will actually post as, and a menu
   that does the switching. The old bar was a sentence of text with tiny × marks —
   it told you the state but gave you nothing to click, and "which account is this"
   was the one question it could not answer. */
const ACCT = {
  yt: {label:'YouTube',   ic:'⬆', cls:'yt'},
  tt: {label:'TikTok',    ic:'♪', cls:'tt'},
  ig: {label:'Instagram', ic:'◎', cls:'ig'},
};

function acctChip(k){
  const t = POST[k], s = t.state, m = ACCT[k];
  if(!s.configured) return '';                       // no keys in .env → no chip at all
  if(!t.conn) return `<div class="acct add ${m.cls}" onclick="postConnect('${k}',this)"
      title="Nothing connected to ${m.label} yet${s.redirect ? ' · it will be sent back to ' + esc(s.redirect) : ''}"><span class="ic">${m.ic}</span>
      <span>Connect ${m.label}</span></div>`;
  let name = m.label, sub = '';
  if(k === 'yt'){
    const chs = s.channels || [];
    name = (chs.find(c => c.active) || chs[0] || {}).title || 'a channel';
    sub  = chs.length > 1 ? `${chs.length} channels connected` : 'YouTube';
  }else if(k === 'tt'){
    name = s.user || 'TikTok';
    sub  = s.mode === 'draft' ? 'inbox · you tap Post' : 'posts as ' + (s.privacy || 'SELF_ONLY');
  }else{
    name = '@' + (s.username || 'Instagram'); sub = 'Instagram';
  }
  return `<div class="acct ${m.cls}"><span class="ic">${m.ic}</span>
      <span class="tx"><b>${esc(name)}</b><i>${esc(sub)}</i></span>
      <button class="go" onclick="acctMenu('${k}',this)"
        title="Switch account or disconnect">${(k==='yt' && (s.channels||[]).length>1) ? 'Switch' : 'Manage'}</button>
    </div>`;
}

function renderAccounts(){
  const chips = ['yt','tt','ig'].map(acctChip).filter(Boolean);
  const html = chips.length ? `<span class="lbl">Post to</span>${chips.join('')}` : '';
  for(const id of ['acctBarHome','acctBar','acctBarLive']){
    const el = document.getElementById(id);
    if(el){ el.innerHTML = html; el.classList.toggle('hidden', !chips.length); }
  }
}

function acctMenu(k, btn){
  const s = POST[k].state, items = [];
  if(k === 'yt'){
    const chs = s.channels || [];
    if(chs.length > 1) items.push({hd:'Upload the next clip to'});
    chs.forEach(c => items.push({label:c.title || 'a channel', on:c.active, run:()=>ytUse(c.id)}));
    if(chs.length) items.push({sep:1});
    items.push({label:'Connect another channel', sub:'pick it on Google\'s page', run:()=>postConnect('yt')});
    const act = chs.find(c => c.active);
    if(act) items.push({label:'Disconnect ' + (act.title || 'this'), danger:1, run:()=>ytForget(act.id)});
  }else if(k === 'tt'){
    /* one TikTok account at a time: the token file holds a single pair of keys, so
       switching means letting go of this one before the browser asks for the other. */
    items.push({label:'Switch account…', sub:'then sign in as the other one', run:ttSwitch});
    items.push({label:'Disconnect', danger:1, run:ttForget});
  }else{
    items.push({label:'Reconnect', sub:'sign in again to change account', run:()=>postConnect('ig')});
  }
  openMenu(btn, items);
}

async function ttSwitch(){
  await fetch('/api/tiktok/forget', {method:'POST'}).catch(()=>{});
  await ytStatus();
  toast('Signed out here — in the tab that opens, sign in as the account you want');
  postConnect('tt');
}

/* a tiny popover: anchored to the button that opened it, flips above when it would
   run off the bottom, closes on outside click or Escape */
let menuEl = null;
function openMenu(btn, items){
  closeMenu();
  const el = document.createElement('div');
  el.className = 'menu';
  el.innerHTML = items.map((it,i)=> it.sep ? '<div class="sep"></div>'
    : it.hd ? `<div class="hd">${esc(it.hd)}</div>`
    : `<button data-i="${i}"${it.danger?' class="danger"':''}><span>${esc(it.label)}`
      + (it.sub ? `<span class="sub">${esc(it.sub)}</span>` : '') + '</span>'
      + (it.on ? '<span class="tick">✓</span>' : '') + '</button>').join('');
  document.body.appendChild(el);
  const r = btn.getBoundingClientRect(), w = el.offsetWidth, h = el.offsetHeight;
  el.style.left = Math.max(8, Math.min(window.innerWidth - w - 8, r.right - w)) + 'px';
  el.style.top  = (r.bottom + 6 + h > window.innerHeight
                   ? Math.max(8, r.top - h - 6) : r.bottom + 6) + 'px';
  el.addEventListener('click', e=>{
    const b = e.target.closest('button'); if(!b) return;
    const it = items[+b.dataset.i]; closeMenu(); if(it && it.run) it.run();
  });
  menuEl = el;
  setTimeout(()=>document.addEventListener('pointerdown', menuOutside, true), 0);
  document.addEventListener('keydown', menuKey, true);
}
function menuOutside(e){ if(menuEl && !menuEl.contains(e.target)) closeMenu(); }
function menuKey(e){ if(e.key === 'Escape') closeMenu(); }
function closeMenu(){
  if(menuEl){ menuEl.remove(); menuEl = null; }
  document.removeEventListener('pointerdown', menuOutside, true);
  document.removeEventListener('keydown', menuKey, true);
}

async function ttForget(){
  const r = await fetch('/api/tiktok/forget', {method:'POST'});
  if(!r.ok){ const j = await r.json().catch(() => ({}));
             toast(j.detail || 'Could not disconnect'); return; }
  await ytStatus();
  toast('TikTok disconnected — click Connect TikTok and sign in as the account you want');
}

/* The provider decides whether the sign-in works by matching one exact string, and it
   says so on its own page in another tab while this page sits there looking fine. So
   the first Connect shows the string we are about to send, with a copy button, before
   the browser leaves. */
function postConnect(k, btn){
  const t = POST[k];
  if(!btn || t.conn) return openConsent(k);
  const uri = t.state.redirect || '';
  const items = [{hd: 'Sign in to ' + t.name}];
  if(uri) items.push({label: 'Copy the address it must return to', sub: uri,
                      run: () => copyText(uri)});
  if(t.state.note) items.push({label: 'About this app', sub: t.state.note,
                               run: () => toast(t.state.note)});
  items.push({sep: 1}, {label: 'Open the sign-in page', run: () => openConsent(k)});
  openMenu(btn, items);
}

function copyText(s){
  if(navigator.clipboard && navigator.clipboard.writeText)
    return navigator.clipboard.writeText(s).then(() => toast('Copied — paste it into the '
        + 'redirect-URI list')).catch(() => toast(s));
  toast(s);
}

async function openConsent(k){
  const t = POST[k];
  const r = await fetch(t.connect);
  const j = await r.json().catch(() => ({}));
  if(!r.ok || !j.url){ toast(j.detail || `Could not start the ${t.name} sign-in`); return; }
  window.open(j.url, '_blank');
  toast(`Sign in to ${t.name} in the new tab, then come back here`);
  for(let i = 0; i < 30; i++){                 // the tab comes back with the code; notice it
    await new Promise(r => setTimeout(r, 2000));
    try{
      const s = await (await fetch(t.status)).json();
      if(s.connected){ await ytStatus(); toast(`Connected to ${t.name}`); return; }
    }catch(e){}
  }
}

async function ytUse(id){
  const r = await fetch('/api/youtube/use', {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({channel_id: id})});
  if(!r.ok){ toast('Could not switch channels'); return; }
  await ytStatus();
  const c = (POST.yt.state.channels || []).find(x => x.id === id);
  toast(`Uploads now go to ${c ? c.title : 'that channel'}`);
}

async function ytForget(id){
  if(!confirm('Disconnect that YouTube channel? Nothing is deleted on YouTube — '
              + 'you can connect it again any time.')) return;
  const r = await fetch('/api/youtube/forget', {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({channel_id: id})});
  if(!r.ok){ const j = await r.json().catch(() => ({}));
             toast(j.detail || 'Could not disconnect'); return; }
  await ytStatus(); toast('Channel disconnected');
}

/* the buttons under each clip — only for the targets that are actually connected.
   encodeURIComponent leaves apostrophes alone, and a hook like "HE DIDN'T SEE IT"
   would otherwise close the onclick attribute early. */
function postButtons(fname, title, tags, liveId, job, rel){
  const q = s => encodeURIComponent(s || '').replace(/'/g, '%27');
  const t = q(title), h = q(tags), r = q(rel);
  return Object.keys(POST).filter(k => POST[k].conn)
    .map(k => `<button onclick="postTo('${k}',this,'${fname}','${t}','${h}','${liveId || ''}','${job || ''}','${r}')">`
             + `${POST[k].icon} ${POST[k].name}</button>`).join('');
}

async function postTo(k, btn, fname, tEnc, hEnc, liveId, job, relEnc){
  const t = POST[k], old = btn.textContent;
  const title = decodeURIComponent(tEnc || ''), tags = decodeURIComponent(hEnc || '');
  const rel = decodeURIComponent(relEnc || '');
  btn.disabled = true; btn.textContent = `${t.icon} ${t.name}…`;
  try{
    const body = {file: fname};
    if(k === 'yt'){
      body.title = title; body.description = tags;
      body.tags = tags.split(/[\s,]+/).filter(Boolean).map(x => x.replace(/^#/, ''));
      if(POST.yt.state.active) body.channel_id = POST.yt.state.active;
    }else{
      body.caption = [title, tags].filter(Boolean).join('\n\n');
    }
    // a library id names the exact file on disk — it wins over job/live ids,
    // which need the originating run to still be in the server's memory
    if(rel) body.rel = rel;
    else if(liveId) body.live_id = liveId; else body.job_id = job || currentJob;
    const r = await fetch(t.post, {method: 'POST', headers: {'Content-Type': 'application/json'},
                                   body: JSON.stringify(body)});
    const j = await r.json().catch(() => ({}));
    if(!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    const link = j.url || j.permalink || '';
    btn.outerHTML = link ? `<a class="dl" href="${link}" target="_blank" rel="noopener">${t.icon} On ${t.name}</a>`
                         : `<span class="dl">${t.icon} ${esc(j.status || 'Sent')}</span>`;
    toast(j.note ? `${t.name}: ${String(j.note).slice(0, 90)}`
                 : `Posted to ${t.name}: ${(j.title || title || fname).slice(0, 50)}`);
  }catch(e){
    btn.disabled = false; btn.textContent = old;
    const msg = String(e.message || e);
    toast(`${t.name}: ` + msg.slice(0, 90));
    const bar = $('#ytBar');
    if(bar){ bar.style.display = ''; bar.innerHTML = `⚠ ${t.name}: ` + esc(msg); }
  }
}
ytStatus();

/* live mode: watch chat → hype spikes → clip them from the VOD */
let liveState = null, liveTimer = null;
let chatLastT = null;   // timestamp of the newest chat line we rendered — drives the "new messages" jump pill

/* ── the stream you are clipping ───────────────────────────────────────────
   Official Twitch embed, built at runtime because player.twitch.tv refuses to
   load unless `parent` equals the hostname that is embedding it — so the value
   can only come from location.hostname, never from static markup. Both
   loopback spellings go in so 127.0.0.1:8080 and localhost:8080 both work.
   The channel name has already been checked against ^[a-z0-9_]{3,30}$ by
   liveStart, and it is url-encoded again here, so nothing user-typed reaches
   the src unescaped. It is muted on purpose: browsers refuse autoplay with
   sound, and the recorder never needs the audio. */
const LP_OFF = $('#lpStage').innerHTML;
let lpChan = '', lpMuted = true, lpWatch = null, lpLoaded = false;
const lpPref = k => { try { return localStorage.getItem(k); } catch (e) { return null; } };
const lpSet = (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} };

/* Measured, not assumed: player.twitch.tv answers with the real player for
   parent=127.0.0.1, parent=localhost and parent=<any real domain>, but for an
   IP-literal parent it 302s to /embed-error.html?errorCode=InvalidParent. So a
   frame built while ClipSmith is being viewed as http://192.168.1.185:8080 can
   never play — say that out loud instead of showing a grey rectangle. */
const lpOkHost = h => h === 'localhost' || /^127\.\d+\.\d+\.\d+$/.test(h);
const lpIpish = h => /^\d{1,3}(\.\d{1,3}){3}$/.test(h) || /^\[?[0-9a-f]*:[0-9a-f:]*\]?$/i.test(h);

function lpNotice(kind){
  clearTimeout(lpWatch);
  const url = 'https://www.twitch.tv/' + encodeURIComponent(lpChan || '');
  const why = kind === 'ip'
    ? `<b>Twitch will not embed from an IP address.</b> You opened ClipSmith as
       <code>${esc(location.host || 'an IP address')}</code>, and its player only accepts a hostname.`
    : `<b>The Twitch player never loaded.</b> A privacy blocker or extension is the
       usual cause — sometimes the streamer has switched embedding off.`;
  const fix = kind === 'ip'
    ? `Open <code>http://localhost:8080</code> on the PC itself and it plays right here.`
    : `Nothing else depends on it — chat watching and recording pull their own copy.`;
  $('#lpStage').innerHTML = `<div class="poff"><div style="font-size:24px">📡</div>
      <p>${why}</p><p>${fix}</p>
      <a class="btn ghost" style="text-decoration:none;display:inline-block"
         href="${url}" target="_blank" rel="noopener">▶ Open ${esc(lpChan || 'the stream')} on Twitch</a></div>`;
  $('#lpSound').disabled = true; $('#lpSound').classList.remove('on');
}

function lpSrc(ch, muted){
  const host = encodeURIComponent(location.hostname || '127.0.0.1');
  return 'https://player.twitch.tv/?channel=' + encodeURIComponent(ch) +
         '&parent=' + host + (host === '127.0.0.1' ? '&parent=localhost' : '') +
         '&autoplay=true&muted=' + (muted ? 'true' : 'false');
}
function lpMount(){
  if(!lpChan) return;
  clearTimeout(lpWatch);
  const host = location.hostname || '';
  if(lpIpish(host) && !lpOkHost(host)){ lpNotice('ip'); return; }
  lpLoaded = false;
  $('#lpSound').disabled = false;
  $('#lpStage').innerHTML =
    '<iframe id="lpFrame" src="' + lpSrc(lpChan, lpMuted) + '"' +
    ' allow="autoplay; fullscreen; encrypted-media" allowfullscreen></iframe>' +
    (lpMuted ? '<button class="unmute" id="lpUnmute">🔊 Turn the sound on</button>' : '');
  const f = $('#lpFrame');
  if(f) f.onload = () => { lpLoaded = true; clearTimeout(lpWatch); };
  lpWatch = setTimeout(() => { if(!lpLoaded) lpNotice('slow'); }, 9000);
  $('#lpSound').textContent = lpMuted ? '🔇' : '🔊';
  $('#lpSound').classList.toggle('on', !lpMuted);
}
function lpStop(){
  clearTimeout(lpWatch);
  $('#lpStage').innerHTML = LP_OFF;
  $('#lpSound').textContent = '🔇'; $('#lpSound').disabled = false; $('#lpSound').classList.remove('on');
}
function lpOpen(ch){
  lpChan = ch; lpMuted = true;
  $('#lpName').textContent = ch;
  $('#lpOpen').href = 'https://www.twitch.tv/' + encodeURIComponent(ch);
  const hidden = lpPref('lpHidden') === '1';
  $('#livePlayer').classList.toggle('off', hidden);
  $('#lpHide').textContent = hidden ? '👁' : '🙈';
  hidden ? lpStop() : lpMount();
}
$('#lpStage').onclick = e => {
  if(e.target.closest('#lpLoad')){
    // after a page refresh liveState is gone, so fall back to whatever is typed in
    // the channel box rather than silently doing nothing
    if(!lpChan){
      const ch = ($('#liveCh').value || '').trim().replace(/^#/, '').toLowerCase();
      if(!/^[a-z0-9_]{3,30}$/.test(ch)){ toast('Type the channel name first'); return; }
      lpChan = ch; $('#lpName').textContent = ch;
      $('#lpOpen').href = 'https://www.twitch.tv/' + encodeURIComponent(ch);
    }
    lpSet('lpHidden', '0'); $('#livePlayer').classList.remove('off');
    $('#lpHide').textContent = '🙈'; lpMount();
  }else if(e.target.closest('#lpUnmute')){ lpMuted = false; lpMount(); }
};
$('#lpSound').onclick = () => { if(lpChan){ lpMuted = !lpMuted; lpMount(); } };
$('#lpWide').onclick = () => $('#lpWide').classList.toggle('on', $('#livePlayer').classList.toggle('wide'));
$('#lpHide').onclick = () => {
  const off = $('#livePlayer').classList.toggle('off');
  lpSet('lpHidden', off ? '1' : '0');
  $('#lpHide').textContent = off ? '👁' : '🙈';
  off ? lpStop() : lpMount();
};
let liveMinutes = 0;            // 0 = watch until I stop it
let hintState = {exists:null, live:false}, armedOffline = false;
let sugRows = [], sugIdx = -1, sugTimer = null;

document.querySelectorAll('#liveChips .chip').forEach(b => b.onclick = () => {
  document.querySelectorAll('#liveChips .chip').forEach(x => x.classList.toggle('on', x === b));
  liveMinutes = +b.dataset.min;
});

function autoNote(){
  $('#liveAutoNote').innerHTML = $('#liveAuto').checked
    ? 'Each clip takes <b>15 s before</b> chat starts going off and <b>10 s after</b> it calms down, '
      + 'then renders straight away. This records the live video while you watch (~80 MB/min; only the '
      + 'last 20 minutes stay on disk). Lengths: <code>CLIPSMITH_LIVE_PRE</code> / <code>_POST</code>.'
    : 'Auto-clip is off — ClipSmith only notes the timestamps, and you paste the VOD link afterwards '
      + 'to cut them. Nothing is recorded.';
}
$('#liveAuto').onchange = autoNote; autoNote();

const recents = () => { try{ return JSON.parse(localStorage.getItem('cs-live-recent') || '[]'); }catch(e){ return []; } };
function saveRecent(ch){ try{ localStorage.setItem('cs-live-recent',
  JSON.stringify([ch, ...recents().filter(c => c !== ch)].slice(0, 6))); }catch(e){} }

function pill(r){ return r.live ? '<span class="livepill on">LIVE</span>'
                                : '<span class="livepill off">OFFLINE</span>'; }
function sugRow(r){
  const img = r.avatar ? `<img src="${esc(r.avatar)}" alt="" loading="lazy">`
                       : `<img style="visibility:hidden" alt="">`;
  const meta = r.live
    ? ([r.viewers ? r.viewers.toLocaleString() + ' watching' : 'chat is active', r.game, r.stream_title]
        .filter(Boolean).join(' · '))
    : 'offline — chat will be quiet';
  return `<div class="sugrow" data-ch="${esc(r.name)}">${img}<div class="sugtxt">
            <div class="sugname"><span>${esc(r.display_name)}</span>${pill(r)}</div>
            <div class="sugmeta">${esc(meta)}</div></div></div>`;
}
function showSug(html){
  const b = $('#liveSug');
  if(html == null){ b.classList.add('hidden'); b.innerHTML = ''; sugRows = []; sugIdx = -1; return; }
  b.innerHTML = html; b.classList.remove('hidden');
  sugRows = [...b.querySelectorAll('.sugrow')]; sugIdx = sugRows.length ? 0 : -1; markSug();
}
function markSug(){ sugRows.forEach((r,i)=> r.classList.toggle('sel', i === sugIdx)); }

async function suggestFor(term){
  term = (term || '').trim().replace(/^#/,'').toLowerCase();
  if(!term){                                  // empty box → channels you watched before
    const rs = recents().slice(0, 6);
    if(!rs.length){ showSug(null); return; }
    showSug('<div class="sugempty">Recently watched</div>');
    const rows = await Promise.all(rs.map(c => fetch('/api/live/channel?name='+encodeURIComponent(c))
                                        .then(r=>r.ok?r.json():null).catch(()=>null)));
    showSug('<div class="sugempty">Recently watched</div>' + rows.filter(Boolean).map(sugRow).join(''));
    return;
  }
  if(term.length < 2){ showSug(null); return; }
  try{
    const j = await (await fetch('/api/live/suggest?q='+encodeURIComponent(term))).json();
    const res = j.results || [];
    if(!res.length){ showSug(`<div class="sugempty">No Twitch channel called <b>${esc(term)}</b> — check the spelling.</div>`); return; }
    showSug(res.map(sugRow).join(''));
    if(j.mode === 'exact') setHint(res[0]);
  }catch(e){ showSug(null); }
}
function setHint(r){
  hintState = {exists:r.exists, live:!!r.live}; armedOffline = false;
  $('#liveGo').textContent = '🔴 Start watching';
  $('#liveHint').innerHTML = r.live
    ? `<b style="color:var(--green)">● ${esc(r.display_name)} is live</b> — ready to watch.`
    : (r.exists ? `<b style="color:var(--amber)">● ${esc(r.display_name)} is offline</b> — start this while they stream.`
                : `Pick a channel that is live right now.`);
}
$('#liveCh').addEventListener('input', () => { clearTimeout(sugTimer); sugTimer = setTimeout(()=>suggestFor($('#liveCh').value), 320); });
$('#liveCh').addEventListener('focus', () => suggestFor($('#liveCh').value));
$('#liveCh').addEventListener('keydown', e => {
  if(e.key === 'Escape'){ showSug(null); return; }
  if(e.key === 'ArrowDown' || e.key === 'ArrowUp'){
    if(!sugRows.length) return; e.preventDefault();
    sugIdx = (sugIdx + (e.key === 'ArrowDown' ? 1 : -1) + sugRows.length) % sugRows.length;
    markSug(); sugRows[sugIdx].scrollIntoView({block:'nearest'}); return;
  }
  if(e.key === 'Enter'){
    e.preventDefault();
    if(sugIdx >= 0 && sugRows[sugIdx]){ $('#liveCh').value = sugRows[sugIdx].dataset.ch; showSug(null); }
    liveStart();
  }
});
$('#liveSug').onclick = e => {
  const row = e.target.closest('.sugrow'); if(!row) return;
  $('#liveCh').value = row.dataset.ch; showSug(null);
  fetch('/api/live/channel?name='+encodeURIComponent(row.dataset.ch))
      .then(r=>r.ok?r.json():null).then(j=>{ if(j) setHint(j); }).catch(()=>{});
};
document.addEventListener('click', e => { if(!e.target.closest('.searchwrap')) showSug(null); });

async function liveStart(){
  tvUnmount();
  const raw = $('#liveCh').value.trim();
  const isUrl = /^https?:\/\//i.test(raw);
  const isTiktok = isUrl && /tiktok\.com/i.test(raw);
  let ch = raw;
  if(isUrl){
    if(isTiktok){
      const m = raw.match(/@([A-Za-z0-9_.\-]{2,30})/);
      ch = (m ? m[1] : 'tiktok-live').toLowerCase();
    }else if(/twitch\.tv/i.test(raw)){
      const m = raw.match(/twitch\.tv\/([A-Za-z0-9_]{3,30})/);
      ch = m ? m[1].toLowerCase() : '';
    }else{ toast('Only Twitch and TikTok live links work here'); return; }
    if(!ch){ toast('Could not read a channel out of that link'); return; }
  }else{
    ch = raw.replace(/^#/,'').toLowerCase();
    if(!/^[a-z0-9_]{3,30}$/.test(ch)){
      toast('Type a Twitch channel name (3–30 letters, numbers, _) or paste a TikTok live link');
      return;
    }
  }
  if(!isUrl && !armedOffline && hintState.exists && !hintState.live){
    armedOffline = true;
    $('#liveGo').textContent = '⚠ Offline — click again to watch anyway';
    toast(ch + ' looks offline. Click Start again if they are streaming a rerun with live chat.');
    return;
  }
  armedOffline = false;
  if(liveState && liveState.status === 'watching'){ try{ await fetch(`/api/live/${liveState.id}/stop`,{method:'POST'}); }catch(e){} }
  $('#liveGo').disabled = true; $('#liveGo').textContent = 'Connecting…';
  const auto = $('#liveAuto').checked;
  try{
    const r = await fetch('/api/live/watch',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({channel: raw, minutes:liveMinutes, auto_clip:auto,
                           res:$('#res').value, zoom:$('#zoom').checked,
                           music:$('#music').checked, cta:$('#cta').value})});
    const j = await r.json(); if(!r.ok) throw new Error(typeof j.detail==='string'? j.detail : 'could not start');
    liveState = {id:j.live_id, channel:j.channel, platform:j.platform||'twitch',
                 minutes:j.minutes, until_stop:j.until_stop,
                 auto:!!j.auto_clip, pre:j.pre||15, post:j.post||10,
                 spikes:[], clips:[], pending:0, rec:null, status:'watching', pre:15, post:10};
    saveRecent(j.channel);
    const tiktok = liveState.platform === 'tiktok';
    if(tiktok){
      // no Twitch embed for a TikTok stream — the recorder and Clip now are the show
      $('#livePlayer').classList.add('off'); lpStop();
      $('#liveOpenSrc').classList.remove('hidden');
      $('#liveOpenSrc').href = j.target || ('https://www.tiktok.com/@' + j.channel + '/live');
      $('#tvPlayer').classList.remove('hidden');
      $('#tvName').textContent = '@' + j.channel;
      $('#chatSrc').textContent = 'TikTok guest feed';
      $('#tvOpen').href = j.target || ('https://www.tiktok.com/@' + j.channel + '/live');
      // the player is mounted by the poll once the recorder has a segment to
      // play — hls.js kills itself on a playlist with nothing in it
      $('#liveTitle').textContent = 'Recording TikTok live — @' + j.channel;
      $('#liveNote').innerHTML = j.until_stop
        ? 'TikTok live chat rides a guest WebSocket feed — when it connects, hype spikes auto-clip just like Twitch; <b>✂ Clip now</b> cuts the moment you press it either way. Recording until you <b>Stop</b>.'
        : `Recording for the next <b>${Math.round(j.minutes)} min</b> — chat spikes auto-clip when the feed connects; <b>✂ Clip now</b> cuts the moment you press it.`;
    }else{
      tvUnmount();
      lpOpen(j.channel);
      $('#chatSrc').textContent = 'Twitch IRC';
      $('#liveTitle').textContent = 'Watching chat — #' + j.channel;
      $('#liveNote').innerHTML = j.until_stop
        ? 'Listening until you hit <b>Stop watching</b> — spikes show up here the moment chat goes off.'
        : `Listening for the next <b>${Math.round(j.minutes)} min</b> — spikes show up here as chat goes off.`;
    }
    $('#liveBadge').innerHTML = '<span class="dot" style="background:var(--red);box-shadow:0 0 8px var(--red)"></span> LIVE';
    $('#liveClipNow').classList.toggle('hidden', !(tiktok || liveState.auto));
    $('#liveOpenSrc').classList.toggle('hidden', !tiktok);
    $('#liveSpikes').innerHTML = ''; $('#liveVod').classList.add('hidden');
    chatLastT = null; $('#chatJump').classList.add('hidden');
    $('#liveClipsWrap').classList.add('hidden'); $('#liveClips').innerHTML = '';
    liveClipsSig = ''; spikesSig = '';
    $('#liveZip').classList.add('hidden');
    $('#lsRecWrap').classList.toggle('hidden', !(tiktok || liveState.auto));
    $('#liveStop').disabled = false;
    show('liveSec'); livePoll();
  }catch(err){ toast(err.message); }
  $('#liveGo').disabled = false; $('#liveGo').textContent = '🔴 Start watching';
}
async function livePoll(){
  clearTimeout(liveTimer);
  try{
    const j = await (await fetch(`/api/live/${liveState.id}/status`)).json();
    liveState.spikes = j.spikes || []; liveState.status = j.status; liveState.error = j.error;
    liveState.clips = j.clips || []; liveState.pending = j.pending || 0; liveState.rec = j.rec;
    const chatBox = $('#liveChat');
    if(chatBox && Array.isArray(j.chat)){
      const near = chatBox.scrollHeight - chatBox.scrollTop - chatBox.clientHeight < 40;
      // lines that fall inside a hype window get marked, so the chat and the
      // spikes list tell the same story at a glance
      const sp = liveState.spikes || [];
      chatBox.innerHTML = j.chat.map(m => {
        const hot = sp.some(s => m.t >= (s.t0 ?? 0) - 2 && m.t <= (s.t1 ?? 0) + 2);
        return `<div class="chatline${hot ? ' hot' : ''}"><span class="ct">[${fmt(m.t)}]</span> ${esc(m.text)}</div>`;
      }).join('');
      if(near){ chatBox.scrollTop = chatBox.scrollHeight; }
      else{
        // scrolled up to read history: count what arrived since and offer a jump
        const add = chatLastT == null ? 0 : j.chat.filter(m => m.t > chatLastT).length;
        const jb = $('#chatJump');
        if(jb && add > 0){ jb.classList.remove('hidden'); jb.textContent = '↓ ' + add; }
      }
      if(j.chat.length) chatLastT = j.chat[j.chat.length - 1].t;
    }
    if(j.chat_error && !liveState.chatWarned){
      liveState.chatWarned = true;
      $('#liveNote').innerHTML = 'TikTok chat feed failed: ' + esc(j.chat_error) +
        ((j.chat_error || '').includes('DEVICE_BLOCKED')
          ? ' — TikTok has fingerprint-blocked guest connections from this '
            + 'machine. Log in instead: CLIPSMITH_TIKTOK_SESSIONID and '
            + 'CLIPSMITH_TIKTOK_IDC (the tt-target-idc cookie) in .env, or wait '
            + 'for the block to lift.'
          : ' — recording and ✂ Clip now still work; auto-clip waits for the feed.');
    }
    if(liveState.platform === 'tiktok' && !(j.rec || {}).recorded
       && (j.elapsed || 0) > 15 && !liveState.recWait){
      liveState.recWait = true;
      $('#liveNote').innerHTML += '<br>⏳ Recording hasn’t started — if the room is '
        + 'age-restricted or offline, add CLIPSMITH_TIKTOK_SESSIONID to .env and '
        + 'check the stream is up.';
    }
    if(j.rec && j.rec.error && !liveState.recWarned){
      liveState.recWarned = true;
      $('#liveNote').innerHTML += '<br>⚠ Recorder: ' + esc(j.rec.error) +
        ' — an age-restricted TikTok room needs CLIPSMITH_TIKTOK_SESSIONID in .env.';
    }
    // the reason a spinning buffer view never starts belongs inside the player,
    // not only in the note below the fold — this is the thing people screenshot
    const tw = $('#tvWarn');
    if(tw && !$('#tvPlayer').classList.contains('hidden')){
      const recErr = (j.rec || {}).error || '';
      if(recErr){
        tw.innerHTML = '⚠ Recorder: ' + esc(recErr) +
          (/ffmpeg|ffprobe/.test(recErr) ? ' — install ffmpeg and ffprobe and put them on PATH, then restart ClipSmith.'
            : /not (currently )?live/i.test(recErr) ? ' — if the stream is up, this room turns guests away: put your TikTok `sessionid` and `tt-target-idc` cookies in .env as CLIPSMITH_TIKTOK_SESSIONID and CLIPSMITH_TIKTOK_IDC.'
            : '');
        tw.classList.remove('hidden');
      }else if(liveState.platform === 'tiktok' && !(j.rec || {}).recorded
               && (j.elapsed || 0) > 20 && j.status === 'watching'){
        tw.textContent = '⏳ Nothing on disk to play yet — the recorder writes its first segment a few '
          + 'seconds into the stream. Still here after a minute? Check ffmpeg/ffprobe are on PATH, '
          + 'and for an age-restricted room add CLIPSMITH_TIKTOK_SESSIONID to .env.';
        tw.classList.remove('hidden');
      }else{
        tw.classList.add('hidden');
      }
    }
    // mount (or re-mount) the buffer view the moment there is something to play
    if(liveState.platform === 'tiktok' && !tvMounted && j.status === 'watching'
       && ((j.rec || {}).segments || 0) > 0){
      tvMount(liveState.id);
    }
    liveState.pre = j.pre ?? liveState.pre; liveState.post = j.post ?? liveState.post;
    $('#lsElapsed').textContent = fmt(j.elapsed) + (j.until_stop ? '' : ' / ' + fmt((j.minutes||0)*60));
    $('#lsMsgs').textContent = (j.msgs||0).toLocaleString();
    $('#lsRate').textContent = j.elapsed > 5 ? Math.round((j.msgs||0) / (j.elapsed/60)) : '—';
    $('#lsSpikes').textContent = liveState.spikes.length;
    if(j.auto){ const r = j.rec || {};
      $('#lsRec').textContent = r.recorded ? fmt(r.recorded) : (r.error ? '⚠' : '…'); }
    renderSpikes(liveState.spikes);
    renderLiveClips();
    if(j.status === 'watching'){ liveTimer = setTimeout(livePoll, 1000); }
    else if(j.status === 'done'){ finishLive(); }
    else { tvUnmount();
           $('#liveBadge').innerHTML = '<span class="dot" style="background:var(--red)"></span> STOPPED';
           $('#liveNote').textContent = '⚠ ' + (j.error || 'The chat connection dropped.');
           $('#liveStop').disabled = true; }
  }catch(e){ liveTimer = setTimeout(livePoll, 3000); }
}
function clipFor(sp){
  return (liveState?.clips || []).find(c => Math.abs((c.raw0 ?? 0) - (sp.raw0 ?? 0)) < 0.6) || null;
}
/* The poll repaints every second; rebuilding these lists unconditionally would
   destroy a <video> mid-playback, so each render first checks whether anything
   it shows actually changed and leaves the DOM alone when nothing did. */
let liveClipsSig = '', spikesSig = '';
function renderSpikes(sp){
  const box = $('#liveSpikes');
  const sig = sp.map(s => [s.t0, s.t1, s.msgs, s.hype, s.peak, s.src || ''].join('~')).join('|');
  if(sig === spikesSig) return;
  spikesSig = sig;
  if(!sp.length){ box.innerHTML = '<div class="pmsg" style="margin-top:12px">No spikes yet — chat is steady. '
    + 'The bar is 3× this channel\'s own median, so quiet streams still get caught.</div>'; return; }
  box.innerHTML = '<div class="fglabel" style="margin-top:14px">Hype spikes — newest first</div>' +
    [...sp].sort((a,b)=>b.t0-a.t0).map(s => {
      const c = clipFor(s);
      let chip = '';
      if(liveState?.auto){
        const txt = !c ? '…' : ({queued:'🎬 queued', cutting:'✂ cutting',
                                 rendering:'⏳ rendering', done:'✅ clipped', error:'⚠ failed'}[c.status] || c.status);
        chip = `<span class="tag" style="${c&&c.status==='error'?'color:var(--red)':c&&c.status==='done'?'color:var(--green)':''}">${txt}</span>`;
      }
      return `<div class="spikerow">
        <span class="fl">${s.src === 'audio' ? '🔊' : '🔥'}</span>
        <span class="tw">${fmt(s.raw0 ?? s.t0)} → ${fmt(s.raw1 ?? s.t1)}</span>
        <span class="meta">${s.msgs} msgs · ${s.hype} hype · peak ${Math.round(s.peak)}</span>${chip}
      </div>`;
    }).join('');
}
function liveCard(c){
  if(c.status !== 'done'){
    const label = {queued:`waiting for chat to calm down, then it takes ${fmt(c.t1-c.t0)} from ${fmt(c.t0)}`,
                   cutting:'cutting the moment out of the recording',
                   rendering:(c.stage || 'rendering the clip'),
                   error:(c.error || 'this one failed')}[c.status] || c.status;
    return `<div class="card clip"><div class="vwrap" style="filter:saturate(.35)">
        <div style="aspect-ratio:9/16;display:flex;align-items:center;justify-content:center;font-size:34px">
          ${c.status==='error'?'⚠':'🎬'}</div></div>
      <div class="cbody"><h3>${c.status==='error'?'Spike at '+fmt(c.t0)+' — failed':'Spike at '+fmt(c.t0)}</h3>
        <p class="reason">${esc(label)}</p>
        ${c.status==='rendering'?'<div class="bar" style="margin-top:8px"><i style="width:65%"></i></div>':''}
      </div></div>`;
  }
  const b = c.breakdown || {};
  return `<div class="card clip">
    <div class="vwrap">
      <video controls preload="metadata" src="${c.url}"></video>
      <div class="score" style="--sc:${scoreColor(c.score||0)}">${c.score||0}<small>/99</small></div>
      <div class="tchip">⏱ ${fmt(c.t0)} · ${fmt(c.duration||0)} ·
        ${{chat:'🔥 chat', audio:'🔊 loud', press:'✋ manual'}[c.src || 'chat'] || '🔥 chat'}</div>
    </div>
    <div class="cbody">
      <h3>${esc(c.title || 'Clip ' + c.n)}</h3>
      ${c.hook ? `<div class="hookline"><span class="hl">On-screen hook</span><b>${esc(c.hook)}</b></div>` : ''}
      <div class="bd">
        <div class="m"><span>Hook ${b.hook||0}</span>${bar(b.hook||0)}</div>
        <div class="m"><span>Flow ${b.flow||0}</span>${bar(b.flow||0)}</div>
        <div class="m"><span>Value ${b.value||0}</span>${bar(b.value||0)}</div>
        <div class="m"><span>Trend ${b.trend||0}</span>${bar(b.trend||0)}</div>
      </div>
      <div class="cfoot">
        <a class="dl" href="${c.url}" download>⬇ Download</a>
        <button onclick="copyMeta('${encodeURIComponent(c.title||'')}','')">Copy title</button>
        ${postButtons(c.url.split('/').pop(), c.title || ('Clip ' + c.n), '', liveState.id)}
      </div>
    </div>
  </div>`;
}
function renderLiveClips(){
  const cl = liveState?.clips || [];
  if(!cl.length){ $('#liveClipsWrap').classList.add('hidden'); return; }
  const sig = [...cl].sort((a, b) => a.n - b.n).map(c =>
      [c.n, c.status, c.file || '', c.stage || '', c.duration || '',
       c.title || '', c.score || '', c.hook || ''].join('~')).join('|');
  if(sig === liveClipsSig) return;      // same cards on screen: leave the players alone
  liveClipsSig = sig;
  const done = cl.filter(c => c.status === 'done').length;
  const busy = cl.filter(c => c.status === 'queued' || c.status === 'cutting' || c.status === 'rendering').length;
  $('#liveClipsWrap').classList.remove('hidden');
  $('#liveClipsHead').innerHTML = `Clips from this live: <b style="color:var(--green)">${done}</b> clipped`
    + (busy ? ` · <span style="color:var(--amber)">${busy} more ${busy===1?'is':'are'} rendering</span>` : '')
    + ` <span style="color:var(--muted);font-weight:400">from ${cl.length} spike${cl.length!==1?'s':''}</span>`;
  $('#liveClips').innerHTML = [...cl].sort((a,b)=>b.n-a.n).map(liveCard).join('');
  const zip = $('#liveZip');
  zip.classList.toggle('hidden', !done);
  zip.href = `/api/live/${liveState.id}/zip`;
}
function finishLive(){
  tvUnmount();
  const n = liveState.spikes.length;
  const done = (liveState.clips || []).filter(c => c.status === 'done').length;
  const busy = (liveState.clips || []).some(c => c.status !== 'done' && c.status !== 'error');
  $('#liveBadge').innerHTML = '<span class="dot" style="background:var(--green)"></span> DONE';
  $('#liveStop').disabled = true;
  if(liveState.auto){
    $('#liveNote').innerHTML = n
      ? (busy ? `Watched <b>#${liveState.channel}</b> — the last of the <b>${n}</b> spikes is still rendering.`
              : `Watched <b>#${liveState.channel}</b> and turned <b>${n}</b> hype spike${n!==1?'s':''} into <b>${done}</b> clip${done!==1?'s':''}. Download them above.`)
      : 'No hype spikes in that window, so nothing to clip. Try a longer watch.';
    if(done) toast(`${done} clip${done!==1?'s':''} ready`);
    return;
  }
  $('#liveNote').innerHTML = n
    ? `Watched <b>#${liveState.channel}</b> for ${fmt(liveState.spikes.reduce((m,s)=>Math.max(m,s.t1),0))} and caught <b>${n} hype spike${n!==1?'s':''}</b>. `
      + 'Paste the VOD link below — ClipSmith cuts exactly those windows.'
    : 'No hype spikes in that window. Try a longer watch, or clip the VOD the normal way.';
  $('#liveVod').classList.toggle('hidden', !n);
  if(n) toast(`${n} hype spike${n!==1?'s':''} captured`);
}
/* the TikTok live view plays the recorder's own buffer through hls.js — the same
   bytes the clips get cut from, so nothing here can desync from what gets clipped */
let tvHls = null, tvMounted = false;
/* hls.js fatal details, in words — a code like "levelLoadError" means nothing to
   whoever is watching the spinner */
const TV_WHY = {
  levelLoadError: 'the buffer playlist stopped answering',
  manifestLoadError: 'the ClipSmith server stopped answering for the buffer playlist',
  manifestParsingError: 'the buffer playlist came back unreadable',
  levelSwitchError: 'the buffer stream switched into something unplayable',
};
function tvMount(lid){
  const v = $('#tvVideo'); if(!v) return;
  if(tvHls){ tvHls.destroy(); tvHls = null; }
  tvMounted = true;
  const url = `/api/live/${lid}/hls.m3u8`;
  if(window.Hls && Hls.isSupported()){
    tvHls = new Hls({liveSyncDuration: 6, maxBufferLength: 30});
    tvHls.on(Hls.Events.ERROR, (_e, d) => {
      if(!d || !d.fatal) return;
      if(d.details === 'levelEmptyError'){
        // hls.js gives up on a playlist with no segments in it — that is the
        // recorder's buffer being empty, not a broken stream. Drop the player
        // and let the poll mount a fresh one once segments are back.
        tvHls.destroy(); tvHls = null; tvMounted = false;
        return;
      }
      // anything else fatal: say it in the player, where the eye already is,
      // instead of leaving the spinner turning with nothing said
      tvUnmount();
      $('#liveBadge').innerHTML = '<span class="dot" style="background:var(--red)"></span> STOPPED';
      $('#liveNote').textContent = '⚠ Buffer view: ' + (TV_WHY[d.details] || d.details || 'playback failed');
      $('#liveStop').disabled = true;
    });
    tvHls.loadSource(url);
    tvHls.attachMedia(v);
  }else{
    v.src = url;                      // Safari plays HLS natively
  }
}
function tvUnmount(){
  if(tvHls){ tvHls.destroy(); tvHls = null; }
  tvMounted = false;
  const v = $('#tvVideo'); if(v){ v.pause(); v.removeAttribute('src'); v.load(); }
  $('#tvPlayer').classList.add('hidden');
}
$('#liveGo').onclick = liveStart;
/* The TikTok card feeds the same start path — liveStart() detects the link and
   switches the whole watch screen to the recorder + buffer view. */
$('#tvGo').onclick = () => { $('#liveCh').value = $('#tvLink').value.trim(); liveStart(); };
/* chat pane: jumping back to the live edge, and hiding the pill once you're there */
$('#chatJump').onclick = () => { const b = $('#liveChat'); b.scrollTop = b.scrollHeight; $('#chatJump').classList.add('hidden'); };
$('#liveChat').addEventListener('scroll', () => {
  const b = $('#liveChat');
  if(b.scrollHeight - b.scrollTop - b.clientHeight < 40) $('#chatJump').classList.add('hidden');
});
$('#liveClipNow').onclick = async () => {
  if(!liveState || liveState.status !== 'watching') return;
  const btn = $('#liveClipNow'); btn.disabled = true;
  try{
    const r = await fetch(`/api/live/${liveState.id}/clip-now`, {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify({})});
    const j = await r.json();
    if(!r.ok) throw new Error(typeof j.detail==='string'? j.detail : 'could not queue that clip');
    toast(`Clip ${j.n} queued — ${fmt(j.t0)}–${fmt(j.t1)}`);
  }catch(e){ toast(e.message); }
  btn.disabled = false;
};
$('#liveCh').addEventListener('keydown', e=>{ if(e.key==='Enter') liveStart(); });
$('#liveStop').onclick = async () => { if(!liveState) return;
  $('#liveStop').disabled = true;
  try{ await fetch(`/api/live/${liveState.id}/stop`,{method:'POST'}); }catch(e){}
  setTimeout(livePoll, 1200); };
$('#liveBack').onclick = () => { lpStop(); show('heroSec'); };

$('#vodGo').onclick = async () => {
  const url = $('#vodUrl').value.trim();
  if(!url){ toast('Paste the VOD link first'); return; }
  const off = Math.max(0, +$('#vodOffset').value || 0);
  // same window auto-clip would have cut: pre seconds before chat went off, post after
  const pre = liveState?.pre ?? 15, post = liveState?.post ?? 10;
  const sp = (liveState?.spikes || []).map(s =>
    [Math.max(0, (s.raw0 ?? s.t0) - pre) + off, (s.raw1 ?? s.t1) + post + off]);
  if(!sp.length){ toast('No spikes to clip'); return; }
  $('#vodGo').disabled = true; $('#vodGo').textContent = 'Checking VOD…';
  try{
    const r = await fetch('/api/probe',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({src:url})});
    const j = await r.json(); if(!r.ok) throw new Error(typeof j.detail==='string'? j.detail : 'could not read that VOD');
    const dur = j.duration || null;
    const tf = Math.max(0, Math.min(...sp.map(s=>s[0])) - 120);
    let tt = Math.max(...sp.map(s=>s[1])) + 120;
    if(dur) tt = Math.min(tt, dur);
    pendingSpikes = sp.map(s => [Math.max(0, s[0]-tf), Math.max(0, s[1]-tf)]);   // section-relative
    beginJob(url, tf, tt);
  }catch(err){ toast(err.message); }
  $('#vodGo').disabled = false; $('#vodGo').textContent = '✂ Clip the spikes';
};

$('#again').onclick = () => { uploadedPath=null; $('#file').value=''; $('#src').value='';
  $('#drop').innerHTML='…or <b>drop a video file</b> here / click to browse'; show('heroSec'); };
