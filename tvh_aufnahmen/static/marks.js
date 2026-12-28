// Schnittmarken einer Aufnahme (Beginn, Werbung von–bis, Ende): nur markiert, die Datei bleibt, wie sie ist.
// Beim Abspielen und Herunterladen lässt sich wählen, ob sie gelten. Hat eine Aufnahme Schnittmarken, zählt die
// automatisch erkannte Werbung für sie nicht mehr (siehe recBlocks).
let MARKS={},CUT={queue:[],done:{},running:null},TSJ=[];  // TSJ: Aufnahmen, deren Anfang noch aus dem Timeshift kommt
async function loadMarks(){try{let t;[MARKS,CUT,t]=await Promise.all([api('/api/marks-all'),api('/api/cut-status'),api('/api/timeshift-status')]);TSJ=t.jobs}catch(e){}}
const tsTag=u=>{const j=TSJ.find(j=>j.uuid==u);return !j?'':j.ask?`<br><button class="tag idle tstag" title="${L('ts.have_tip')}" onclick="event.stopPropagation();tsFirst('${u}',true)">⏪ ${L('ts.have')}</button>`:
 `<br><span class="tag idle" title="${L('ts.front_tip')}">⏪ ${L('ts.front')}</span>`};
// Vor dem Abspielen oder Bearbeiten: Liegt der Anfang der Sendung noch gesichert bereit, fragen, ob er davor soll.
// Ja: sofort zusammenfügen und so lange warten; Nein: endgültig löschen. Gibt die uuid zurück, mit der es weitergeht
// (nach dem Zusammenfügen kann der Eintrag eine andere haben) – oder null: abgebrochen
async function tsFirst(uuid,tag){let f;try{f=await api('/api/timeshift-front?uuid='+uuid)}catch(e){return uuid}
 if(!f.from){if(tag)msg(L('srv.ts_recording'));return uuid}
 const d=document.createElement('dialog');d.className='recask';let shut=false,answer=()=>{};
 d.addEventListener('close',()=>{shut=true;d.remove();answer(null)});
 d.onclick=e=>{const b=e.target.closest('[data-r]');if(b)b.dataset.r?answer(b.dataset.r=='1'):d.close()};
 const ask=f.urgent||new Promise(ok=>{answer=ok});
 if(!f.urgent)d.innerHTML=`<h2>${L('ts.join_q')}</h2><p>${L('ts.join_text',{s:hm(f.start),a:hm(f.from),r:hm(f.rec)})}</p>
  <p class="muted small">${L('ts.join_no_hint')}</p><div class="bar"><button class="b" data-r="1">⏪ ${L('ts.join_yes')}</button>
  <button class="b sec" data-r="0">${L('ts.join_no')}</button><button class="b sec" data-r="">${L('chn.cancel')}</button></div>`;
 document.body.append(d);d.showModal();const yes=await ask;
 if(yes===null)return null;
 if(!yes){d.close();try{TSJ=(await api('/api/timeshift-discard',{uuid})).jobs}catch(e){msg(e.message);return null}
  if(cur=='rec')fillRecordings();return uuid}
 d.innerHTML=`<h2>${L('ts.joining')}</h2><div class="meter"><div style="width:0"></div></div><p id="tswait">${L('ts.join_wait')}</p>
  <p class="muted small">${L('ts.join_close')}</p><div class="bar"><button class="b sec" data-r="">${L('common.close')}</button></div>`;
 let r,start=!f.urgent;
 while(!shut){try{r=await api('/api/timeshift-join',{uuid,start});start=false}catch(e){d.close();msg(e.message);return null}
  if(r.ok||r.error)break;
  if(r.pct!=null&&!shut){const left=r.pct>2?r.since*(100-r.pct)/r.pct:0;d.querySelector('.meter div').style.width=r.pct+'%';
   $('#tswait').textContent=r.pct+' %'+(left?' · '+(left<60?L('ts.left_s'):L('ts.left_m',{n:Math.ceil(left/60)})):'')}
  await new Promise(x=>setTimeout(x,1000))}
 if(shut)return null;d.close();
 if(r.error){msg(r.error);return null}
 await loadMarks();await load();if(tag)msg(L('srv.n_ts_done_front'),true);return r.uuid}
// Was beim Abspielen übersprungen wird – wie skip_blocks in marks.py
function markSkips(m,dur){const keep=[];let t=m.start||0;const stop=m.end||dur;
 for(const [a,b] of m.ads||[]){if(b<=t||a>=stop)continue;if(a>t+.5)keep.push([t,Math.min(a,stop)]);t=Math.max(t,b)}
 if(stop>t+.5)keep.push([t,stop]);const out=[];t=0;
 for(const [a,b] of keep){if(a>t+.5)out.push([t,a]);t=b}if(dur>t+.5)out.push([t,dur]);return out}
// Zustand des Schneidens im Hintergrund (cutter.py): wartet, läuft, fertig oder fehlgeschlagen
const cutState=u=>CUT.running==u?'running':CUT.queue.some(q=>q.uuid==u)?'queued':CUT.done[u]?(CUT.done[u].ok?'ok':'failed'):'';
function markTag(r){const st=cutState(r.uuid),d=CUT.done[r.uuid];
 if(st=='running')return `<br><span class="tag idle">⏳ ✂ ${L('cut.running')}</span>`;
 if(st=='queued')return `<br><span class="tag idle" title="${L('cut.queued_tip')}">✂ ${L('cut.queued')}</span>`;
 if(st=='failed')return `<br><span class="tag" style="color:var(--bad)" title="${esc(d.error||'')}">✂ ${L('cut.failed')}</span>`;
 if(st=='ok'&&!MARKS[r.uuid])return `<br><span class="tag ok" title="${L('cut.ok_tip',{mb:Math.round((d.saved||0)/1048576)})}">✂ ${L(
  'cut.ok')}</span>`;
 return MARKS[r.uuid]?`<br><span class="tag" title="${L('mk.tag_tip')}">✂ ${L('mk.tag')}</span>`:''}

// ---------- Bearbeiten ----------
// Standbild an der gewählten Stelle (vom Server), Schieber und Sprünge; Marken an der aktuellen Stelle setzen
let MK=null;
// Sprünge von links nach rechts immer feiner (4 min … 1 s, dann Schlüsselbild): je Spalte vor (+) und zurück (−)
const MKSTEPS=[240,120,60,30,15,5,1,'k'];
// Klick auf eine Zeit: genau dorthin. Wie beim Ziehen des Schiebers zählt danach keine Sprungtaste mehr – der
// Bilderbogen beginnt dann mit 30 s Abstand (mkFiner)
// edge: angeklickte Grenze ('start', 'end' oder 'adA'/'adB' des ausgewählten Blocks) – der Bilderbogen setzt sie beim Übernehmen neu
function mkAt(t,edge){MK.edge=edge||null;MK.step=null;MK.last='';
 // Grenze einer kurzen Werbung: gleich so fein, dass der Bogen höchstens bis zu ihrer anderen Grenze reicht –
 // als wäre zuletzt die Sprungtaste eine Stufe darüber benutzt worden (danach rechnet auch der Server voraus)
 const a=(edge=='adA'||edge=='adB')&&MK.sel!=null&&MK.ads[MK.sel];
 if(a){const [c,z]=filmGrid(),len=a[1]-a[0],i=MKSTEPS.findIndex(s=>s=='k'||s<=30&&s*(c*z-1)/2<=len);
  if(MKSTEPS[i]!=30){MK.step=MKSTEPS[i-1];MK.last=(edge=='adB'?'-':'')+MK.step}}
 mkGo(t,'exact')}
function mkJump(s,d){MK.step=s;mkGo(MK.t+d*s)}
const mkStep=s=>s>=60?s/60+' min':s+' s';
// Fenster „Bearbeiten“ mit drei Reitern: Schnittmarken, Metadaten (Titel, Beschreibung), Datei ersetzen (nach den
// Marken schneiden oder eine andere Datei hochladen). Alles auf einmal gezeichnet und nur umgeblendet – ungespeicherte
// Marken bleiben beim Reiterwechsel erhalten.
async function recEdit(uuid,tab){if(!(uuid=await tsFirst(uuid)))return;const r=R(uuid);let d;try{d=await api('/api/marks?uuid='+uuid)}catch(e){return msg(e.message)}
 const m=d.marks||{start:null,end:null,ads:[]};
 MK={uuid,dur:d.duration||Math.max(60,r.stop-r.start),t:m.start||0,start:m.start,end:m.end,ads:(m.ads||[]).map(x=>[...x]),
  open:null,sel:null,detected:d.detected||[],repeats:d.repeats||[],pad:d.padding||{},undo:[],saved:JSON.stringify(m)};
 MKIMG={busy:false,shown:null};
 dialog(`<h2 style="margin:0 90px 4px 0">${L('ed.title')}</h2><div class="muted">${esc(r.title)}${r.subtitle?' – '+esc(
  r.subtitle.split('\n')[0]):''}</div>
 <div class="seg edtabs">${['marks','meta','file'].map(t=>`<button id="et-${t}" onclick="recTab('${t}')">${L('ed.t_'+t)}</button>`).join('')}</div>
 <div id="rt-meta" hidden>${recMetaHtml(uuid)}</div><div id="rt-file" hidden></div>
 <div id="rt-marks"><p class="muted small">${L('mk.hint')}</p>
 <div class="mkimgw" onclick="mkPlay()" title="${L('mk.play_click')}"><div class="mkpair">
  <figure><img id="mkimgA" alt=""><b class="mkx">✕</b><img class="mkpip" id="mkpipA" alt="" hidden onclick="mkPip(event,this)"><figcaption id="mkcapA"></figcaption></figure><i class="mkcut" title="${L('mk.cut_here')}"></i>
  <figure><img id="mkimgB" alt=""><b class="mkx">✕</b><img class="mkpip" id="mkpipB" alt="" hidden onclick="mkPip(event,this)"><figcaption id="mkcapB"></figcaption></figure></div>
  <span id="mkload" class="muted small"></span><b class="mkplayico">▶</b>
  <button class="mkfilm" onclick="event.stopPropagation();filmOpen()" title="${L('film.open')}" aria-label="${L('film.open')}">▦</button></div>
 <div class="pbar"><b id="mktime">0:00</b><span class="pseekw" id="mkbar"><input type="range" id="mkseek" min="0" max="${
  Math.floor(MK.dur)}" step="1" value="${Math.floor(MK.t)}" oninput="mkGo(+this.value,'slide')" onchange="ppvEnd();mkGo(+this.value)"></span><span>${hms(MK.dur)}</span></div>
 <div class="mkjump">${MKSTEPS.map(s=>s=='k'?`<div><button class="b sec sm" onclick="mkKey(1)" title="${L(
  'mk.key_tip')}">+ ${L('mk.key')}</button><button class="b sec sm" onclick="mkKey(-1)" title="${L('mk.key_tip')}">− ${L(
  'mk.key')}</button></div>`:`<div><button class="b sec sm" onclick="mkJump(${s},1)">+${mkStep(s)}</button><button class="b sec sm"
  onclick="mkJump(${s},-1)">−${mkStep(s)}</button></div>`).join('')}</div>
 <div class="bar mkset">${[['start','⏵ '+L('mk.start'),'b','A'],['adA',L('mk.ad_start'),'b warn','B'],['adB',L('mk.ad_end'),'b warn','A'],
  ['end','⏹ '+L('mk.end'),'b','B']].map(([w,label,cls,side])=>`<button class="${cls}" onclick="mkSet('${w}')"
  onmouseenter="mkX('${side}')" onmouseleave="mkX('')" onfocus="mkX('${side}')" onblur="mkX('')">${label}</button>`).join('')}<button class="b sec" id="mkundo" style="margin-left:auto"
  onclick="mkUndo()" title="${L('mk.undo_tip')}" aria-label="${L('mk.undo_tip')}" disabled>↶</button></div>
 <div id="mklist"></div>
 ${cutState(uuid)=='queued'||cutState(uuid)=='running'?`<p class="alert" style="margin-top:10px">${L(cutState(uuid)=='running'?
  'cut.running':'cut.queued')} <button class="b sec sm" onclick="cutCancel('${uuid}')">${L('cut.cancel')}</button></p>`:''}
 <div class="bar" style="margin-top:12px"><button class="b" onclick="mkSave()">${L('common.save')}</button>
${MK.detected.length||MK.pad.start!=null||MK.pad.end!=null?
  `<button class="b sec" id="mksug" onclick="mkDetected()" title="${L('mk.detected_tip')}">${L('mk.suggest')}${MK.detected.length?' ('+L(
   'mk.suggest_ads',{n:MK.detected.length})+')':''}</button>`:''}
  ${typeof ADS=='object'&&ADS&&ADS.available?(ADS.running==uuid||ADS.wanted.includes(uuid)?`<span class="muted">⏳ ${L('ads.running')}</span>`:
   `<button class="b sec" onclick="adScan('${uuid}')">${adOf(uuid)?L('ads.rescan'):L('ads.scan')}</button>${mkAdNote(uuid)}`):''}
  <button class="b bad" onclick="mkClear()">${L('mk.clear')}</button></div></div>`);
 ppvInit($('#mkseek'),uuid,MK.dur);mkGo(MK.t,'exact');mkList();recTab(tab||'marks');
 if(!d.marks&&(tab||'marks')=='marks'&&$('#mksug'))mkSuggest()}
// Ergebnis der Werbesuche, wenn es nichts zum Übernehmen gibt – sonst wüsste man nicht, ob sie gelaufen ist
function mkAdNote(u){const a=adOf(u);if(!a||MK.detected.length||a.cut)return '';
 return a.error?` <span class="small" style="color:var(--bad)">${L('ads.failed')}: ${esc(a.error)}</span>`:` <span class="muted small">${L('ads.none')}</span>`}
function recTab(t){if(!$('#rt-'+t))return;if(t!='marks')mkStop(true);if(t=='file')$('#rt-file').innerHTML=recFileHtml(MK.uuid);
 ['marks','meta','file'].forEach(x=>{$('#rt-'+x).hidden=x!=t;$('#et-'+x).classList.toggle('on',x==t)})}
// Reiter „Metadaten“: Titel, Untertitel, Beschreibung ändern (legt den Eintrag in TVHeadend neu an, siehe do_edit)
function recMetaHtml(u){const r=R(u);return `<form class="ed" onsubmit="event.preventDefault();saveRec('${u}',this)">
 <label class="wide">${L('common.title')}<input name="title" required value="${esc(r.title)}"></label>
 <label class="wide">${L('unk.subtitle')}<textarea name="subtitle" rows="2" style="min-height:0">${esc(r.subtitle)}</textarea></label>
 <label class="wide">${L('common.description')}<textarea name="description" rows="8">${esc(r.description)}</textarea></label>
 <div class="wide muted">${L('common.file')}: ${esc(r.rel)}</div>
 <div class="wide bar" style="margin:0"><button class="b">${L('common.save')}</button>
  <button type="button" class="b bad" style="margin-left:auto" onclick="removeRec(['${u}'])">${L('rec.delete')}</button></div></form>
 <details class="htsbox" style="margin-top:12px"><summary>📂 ${L('hts.meta_title')}</summary><p class="muted small">${L('hts.meta_hint')}</p>
  ${HTSB?`<button type="button" class="b sec" onclick="htsFillMeta('${u}')">${L('hts.fill')}</button>`:''}${htsSourceHtml(u)}</details>`}
// Reiter „Datei ersetzen“: nach den (auch noch ungespeicherten) Marken schneiden – im Hintergrund oder sofort –
// oder eine andere Videodatei hochladen
function recFileHtml(u){const e=mkEff(),has=e.ads.length||e.start!=null||e.end!=null,st=cutState(u);
 return `<h3>✂ ${L('ed.cut_section')}</h3>${st=='queued'||st=='running'?`<p class="alert">${L(st=='running'?'cut.running':
  'cut.queued')} <button class="b sec sm" onclick="cutCancel('${u}')">${L('cut.cancel')}</button></p>`:has?
  `<p class="muted">${L('cut.hint')}</p><label class="chk"><input type="checkbox" id="mkkeep"> ${L('cut.keep')}</label>
  <div class="bar" style="margin:8px 0 0"><button class="b" onclick="cutRequest()">${L('ed.cut_bg')}</button>
   <button class="b bad" id="cutnow" onclick="recCutNow()">${L('ed.cut_now')}</button></div>
  <div id="cutprog" hidden style="margin-top:8px"><div class="meter"><div style="width:0%"></div></div><span class="muted small"></span></div>`:
  `<p class="muted">${L('ed.no_marks')}</p>`}
 <h3>⤒ ${L('ed.upload_section')}</h3><div class="ed"><label class="wide">${L('rec.replace')}<input type="file"
  accept="video/*,.ts,.mkv,.mp4,.m2ts,.mpg,.mpeg,.avi,.mov" id="up-${u}"></label>
 <div class="wide bar" style="margin:0"><button type="button" class="b sec" onclick="upload('${u}')">${L('rec.upload')}</button><span
  id="pr-${u}" class="muted"></span></div></div>`}
// Sofort schneiden und ersetzen: Marken speichern, geschnittene Fassung auf dem Server erzeugen (Fortschritt), einsetzen
async function recCutNow(){const u=MK.uuid,keep=$('#mkkeep').checked,e=mkEff();
 if(!confirm(L('dl.replace_q',{keep:keep?L('dl.replace_kept'):L('dl.replace_gone')})))return;
 const btn=$('#cutnow'),bar=$('#cutprog');btn.disabled=true;bar.hidden=false;
 try{const r=await api('/api/marks-save',{uuid:u,start:e.start,end:e.end,ads:e.ads});MARKS[u]=r.marks}catch(err){btn.disabled=false;return msg(err.message)}
 await cutNow(u,keep,(p,t)=>{bar.querySelector('.meter div').style.width=p+'%';bar.querySelector('span').textContent=t},()=>!!$('#cutprog'),
  ()=>{btn.disabled=false;bar.hidden=true})}
// Bild folgt der Position: immer nur ein Bild zugleich laden, danach gleich
// das zur inzwischen erreichten Stelle (ein Standbild dauert gut 0,2 s)
let MKIMG={busy:false,shown:null};
// Klick aufs Bild: ab der aktuellen Stelle abspielen (wie im Player, mit Ton), nochmal Klick: anhalten – die
// Stelle, an der angehalten wurde, gilt dann für die Marken
// Beim Zeigen auf eine Marken-Taste: großes X über dem Bild, das dadurch wegfällt – Beginn und Werbung endet:
// das davor (links), Ende und Werbung beginnt: das danach (rechts)
function mkX(side){const p=$('.mkpair');if(p)p.dataset.x=side}
let MKPLAY=null;  // {player, t0, timer}
function mkPlay(){if(MKPLAY)return mkStop();const w=$('.mkimgw');if(!w||!MK)return;
 const t0=Math.floor(MK.t),v=document.createElement('video');v.id='mkvid';v.playsInline=true;w.append(v);w.classList.add('playing');
 const url=new URL(`/api/play-rec?uuid=${MK.uuid}&q=${encodeURIComponent(pq())}&t=${t0}`,location.href).href;
 const p=mpegts.createPlayer({type:'mpegts',isLive:true,url},{enableWorker:true,lazyLoad:false,liveBufferLatencyChasing:false});
 p.attachMediaElement(v);p.load();v.play().catch(()=>{});
 MKPLAY={player:p,t0,timer:setInterval(()=>{if(!MK||!$('#mkvid'))return mkStop(true);if(v.currentTime>0){
  MK.t=Math.min(MK.dur-1,Math.round((t0+v.currentTime)*10)/10);$('#mktime').textContent=hms(MK.t);$('#mkseek').value=MK.t}},250)};
 $('#dlg').addEventListener('close',()=>mkStop(true),{once:true})}
function mkStop(silent){const pl=MKPLAY;if(!pl)return;MKPLAY=null;clearInterval(pl.timer);const v=$('#mkvid');
 if(v&&v.currentTime>0&&MK)MK.t=Math.min(MK.dur-1,Math.round((pl.t0+v.currentTime)*10)/10);
 try{pl.player.pause();pl.player.unload();pl.player.detachMediaElement();pl.player.destroy()}catch(e){}
 if(v)v.remove();const w=$('.mkimgw');if(w)w.classList.remove('playing');
 if(!silent&&MK){$('#mktime').textContent=hms(MK.t);$('#mkseek').value=MK.t;MKIMG.shown=null;mkSnap(0)}}
// Sprünge, Schieber (beim Loslassen) und Anhalten landen auf dem nächstgelegenen I-Bild – nur dort lässt sich ohne
// Neukodieren schneiden. how: 'slide' = Schieber wird gezogen (noch nicht einrasten), 'exact' = genau dorthin
// (gesetzte Marken in der Liste, Öffnen)
// MK.last: letzte Eingabe (Sprung in Sekunden mit Vorzeichen bzw. „k+“/„k-“) – der Server berechnet danach die Bilder
// für die nächsten Knöpfe voraus (frames.py)
function mkGo(t,how){if(!MK)return;if(MKPLAY)mkStop(true);const from=MK.t;if(!how)MK.last=String(Math.round(t-from));
 MK.t=Math.max(0,Math.min(MK.dur-1,Math.round(t*100)/100));$('#mktime').textContent=hms(MK.t);
 if(how!='slide')$('#mkseek').value=MK.t;
 if(how=='slide'){MK.step=null;if(MK.sel==null)MK.edge=null;return}  // beim Ziehen nur das kleine Bild über dem Regler (ppvInit in player.js)
 if(how)return mkFrame();
 mkSnap(Math.sign(MK.t-from),from)}
let MKSNAP=0;
// dir: Richtung des Sprungs – landet das nächstgelegene I-Bild wieder am Ausgangspunkt (lange Abstände zwischen den
// I-Bildern, kleiner Sprung), dann das nächste in Sprungrichtung, sonst käme man nicht weiter
async function mkSnap(dir,from){const t=MK.t,u=MK.uuid,n=++MKSNAP;let k;
 try{k=await api(`/api/rec-keyframes?uuid=${u}&t=${t}`)}catch(e){return mkFrame()}
 if(n!==MKSNAP||!MK||MK.uuid!==u||MK.t!==t||MKPLAY)return;
 let s=k.next>t&&k.next-t<t-k.prev?k.next:k.prev;
 if(dir>0&&s<=from+.01&&k.next>from+.01)s=k.next;
 if(dir<0&&s>=from-.01)s=k.prev;
 MK.t=Math.max(0,Math.min(MK.dur-1,s));$('#mktime').textContent=hms(MK.t);
 $('#mkseek').value=MK.t;mkFrame()}
// Zum vorherigen/nächsten Schlüsselbild (I-Bild) – die kleinste sinnvolle Schrittweite: Der Download schneidet
// ohne Neukodieren genau dort
async function mkKey(dir){MK.step='k';MK.last=dir>0?'k+':'k-';if(MKPLAY)mkStop(true);let r;try{r=await api(`/api/rec-keyframe?uuid=${MK.uuid}&t=${MK.t}&dir=${dir}`)}catch(e){return msg(e.message)}
 if(Math.abs(r.t-MK.t)<.01)return msg(L('mk.key_none'));MK.t=r.t;$('#mktime').textContent=hms(MK.t);
 $('#mkseek').value=MK.t;mkFrame()}
// ---------- Bilderbogen ----------
// Knopf ▦ auf dem Bild oder Taste B: eigenes Fenster mit mehreren Zeilen Bildern, zeilenweise zu
// lesen, die Stelle genau in der Mitte, im Abstand der nächstkleineren Sprungtaste nach der zuletzt benutzten (nach Ziehen oder Klick auf eine Zeit: 30 s). Die Tasten darunter ändern den Abstand, ein Klick
// auf ein Bild macht es zur Mitte und den Abstand eine Stufe kleiner, „Übernehmen“ setzt den Schieber dorthin.
let FILM=null;
const mkFiner=s=>s==null?30:MKSTEPS[Math.min(MKSTEPS.indexOf(s)+1,MKSTEPS.length-1)];
document.addEventListener('keydown',e=>{if((e.key!='b'&&e.key!='B')||e.ctrlKey||e.metaKey||e.altKey||e.repeat||FILM||!MK||!$('#dlg').open)return;
 const w=$('#rt-marks');if(!w||w.hidden||e.target.matches('textarea,select,input:not([type=range])'))return;e.preventDefault();filmOpen()});
// Zeit der angeklickten Grenze, null: keine
function mkEdgeAt(e=MK.edge){if(e=='start'||e=='end')return MK.sel==null?MK[e]:null;const a=e&&MK.sel!=null&&MK.ads[MK.sel];return a?a[e=='adA'?0:1]:null}
// Spalten und Zeilen: ungerade, damit die Stelle in der Mitte liegt; so viele Zeilen, wie in der Höhe Platz haben
function filmGrid(){const c=innerWidth<700?3:7,h=(Math.min(innerWidth-70,1460)/c)*9/16+6,z=Math.floor((innerHeight-250)/h);return [c,c==3||z>=5?5:3]}
function filmOpen(){if(MKPLAY)mkStop(true);const d=document.createElement('dialog');d.className='film';
 const [c,rows]=filmGrid();
 FILM={d,t:MK.t,step:mkFiner(MK.step),n:(c*rows-1)/2,cols:c,run:0,times:[],img:new Map(),hist:[],edge:mkEdgeAt()==null?null:MK.edge};
 d.innerHTML=`<h2>${L('film.title')} <span id="filmt" class="muted"></span></h2>${FILM.edge?`<p class="filmedge">${L('film.edge_'+FILM.edge)}</p>`:''}${filmRowBtn(-1)}<div class="filmrow" style="--n:${c}"></div>${filmRowBtn(1)}
 <div class="bar filmsteps">${MKSTEPS.map(s=>`<button class="b sec sm" data-s="${s}" onclick="filmStep(${s=='k'?"'k'":s})">${s=='k'?L('mk.key'):mkStep(s)}</button>`).join('')}</div>
 <div class="bar"><button class="b" onclick="filmTake()">${L('film.take')}</button><button class="b sec" id="filmback" onclick="filmBack()" title="${L('film.back_tip')}" disabled>↶ ${L('film.back')}</button><button class="b sec" onclick="FILM.d.close()">${L('chn.cancel')}</button></div>`;
 const F=FILM;document.body.append(d);d.addEventListener('close',()=>{d.remove();if(FILM&&FILM.d===d)FILM=null});d.showModal();filmShow();
 d.addEventListener('keydown',e=>{if(e.key=='Backspace'){e.preventDefault();filmBack()}})}
// Zurück: jeder Klick, Abstand und jede Verschiebung lässt sich schrittweise zurücknehmen
function filmGo(t,step){FILM.hist.push([FILM.t,FILM.step]);FILM.t=t;FILM.step=step;filmShow()}
function filmBack(){const h=FILM&&FILM.hist.pop();if(h){[FILM.t,FILM.step]=h;filmShow()}}
// Was mit der Mitte als neuer Werbegrenze herausgeschnitten würde ([[von, bis], …]); null: Grenze läge falsch herum
function filmCut(){const F=FILM;if(mkEdgeAt(F.edge)==null)return [];
 if(F.edge=='start'||F.edge=='end'){const m={start:MK.start,end:MK.end,ads:MK.ads,[F.edge]:F.t};return m.end!=null&&m.end<=(m.start||0)?null:markSkips(m,MK.dur)}
 const cur=MK.ads[MK.sel],n=F.edge=='adA'?[F.t,cur[1]]:[cur[0],F.t];
 if(n[1]<=n[0])return null;return markSkips({start:MK.start,end:MK.end,ads:MK.ads.map(x=>x===cur?n:x).sort((a,b)=>a[0]-b[0])},MK.dur)}
// Zeiten im Fenster: ab dem gesetzten Beginn gerechnet (davor mit Minus), ohne Beginn ab Dateianfang
function filmTime(t,fine){const x=t-(MK.start||0),a=Math.abs(x);return (x<=-.005?'−':'')+(fine?mkClock(Math.round(a*100)/100):hms(a))}
function filmHead(){$('#filmt').textContent=filmTime(FILM.t,true)+(MK.start?` ${L('film.from_start')} · ${L('film.in_file',{t:mkClock(FILM.t)})}`:'')}
// Kleine Dreiecke über und unter dem Bogen: alles um eine Zeile verschieben, die Mitte wandert mit
const filmRowBtn=d=>`<button class="filmup" data-d="${d}" onclick="filmRow(${d})" title="${L(d<0?'film.up':'film.down')}" aria-label="${L(d<0?'film.up':'film.down')}">${d<0?'▲':'▼'}</button>`;
function filmTo(d){const F=FILM;for(let i=F.cols;i;i--){const t=F.times[F.n+d*i];if(t!=null)return t}return null}
function filmRow(d){const t=filmTo(d);if(t!=null)filmGo(t,FILM.step)}
function filmStep(s){MK.step=s;filmGo(FILM.t,s)}
async function filmShow(){const F=FILM,run=++F.run,u=MK.uuid,row=F.d.querySelector('.filmrow');
 F.d.querySelectorAll('.filmsteps button').forEach(b=>b.classList.toggle('sec',b.dataset.s!=F.step));$('#filmback').disabled=!F.hist.length;filmHead();
 let r;try{r=await api(`/api/rec-strip?uuid=${u}&t=${F.t}&step=${F.step=='k'?0:F.step}&n=${F.n}`)}catch(e){return msg(e.message)}
 if(FILM!==F||F.run!==run)return;
 // Schon geladene Bilder wiederverwenden: liegt eins (fast) an der Stelle, nimmt der Bogen genau dieses I-Bild
 if(F.step!='k'){const have=[...F.img.keys()],tol=F.step*.2;let last=-1;
  r.times=r.times.map((t,i)=>{if(t==null)return t;const h=have.reduce((a,x)=>Math.abs(x-t)<Math.abs(a-t)?x:a,Infinity);
   const n=i!=F.n&&Math.abs(h-t)<=tol&&h>last?h:t;last=n;return n})}
 F.t=r.times[F.n]??F.t;F.near=r.near;F.times=r.times;F.d.querySelectorAll('.filmup').forEach(b=>b.disabled=filmTo(+b.dataset.d)==null);filmHead();
 // Angeklickt wird immer ein Bild des Films: das letzte vor bzw. das erste nach der Werbung. Geschnitten wird genau an
 // diesem I-Bild – das letzte Filmbild fällt mit weg, dafür kann bis zum nächsten I-Bild keine Werbung stehen bleiben.
 // Rot ist deshalb erst das Bild daneben
 const cut=filmCut()||[],gone=t=>cut.some(([a,b])=>(t>a+.02||!a)&&t<b-.02);
 // Bis das richtige Bild da ist, verschwommen das nächstliegende: ein schon geladenes oder das gespeicherte Vorschaubild
 const blur=t=>{const m=PPV&&ppvSmall(PPV,t);let b=null,d=m?PPV.step/2:Infinity;F.img.forEach((im,x)=>{if(Math.abs(x-t)<d){d=Math.abs(x-t);b=im.src}});return b||(m?m.url:'')};
 const html=r.times.map((t,i)=>{if(t==null)return '<figure></figure>';const src=F.img.has(t)?'':blur(t);
  return `<figure class="${i==F.n?'on':''}${gone(t)?' gone':''}${F.img.has(t)?'':' wait'}" data-t="${t}" onclick="filmPick(${t})"><img alt=""${src?` src="${src}"`:''}><figcaption>${
   filmTime(t,F.step=='k'||F.step==1)}</figcaption></figure>`}).join('');
 row.innerHTML=html;const put=t=>{const f=F.d.querySelector(`.filmrow figure[data-t="${t}"]`);if(f){f.firstChild.replaceWith(F.img.get(t));f.classList.remove('wait')}};
 r.times.forEach(t=>{if(t!=null&&F.img.has(t))put(t)});
 // Die Mitte zuerst, dann nach außen. Klickt man vorher weiter, zählt sofort der neue Bogen
 const todo=r.times.map((t,i)=>[Math.abs(i-F.n),t]).filter(x=>x[1]!=null&&!F.img.has(x[1])).sort((a,b)=>a[0]-b[0]).map(x=>x[1]);
 const next=async()=>{while(todo.length&&FILM===F&&F.run===run){const t=todo.shift(),im=new Image();im.alt='';
  im.src=`/api/rec-small?uuid=${u}&t=${t}`;try{await im.decode()}catch(e){continue}
  if(!F.img.has(t))F.img.set(t,im);put(t)}};
 for(let i=0;i<4;i++)next()}
// Klick auf ein Bild: es wird die Mitte, der Abstand eine Stufe kleiner (30 s → 15 s → 5 s …).
// Feiner als I-Bild für I-Bild geht es nicht: dort übernimmt der Klick die Stelle und schließt das Fenster
function filmPick(t){if(!FILM.img.has(t))return;  // noch verschwommen: es wäre nicht das richtige Bild
 if(FILM.step=='k'){FILM.t=t;return filmTake()}filmGo(t,mkFiner(FILM.step))}
async function filmTake(){const F=FILM,m=MK,bad=!filmCut();let t=F.t;F.d.close();if(!m)return;
 if(F.near)try{const k=await api(`/api/rec-keyframes?uuid=${m.uuid}&t=${t}`);t=k.next>t&&k.next-t<t-k.prev?k.next:k.prev}catch(e){}
 if(MK!==m)return;mkGo(t,'exact');
 // Vorher auf die Zeit einer Marke geklickt: diese gleich hierher setzen
 const cur=mkEdgeAt(F.edge);if(cur==null||cur==m.t)return;
 if(bad)return msg(L(F.edge[0]=='a'?'mk.bad_ad':'mk.bad_order'));mkSet(F.edge);msg(L('film.set_'+F.edge,{t:hms(m.t)}),true)}
function mkPip(e,p){e.stopPropagation();if(p.dataset.t)mkGo(+p.dataset.t,'exact')}
// Zwei Bilder: geschnitten wird genau am I-Bild der Position – rechts dieses I-Bild (erstes Bild nach dem Schnitt),
// links das Bild direkt davor (letztes Bild vor dem Schnitt)
const mkClock=t=>hms(t)+'.'+String(Math.round(t%1*100)).padStart(2,'0');
async function mkFrame(){const a=$('#mkimgA'),b=$('#mkimgB');if(!a||!MK||MKIMG.busy||MKIMG.shown===MK.t+MK.uuid)return;
 MKIMG.busy=true;const want=MK.t+MK.uuid,t=MK.t;$('#mkload').textContent=L('common.loading');
 let k={cut:t};try{k=await api(`/api/rec-keyframes?uuid=${MK.uuid}&t=${t}&last=${encodeURIComponent(MK.last||'')}`)}catch(e){}
 const c=k.cut??t,one=(img,q)=>new Promise(r=>{if(!img)return r();img.onload=img.onerror=r;img.src=`/api/rec-frame?uuid=${MK.uuid}&t=${c}${q}`});
 // Bild im Bild: ein I-Bild weiter links bzw. rechts – Klick springt dorthin
 const pip=(id,tt,key)=>{const p=$(id);if(!p)return Promise.resolve();p.hidden=tt==null;if(tt==null)return Promise.resolve();
  p.dataset.t=tt;p.title=L(key,{t:mkClock(tt)});return new Promise(r=>{p.onload=p.onerror=r;p.src=`/api/rec-frame?uuid=${MK.uuid}&t=${tt}`})};
 await Promise.all([one(a,'&before=1'),one(b,''),pip('#mkpipA',k.before,'mk.pip_prev'),pip('#mkpipB',k.after,'mk.pip_next')]);
 if($('#mkcapA')){$('#mkcapA').textContent=L('mk.img_prev',{t:mkClock(c)});$('#mkcapB').textContent=L('mk.img_next',{t:mkClock(c)})}
 MKIMG.busy=false;MKIMG.shown=want;if($('#mkload'))$('#mkload').textContent='';mkFrame()}
// Ist ein Werbeblock ausgewählt (Klick auf seine Zeit in der Liste), ändern „Werbung beginnt/endet“ diesen Block,
// statt einen neuen anzulegen – z. B. um übernommene Werbung genauer zu setzen
function mkSet(what){const t=MK.t;
 // „Werbung beginnt“ hinter dem ausgewählten Block: der war falsch erkannt – er und alle Blöcke bis hierher fallen
 // weg, die Werbung beginnt hier und endet am nächsten erkannten Werbeende (sonst bleibt sie offen)
 if(what=='adA'&&MK.sel!=null&&t>=MK.ads[MK.sel][1]){const sel=MK.ads[MK.sel];MK.ads.sort((x,y)=>x[0]-y[0]);
  const rest=MK.ads.slice(MK.ads.indexOf(sel)),cut=rest.filter(x=>x[1]<=t),nxt=rest.find(x=>x[1]>t);
  MK.ads=MK.ads.filter(x=>!cut.includes(x));
  if(nxt){const n=[t,nxt[1]];MK.ads[MK.ads.indexOf(nxt)]=n;MK.sel=MK.ads.indexOf(n)}else{MK.open=t;MK.sel=null}
  msg(L('mk.false_removed',{n:cut.length}),true);return mkList()}
 // Gegenstück: „Werbung endet“ vor dem ausgewählten Block – er und alle Blöcke ab hier fallen weg, die Werbung
 // endet hier und beginnt am vorherigen erkannten Werbebeginn (sonst am Anfang der Aufnahme)
 if(what=='adB'&&MK.sel!=null&&t<=MK.ads[MK.sel][0]){const sel=MK.ads[MK.sel];MK.ads.sort((x,y)=>x[0]-y[0]);
  const upto=MK.ads.slice(0,MK.ads.indexOf(sel)+1),cut=upto.filter(x=>x[0]>=t),prv=upto.filter(x=>x[0]<t).pop();
  MK.ads=MK.ads.filter(x=>!cut.includes(x));const n=[prv?prv[0]:0,t];
  if(prv)MK.ads[MK.ads.indexOf(prv)]=n;else{MK.ads.push(n);MK.ads.sort((x,y)=>x[0]-y[0])}MK.sel=MK.ads.indexOf(n);
  msg(L('mk.false_removed',{n:cut.length}),true);return mkList()}
 // „Werbung endet“ ohne begonnene Werbung und ohne Auswahl: das Ende des Blocks, in dem die Stelle liegt bzw. der
 // zuletzt davor begann, hierher setzen – statt einer Fehlermeldung
 if(what=='adB'&&MK.sel==null&&(MK.open==null||MK.open>=t)){MK.ads.sort((x,y)=>x[0]-y[0]);
  const prv=MK.ads.filter(x=>x[0]<t).pop();
  if(prv){const n=[prv[0],t];MK.ads[MK.ads.indexOf(prv)]=n;MK.sel=MK.ads.indexOf(n);
   msg(L('mk.ad_end_set',{a:hms(n[0]),t:hms(t)}),true);return mkList()}}
 if((what=='adA'||what=='adB')&&MK.sel!=null){const [a,b]=MK.ads[MK.sel],n=what=='adA'?[t,b]:[a,t];
  if(n[1]<=n[0])return msg(L('mk.bad_ad'));
  // reicht der Block in einen anderen hinein, fällt der andere weg
  const cur=MK.ads[MK.sel],n0=MK.ads.length;
  MK.ads=MK.ads.filter(x=>x===cur||!(x[0]<n[1]&&x[1]>n[0])).map(x=>x===cur?n:x);
  MK.ads.sort((x,y)=>x[0]-y[0]);MK.sel=MK.ads.indexOf(n);if(MK.ads.length<n0)msg(L('mk.merged',{n:n0-MK.ads.length}),true);
  return mkList()}
 // Beginn/Ende: Marken davor bzw. danach fallen weg, ein Werbeblock über die Stelle hinweg wird dort gekürzt
 if(what=='start'||what=='end'){const st=what=='start';
  if(st?MK.end!=null&&MK.end<=t:MK.start!=null&&t<=MK.start)return msg(L('mk.bad_order'));
  if(st)MK.start=t;else MK.end=t;
  MK.ads=MK.ads.filter(([a,b])=>st?b>t:a<t).map(([a,b])=>st?[Math.max(a,t),b]:[a,Math.min(b,t)]).filter(([a,b])=>b-a>=.5);
  if(MK.open!=null&&(st?MK.open<t:MK.open>t))MK.open=null;
  MK.sel=null;return mkList()}
 if(what=='adA')MK.open=t;
 else{if(MK.open==null||MK.open>=t)return msg(L('mk.need_ad_start'));
  MK.ads=MK.ads.filter(([a,b])=>b<=MK.open||a>=t);MK.ads.push([MK.open,t]);MK.ads.sort((x,y)=>x[0]-y[0]);MK.open=null}
 mkList()}
// Ein „Werbung beginnt“ ohne „Werbung endet“ zählt wie das Ende des Films: ab dort fällt alles weg
function mkEff(){if(MK.open==null)return MK;const end=MK.end==null?MK.open:Math.min(MK.end,MK.open);
 return {start:MK.start,end,ads:MK.ads.filter(([a])=>a<end).map(([a,b])=>[a,Math.min(b,end)])}}
function mkDel(kind,i){if(kind=='start')MK.start=null;else if(kind=='end')MK.end=null;else if(kind=='open')MK.open=null;
 else{MK.ads.splice(i,1);MK.sel=null}mkList()}
// nochmal auf dieselbe Zeit = Auswahl aufheben
function mkPick(i,t){MK.sel=MK.sel===i&&MK.t==t?null:i;mkAt(t,MK.sel==null?null:t==MK.ads[i][0]?'adA':'adB');mkList()}
// Zeit von Beginn, Ende oder offener Werbung: ein vorher ausgewählter Werbeblock ist damit nicht mehr gemeint
function mkPickEdge(k,t){MK.sel=null;mkAt(t,k=='open'?null:k);mkList()}
// Doppelungen (repeats.py): Nach der Werbung wiederholt der Sender, was davor lief. Richtig geschnitten wird in der
// Mitte – also vor dem sichtbaren Werbebeginn. Kurze Info beim Werbeblock, sonst schiebt man die Marke dorthin und das
// Stück läuft doppelt. n: so viele Sekunden laufen mit diesem Block doppelt bzw. (negativ) fehlen; bis MKREP Sekunden
// sind in Ordnung (Abstand der I-Bilder).
const MKREP=3;
function mkRepState(r,[a0,b0]){const x=r.start??[].concat(r.from)[0],y=r.end,o1=r.src,o2=r.src+r.len,a=a0,b=b0-(y-x);
 if(b0<=x||a0>=y)return null;
 const dbl=Math.min(a,o2)-Math.max(b,o1),gap=Math.min(b,o2)-Math.max(a,o1);
 return {x,y,n:dbl>MKREP?dbl:gap>MKREP?-gap:0}}
function mkRepNote(ad){return (MK.repeats||[]).map((r,i)=>{const z=mkRepState(r,ad);if(!z)return '';
 const v={x:hms(z.x),y:hms(z.y),w:hms([].concat(r.from)[0]),s:Math.round(r.len),n:Math.round(Math.abs(z.n))};
 return `<div class="small ${z.n?'bad-t':'muted'}" title="${L('mk.rep_tip',v)}">↻ ${L(z.n>0?'mk.rep_double':z.n?'mk.rep_gap':'mk.rep_ok',v)}${
  z.n?` <a onclick="mkRepFix(${i})">${L('mk.rep_fix',v)}</a>`:''}</div>`}).join('')}
async function mkRepFix(i){const r=MK.repeats[i],u=MK.uuid;let n=[r.start??[].concat(r.from)[0],r.end];
 try{n=(await api('/api/marks-suggest',{uuid:u,ads:[n]})).ads[0]||n}catch(e){}
 if(!MK||MK.uuid!==u)return;
 MK.ads=MK.ads.filter(([a,b])=>b<=n[0]||a>=n[1]);MK.ads.push(n);MK.ads.sort((p,q)=>p[0]-q[0]);MK.sel=null;
 mkList();mkAt(n[0])}
// Rückgängig: mkList läuft nach jeder Änderung – weichen die Marken vom letzten Stand ab, kommt dieser auf den Stapel.
// Zurückgeholt werden nur Marken und Auswahl, die Stelle im Film bleibt.
function mkRemember(){if(MK.hold)return;const s=JSON.stringify([MK.start,MK.end,MK.ads,MK.open]);
 if(MK.was&&MK.was[0]!==s)MK.undo.push(MK.was);
 MK.was=[s,MK.sel];if($('#mkundo'))$('#mkundo').disabled=!MK.undo.length}
function mkUndo(){const u=MK.undo.pop();if(!u)return;[MK.start,MK.end,MK.ads,MK.open]=JSON.parse(u[0]);MK.sel=u[1];MK.was=u;mkList()}
// Liste der Marken und die Zeitleiste: was übersprungen wird, rot
function mkList(){mkRemember();const rows=[];
 if(MK.start!=null)rows.push([MK.start,'⏵ '+L('mk.start'),'start']);
 MK.ads.forEach(([a,b],i)=>rows.push([a,`📺 ${L('mk.ad')} <a onclick="mkPick(${i},${a})">${hms(a)}</a> – <a onclick="mkPick(${i},${
  b})">${hms(b)}</a> (${hms(b-a)})${mkRepNote([a,b])}`,'ad',i]));
 if(MK.open!=null)rows.push([MK.open,`📺 ${L('mk.ad_open')}`,'open']);
 if(MK.end!=null)rows.push([MK.end,'⏹ '+L('mk.end'),'end']);
 rows.sort((x,y)=>x[0]-y[0]);
 const sel=MK.sel!=null&&MK.ads[MK.sel];
 $('#mklist').innerHTML=(sel?`<p class="mksel">${L('mk.selected',{a:hms(sel[0]),b:hms(sel[1])})} <button class="b sec sm"
  onclick="MK.sel=null;mkList()">${L('mk.unselect')}</button></p>`:'')+(rows.length?`<table class="mktab">${rows.map(([t,label,k,
  i])=>`<tr${k=='ad'&&i===MK.sel?' class="on"':''}><td><a onclick="${k=='ad'?`mkPick(${i},${t})`:`mkPickEdge('${k}',${t})`}">${hms(
  t)}</a></td><td>${label}</td><td style="text-align:right"><button class="b sec sm" onclick="mkDel('${k}',${i??0})">✕</button></td></tr>`).join(
  '')}</table><p class="muted small">${L('mk.kept',{t:hms(MK.dur-markSkips(mkEff(),MK.dur).reduce((n,[a,b])=>n+b-a,0))})}${
  MK.ads.length&&!sel?' '+L('mk.pick_hint'):''}</p>`:`<p class="muted small">${L('mk.none')}</p>`);
 const bar=$('#mkbar');bar.querySelectorAll('.admark').forEach(x=>x.remove());
 bar.insertAdjacentHTML('afterbegin',markSkips(mkEff(),MK.dur).map(([x,y])=>`<i class="admark" style="left:${(x/MK.dur*100).toFixed(
  2)}%;width:${Math.max(.3,(y-x)/MK.dur*100).toFixed(2)}%"></i>`).join(''))}
// Vorschlag übernehmen: erkannte Werbung, dazu Beginn und Ende der Sendung aus Vor- und Nachlauf der Aufnahme
// Vorschlag übernehmen: der Server legt die Grenzen auf I-Bilder – Werbebeginn/Ende aufs I-Bild davor, Werbeende/
// Beginn aufs I-Bild danach, damit keine Werbung übrig bleibt (geht das nicht, die Zeiten wie erkannt)
// Schon beim Öffnen angefragt (ohne eigene Marken) – ohne I-Bild-Verzeichnis dauert es einige Sekunden
function mkSuggest(){const m=MK;return m.sug||(m.sug=api('/api/marks-suggest',{uuid:m.uuid,ads:m.detected,start:m.pad.start,end:m.pad.end,plan:m.pad.plan}).catch(
 ()=>{m.sug=null;return {ads:m.detected,start:m.pad.start,end:m.pad.end}}))}
async function mkDetected(){if((MK.ads.length||MK.start!=null||MK.end!=null)&&!confirm(L('mk.detected_q')))return;
 const m=MK,b=$('#mksug'),old=b&&b.innerHTML;if(b){b.disabled=true;b.textContent='⏳ '+L('mk.suggesting')}
 const r=await mkSuggest();if(b){b.disabled=false;b.innerHTML=old}
 if(MK!==m||!$('#mklist'))return;  // Fenster inzwischen geschlossen oder andere Aufnahme
 MK.hold=true;  // zählt beim Rückgängigmachen als ein Schritt
 MK.ads=r.ads.map(x=>[...x]);MK.sel=null;MK.open=null;MK.start=MK.end=null;const t=MK.t;
 if(r.start!=null){MK.t=r.start;mkSet('start')}if(r.end!=null){MK.t=r.end;mkSet('end')}
 MK.t=t;MK.hold=false;mkList();mkGo(MK.start??MK.t,'exact')}
async function mkSave(){const e=mkEff();
 try{const r=await api('/api/marks-save',{uuid:MK.uuid,start:e.start,end:e.end,ads:e.ads});
  if(r.marks)MARKS[MK.uuid]=r.marks;else delete MARKS[MK.uuid];$('#dlg').close();msg(L('mk.saved'),true);
  if(cur=='rec')fillRecordings()}catch(e){msg(e.message)}}
async function mkClear(){if(!confirm(L('mk.clear_q')))return;
 try{await api('/api/marks-delete',{uuid:MK.uuid});delete MARKS[MK.uuid];$('#dlg').close();msg(L('mk.cleared'),true);
  if(cur=='rec')fillRecordings()}catch(e){msg(e.message)}}

// ---------- Herunterladen ----------
// Dateiname wählen (Vorschläge, z. B. „S10E03 - Serie - Folgentitel“) und was mit der Bearbeitung geschieht:
// Original, geschnitten herunterladen oder die Originaldatei durch die geschnittene ersetzen. Geschnitten wird
// vorher auf dem Server (mit Fortschritt) – danach lädt der Browser eine fertige Datei (Größe bekannt, fortsetzbar).
async function downloadDialog(uuid){let d;try{d=await api('/api/download-names?uuid='+uuid)}catch(e){return msg(e.message)}
 const r=R(uuid);
 dialog(`<h2 style="margin:0 90px 8px 0">⤓ ${L('dl.title')}</h2><div class="muted">${esc(r.title)}</div>
 <form class="ed" onsubmit="event.preventDefault();downloadGo(this,'${uuid}')">
  <div class="wide"><span class="muted">${L('dl.names')}</span>${d.names.map((n,i)=>`<label class="chk wide dlname"><input type="radio"
   name="pick" value="${esc(n)}" ${i?'':'checked'} onchange="this.form.name.value=this.value"> ${esc(n)}</label>`).join('')}</div>
  <label class="wide">${L('dl.name')}<input name="name" value="${esc(d.names[0])}" required></label>
  ${d.marks||d.auto?`<div class="wide" onchange="dlMode(this.closest('form'),${!!d.auto})"><label class="chk wide"><input type="radio" name="cut" value="1" checked> ✂ ${L(
   d.auto?'dl.cut_auto':'dl.cut')}</label>
   <label class="chk wide"><input type="radio" name="cut" value="0"> ${L('dl.original')}</label>
   ${d.auto?'':`<label class="chk wide"><input type="radio" name="cut" value="2"> ✂ ${L('dl.replace')}</label>`}
   <label class="chk wide" id="dlkeep" hidden style="margin-left:26px"><input type="checkbox" name="keep"> ${L('cut.keep')}</label>
   <p class="muted small" id="dlhint" style="margin:4px 0 0">${L(d.auto?'dl.cut_auto_hint':'dl.cut_hint')}</p></div>`:''}
  <div class="wide" id="dlprog" hidden><div class="meter"><div style="width:0%"></div></div><span class="muted small"></span></div>
  <div class="wide bar" style="margin:0"><button class="b" id="dlgo">⤓ ${L('rec.download')}</button>
   <button type="button" class="b sec" id="dlmeta" onclick="downloadMeta(this.form,'${uuid}')" title="${L('dl.meta_tip')}">${L('dl.meta')}</button></div>
   <p class="wide muted small" id="dlmetahint" style="margin:0">${L('dl.meta_hint')}</p></form>`)}
// Metadaten-Datei (metafile.py) zum gewählten Namen, passend zu Original oder geschnittener Fassung. Eigener Knopf:
// zwei Downloads mit einem Klick fragen Browser erst nach
async function downloadMeta(f,uuid){const b=$('#dlmeta');b.disabled=true;
 try{const d=await api(`/api/download-meta?uuid=${uuid}&name=${encodeURIComponent(f.name.value)}&cut=${f.cut&&f.cut.value=='1'?1:0}`);
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(d,null,1)],{type:'application/json'}));
  a.download=d.name.replace(/\.[^.]*$/,'')+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000)}catch(e){msg(e.message)}
 b.disabled=false}
function dlMode(f,auto){const v=f.cut.value;$('#dlkeep').hidden=v!='2';$('#dlmeta').hidden=$('#dlmetahint').hidden=v=='2';$('#dlhint').textContent=L(v=='2'?'dl.replace_hint':v=='1'?
 (auto?'dl.cut_auto_hint':'dl.cut_hint'):'dl.original_hint');$('#dlgo').textContent=v=='2'?'✂ '+L('dl.replace_go'):'⤓ '+L('rec.download')}
async function downloadGo(f,uuid){const mode=f.cut?f.cut.value:'0';
 const href=`/api/download?uuid=${uuid}&name=${encodeURIComponent(f.name.value)}`;
 if(mode=='0'){location.href=href;return $('#dlg').close()}
 if(mode=='2'&&!confirm(L('dl.replace_q',{keep:f.keep.checked?L('dl.replace_kept'):L('dl.replace_gone')})))return;
 const btn=$('#dlgo'),bar=$('#dlprog');btn.disabled=true;bar.hidden=false;
 const show=(p,t)=>{bar.querySelector('.meter div').style.width=p+'%';bar.querySelector('span').textContent=t};
 const fail=()=>{btn.disabled=false;bar.hidden=true};
 if(mode=='2')return cutNow(uuid,f.keep.checked,show,()=>!!$('#dlprog'),fail);
 const st=await cutPrepare(uuid,show,()=>!!$('#dlprog'),fail);if(!st)return;
 // Nach der Wartezeit lassen Browser einen Download ohne Klick oft nicht mehr zu – deshalb ein eigener Knopf
 if(mode=='1'){btn.outerHTML=`<a class="b" id="dlgo" style="text-decoration:none" href="${href}&cut=1" download
  onclick="setTimeout(()=>$('#dlg').close(),800)">⤓ ${L('dl.now',{mb:Math.round(st.size/1048576)})}</a>`;return}
}
// Geschnittene Fassung auf dem Server erzeugen und abwarten (Fortschritt über show); alive(): Fenster noch offen?
async function cutPrepare(uuid,show,alive,fail){let st;try{st=await api('/api/cut-prepare',{uuid})}catch(e){fail();return msg(e.message)}
 while(st.state=='running'){show(st.pct,L('dl.preparing',{p:st.pct}));await new Promise(x=>setTimeout(x,1500));
  if(!alive())return;  // Fenster geschlossen – der Server macht trotzdem weiter
  try{st=await api('/api/cut-prepare-status?uuid='+uuid)}catch(e){}}
 if(st.state!='ready'){fail();show(0,'');return msg(st.error||L('srv.cut_failed'))}
 show(100,L('dl.ready',{mb:Math.round(st.size/1048576)}));return st}
// … und die Originaldatei durch sie ersetzen (Download-Dialog „ersetzen“ und Bearbeiten → Datei ersetzen)
async function cutNow(uuid,keep,show,alive,fail){if(!await cutPrepare(uuid,show,alive,fail))return;
 try{const r=await api('/api/cut-apply',{uuid,keep});delete MARKS[uuid];$('#dlg').close();
  msg(L('dl.replaced',{mb:Math.round((r.saved||0)/1048576)})+(r.length_error?'\n'+r.length_error:''),!r.length_error);
  await loadMarks();if(cur=='rec')await load()}  // neu geladen: der Eintrag hat jetzt eine andere uuid
 catch(e){fail();msg(e.message)}}
// ---------- Datei schneiden (im Hintergrund) ----------
// Erst die Marken speichern, dann in die Warteschlange – geschnitten wird, wenn sonst nichts passiert
async function cutRequest(){const e=mkEff();if(!e.ads.length&&e.start==null&&e.end==null)return msg(L('cut.no_marks'));
 try{const r=await api('/api/marks-save',{uuid:MK.uuid,start:e.start,end:e.end,ads:e.ads});MARKS[MK.uuid]=r.marks;
  CUT=await api('/api/cut-request',{uuid:MK.uuid,keep:$('#mkkeep').checked});$('#dlg').close();
  msg(L(CUT.idle?'cut.requested_now':'cut.requested'),true);if(cur=='rec')fillRecordings()}catch(e){msg(e.message)}}
async function cutCancel(u){try{CUT=await api('/api/cut-cancel',{uuid:u});$('#dlg').close();msg(L('cut.cancelled'),true);
 if(cur=='rec')fillRecordings()}catch(e){msg(e.message)}}
