// Reiter „Suchlauf“: Sendersuchlauf starten, neue Sender anlegen (Sprache und Verschlüsselung wählbar),
// Sender löschen, die es nicht mehr gibt
let SCANR=null,scanTimer=null;
// Filter: Verschlüsselung (free/enc/all) und Sprachen (leer = alle); je Gerät gemerkt
const scanEnc=()=>store('scanenc')||'free';
// ohne eigene Wahl: die Sprache der Oberfläche (ISO 639-1 → 639-2, wie in den Tonspuren)
const ISO3={de:'deu',en:'eng',fr:'fra',es:'spa',it:'ita',nl:'nld',pl:'pol',tr:'tur',pt:'por',da:'dan',sv:'swe',cs:'ces'};
const scanLangs=()=>{const d=[ISO3[LOCALE.split('-')[0]]||'deu'];try{return JSON.parse(store('scanlangs'))||d}catch(e){return d}};
// Sprachname aus dem ISO-639-Code (deu → Deutsch), über den Browser
const langName=c=>{if(!c)return '?';if(c=='qaa')return L('scan.original');if(c=='mul')return L('scan.multi');
 try{return new Intl.DisplayNames([document.documentElement.lang||'de'],{type:'language'}).of(c)||c}catch(e){return c}};
async function renderScan(){let st;try{st=await api('/api/scan-status')}catch(e){$(
 '#main').innerHTML='<p class="muted">'+esc(e.message)+'</p>';return}
 if(cur!='scan')return;
 const pct=st.muxes?Math.round(st.scanned/st.muxes*100):0;
 $('#main').innerHTML=`<div class="bar"><button class="b" onclick="scanStart()" ${st.running?'disabled':''}>${L('scan.start')}</button>
 <button class="b sec" onclick="scanEval()" ${!st.started?'disabled':''} title="${st.running?L('scan.eval_partial'):''}">${L('scan.eval')}</button>
 ${st.running?`<button class="b bad" onclick="scanCancel()">${L('scan.cancel')}</button>`:''}
 <span class="muted">${st.started?L('scan.last',{t:fmt(st.started),n:st.scanned,total:st.muxes})+(st.running?' · '+L(
  'scan.running',{n:st.queued}):st.failed.length?' · '+L('scan.no_signal_n',{n:st.failed.length}):''):L('scan.never')}</span></div>
 ${st.running?`<div class="prog" style="max-width:none"><div style="width:${pct}%"></div></div>`:''}
 ${st.waiting&&st.waiting.length?`<p class="alert">⏳ ${L('scan.waiting',{list:st.waiting.map(w=>esc(w.title)+' ('+esc(
  w.channel)+', '+L('scan.until',{t:hm(w.stop)})+')').join(', ')})}</p>`:''}
 <p class="muted">${L('scan.hint')}</p>
 <div id="cablebox"></div><div id="scandup"></div><div id="scanrevive"></div><div id="scanstale"></div><div id="scanres"></div>`;
 renderCable();scanDups();scanRevive();scanStale();
 if(SCANR)showScan();
 clearTimeout(scanTimer);if(st.running)scanTimer=setTimeout(()=>{if(cur=='scan')renderScan()},10000)}
async function scanCancel(){if(!confirm(L('scan.cancel_confirm')))return;
 try{await api('/api/scan-cancel',{});msg(L('scan.cancelled'),true);renderScan()}catch(e){msg(e.message)}}
async function scanStart(){if(!confirm(L('scan.confirm')))return;
 try{await api('/api/scan-start',{});SCANR=null;msg(L('scan.started'),true);renderScan()}catch(e){msg(e.message)}}
async function scanEval(){$('#scanres').innerHTML=`<p class="muted">${L('scan.evaluating')}</p>`;
 try{SCANR=await api('/api/scan-result');showScan()}catch(e){$('#scanres').innerHTML='';msg(e.message)}}
const langs=l=>l.map(x=>x?langName(x):'?').join(', ');
function scanTable(list,cls,checked){return `<table><thead><tr><th><input type="checkbox" ${checked?'checked':
 ''} onchange="document.querySelectorAll('.${cls}').forEach(c=>c.checked=this.checked);scanNumbers()"></th><th>${L(
 'common.channel')}</th><th>${L('scan.provider')}</th><th>${L('scan.video')}</th><th>${L(
 'scan.audio')}</th><th></th><th>${L('scan.mux')}</th><th class="nr"></th></tr></thead><tbody>
 ${list.map(s=>`<tr><td><input type="checkbox" class="${cls} sadd" value="${s.uuid}" ${checked?'checked':
  ''} onchange="scanNumbers()"></td><td><b>${esc(s.name)}</b>${snapBox('svc',s.uuid)}</td><td>${esc(s.provider)}</td><td>${s.hd?'HD':
  'SD'}</td><td class="muted">${esc(langs(s.langs))}</td><td>${s.encrypted?`<span class="tag" title="${L(
  'scan.enc_tip')}">🔒</span>`:''}</td><td class="muted">${esc(
  s.mux)}</td><td class="nr muted" data-u="${s.uuid}"></td></tr>`).join('')}</tbody></table>`}
// Filterleiste: Verschlüsselung und Sprachen (mit Anzahl der neuen Sender je Sprache)
function scanFilter(){const r=SCANR,sel=scanLangs(),all=!sel.length,enc=scanEnc();
 const codes=Object.entries(r.languages).sort((a,b)=>b[1]-a[1]).map(x=>x[0]);
 return `<div class="ed scanf"><label>${L('scan.encryption')}<select onchange="store('scanenc',this.value);showScan()">
  ${[['free',L('scan.free')],['enc',L('scan.enc')],['all',L('scan.all')]].map(([v,n])=>`<option value="${v}" ${enc==v?
   'selected':''}>${n}</option>`).join('')}</select></label>
  <div class="wide"><span class="muted">${L('scan.lang')}</span>
   <label class="chk"><input type="checkbox" ${all?'checked':''} onchange="store('scanlangs','[]');showScan()"> <b>${L('scan.all_langs')}</b></label>
   ${codes.map(c=>`<label class="chk"><input type="checkbox" ${!all&&sel.includes(c)?'checked':
    ''} onchange="scanLangToggle('${esc(c)}',this.checked)"> ${esc(langName(c))} <span class="muted">(${r.languages[
    c]})</span></label>`).join('')}</div></div>`}
function scanLangToggle(c,on){let s=scanLangs().filter(x=>x!=c);if(on)s.push(c);store('scanlangs',JSON.stringify(s));showScan()}
// Sender, die es nicht mehr gibt. Wird nur der Name noch ausgestrahlt (gone), ist nichts vorausgewählt: Der Sender könnte
// auch nur zu bestimmten Zeiten laufen
const deadNote=d=>`${d.gone?`<span class="tag" title="${L('scan.gone_tip')}">${L('scan.gone')}</span> `:''}${d.missing?
  `<span class="tag" title="${L('scan.missing_tip')}">${L('scan.missing')}</span> `:''}${d.noname?
  `<span class="tag" title="${L('scan.noname_tip')}">${L('scan.noname')}</span> `:''}${d.autorecs.length?
  `<span class="tag" style="color:var(--bad)">${L('scan.has_autorec',{t:esc(d.autorecs.join(', '))})}</span>`:''}`;
const deadRow=d=>`<tr><td>${d.keep?'':`<input type="checkbox" class="sd" value="${d.uuid}" ${d.gone?'':'checked'}>`}</td><td>${d.number||
  ''}</td><td><b>${esc(d.name)}</b>${d.enabled?'':` <span class="tag">${L('common.disabled')}</span>`}</td><td>${
  d.last_seen?fmt(d.last_seen):L('scan.never_seen')}</td><td>${deadNote(d)}</td><td><button class="b sec" onclick="scanKeep('${
  d.uuid}',${!d.keep})" title="${L(d.keep?'scan.unkeep_tip':'scan.keep_tip')}">${L(d.keep?'scan.unkeep':'scan.keep')}</button></td></tr>`;
const deadTable=(l,box)=>`<table><thead><tr><th>${box}</th><th>${L('scan.nr')}</th><th>${L('common.channel')}</th><th>${L(
  'scan.last_seen')}</th><th>${L('scan.note')}</th><th></th></tr></thead><tbody>${l.map(deadRow).join('')}</tbody></table>`;
function scanDead(r){const dead=r.dead.filter(d=>!d.keep),kept=r.dead.filter(d=>d.keep);
 return `<h3>${L('scan.dead',{n:dead.length})}</h3>
 ${dead.length?deadTable(dead,`<input type="checkbox" ${dead.some(d=>!d.gone)?'checked':
  ''} onchange="document.querySelectorAll('.sd').forEach(c=>c.checked=this.checked)">`)+`
 <div class="bar" style="margin-top:10px"><button class="b bad" onclick="scanDelete()">${L('common.delete_sel')}</button></div>`:
 r.status.onair.running?'':`<p class="muted">${L('scan.all_found')}</p>`}
 ${kept.length?`<details><summary><b>${L('scan.kept',{n:kept.length})}</b></summary>${deadTable(kept,'')}</details>`:''}`}
// Sender, der nur zeitweise sendet: nicht mehr als verschwunden melden (oder wieder). Die übrige Auswahl bleibt
async function scanKeep(uuid,keep){try{await api('/api/scan-keep',{uuid,keep})}catch(e){return msg(e.message)}
 const d=SCANR.dead.find(d=>d.uuid==uuid),on=new Set([...document.querySelectorAll('.sd:checked')].map(c=>c.value));d.keep=keep;
 const open=!!$('#scandead details[open]');$('#scandead').innerHTML=scanDead(SCANR);
 document.querySelectorAll('.sd').forEach(c=>c.checked=on.has(c.value));if(open&&$('#scandead details'))$('#scandead details').open=true;
 if(keep)msg(L('scan.kept_msg',{t:d.name}),true)}
const airText=a=>a.running?'⏳ '+L('scan.air_run',{n:a.done,t:a.total||'…'}):a.skipped.length?L('scan.air_skip',{m:esc(a.skipped.join(', '))}):'';
// Solange das Tool noch prüft, ob die Sender wirklich senden: Stand zeigen, danach beide Listen erneuern (Auswahl und Aufgeklapptes
// bleiben) – abgeschaltete Sender verschwinden dabei aus den neuen
let airTimer=null;
function airWatch(){clearTimeout(airTimer);if(!SCANR||!SCANR.status.onair.running)return;
 airTimer=setTimeout(async()=>{if(cur!='scan'||!SCANR)return;
  try{const a=(await api('/api/scan-status')).onair;if(!SCANR)return;SCANR.status.onair=a;
   if(a.running){const e=$('#scanair');if(e)e.innerHTML=airText(a)}
   else{const r=await api('/api/scan-result');scanRenew(r)}
  }catch(e){}airWatch()},3000)}
function scanRenew(r){const was=new Map([...document.querySelectorAll('.sadd,.sd')].map(c=>[c.value,c.checked]));
 const open=[...document.querySelectorAll('#scanres details')].filter(d=>d.open).map(d=>d.querySelector('input')?.className);
 SCANR=r;showScan();document.querySelectorAll('.sadd,.sd').forEach(c=>{if(was.has(c.value))c.checked=was.get(c.value)});
 document.querySelectorAll('#scanres details').forEach(d=>{if(open.includes(d.querySelector('input')?.className))d.open=true});scanNumbers()}
function showScan(){const r=SCANR;if(!$('#scanres'))return;
 const sel=scanLangs(),enc=scanEnc();
 const ok=i=>(enc=='all'||(enc=='enc')==i.encrypted)&&(!sel.length||!i.lang||sel.includes(i.lang));
 const g=k=>r.items.filter(i=>i.group==k&&ok(i));
 const neu=g('new'),other=g('other'),unknown=g('unknown'),adult=g('adult');
 $('#scanres').innerHTML=`${scanFilter()}
 <p class="muted" id="scanair">${airText(r.status.onair)}</p>
 <h3>${L('scan.new',{n:neu.length})}</h3>${neu.length?scanTable(neu,'sn',true):`<p class="muted">${L('scan.no_new')}</p>`}
 ${other.length?`<details><summary><b>${L('scan.other',{n:other.length})}</b> <span class="muted">– ${L(
  'scan.other_hint')}</span></summary>${scanTable(other,'so',false)}</details>`:''}
 ${unknown.length?`<details><summary><b>${L('scan.unknown',{n:unknown.length})}</b> <span class="muted">– ${L(
  'scan.unknown_hint')}</span></summary>${scanTable(unknown,'su',false)}</details>`:''}
 ${adult.length?`<details><summary><b>${L('scan.adult',{n:adult.length})}</b></summary>${scanTable(adult,'sx',false)}</details>`:''}
 <div class="bar" style="margin-top:10px"><button class="b" onclick="scanAdd()" ${r.status.onair.running?'disabled':''}>${L(
  'scan.add')}</button><span class="muted" id="scanhint"></span></div>
 <div id="scandead">${scanDead(r)}</div>
 ${r.status.failed.length?`<p class="muted">${L('scan.no_signal',{m:esc(r.status.failed.join(', '))})}</p>`:''}`;
 scanNumbers();snapWatch();airWatch()}
function scanNumbers(){let n=SCANR.next_number;document.querySelectorAll('.nr[data-u]').forEach(td=>td.textContent='');
 const sel=[...document.querySelectorAll('.sadd:checked')];
  sel.forEach(c=>{const td=document.querySelector(`.nr[data-u="${c.value}"]`);if(td)td.textContent=L('scan.nr')+' '+(n++)});
 const h=$('#scanhint');if(h)h.textContent=sel.length?L('scan.sel_hint',{n:sel.length,a:SCANR.next_number,b:n-1}):''}
async function scanAdd(){const uuids=[...document.querySelectorAll('.sadd:checked')].map(c=>c.value);if(
 !uuids.length)return msg(L('common.nothing_selected'));
 if(!confirm(L('scan.add_confirm',{n:uuids.length,a:SCANR.next_number})))return;
 try{const r=await api('/api/scan-add',{uuids});
  msg(L('scan.added',{n:r.added.length})+(r.added.length?`: ${L('scan.nr')} ${r.added[0].number}–${r.added[r.added.length-1].number}`:''),true);
  await scanEval()}catch(e){msg(e.message)}}
async function scanDelete(){const uuids=[...document.querySelectorAll('.sd:checked')].map(c=>c.value);if(
 !uuids.length)return msg(L('common.nothing_selected'));
 const names=SCANR.dead.filter(d=>uuids.includes(d.uuid)),ar=names.filter(d=>d.autorecs.length);
 if(!confirm(L('scan.del_confirm',{n:uuids.length})+`\n\n${names.map(d=>d.name).slice(0,15).join(
  ', ')}${names.length>15?' …':''}`+(ar.length?'\n\n'+L('scan.del_autorec',{n:ar.length}):'')+'\n\n'+L('scan.del_keep')))return;
 try{const r=await api('/api/scan-delete',{uuids});msg(L('scan.deleted',{n:r.deleted.length}),true);await scanEval()}catch(e){msg(e.message)}}
// ---------- Sender mit gleichem Namen ----------
// Anspielen, um zu sehen, ob sie wirklich gleich sind, und einen davon entfernen
async function scanDups(){let r;try{r=await api('/api/scan-dups')}catch(e){return}const box=$('#scandup');if(!box||cur!='scan')return;
 if(!r.groups.length){box.innerHTML='';return}
 const ago=t=>t?fmt(t):L('scan.never_seen');
 box.innerHTML=`<details class="dupbox" open><summary><b>${L('scan.dups',{n:r.groups.length})}</b> <span class="muted">– ${L('scan.dups_hint')}</span></summary>
 ${r.groups.map(g=>`<h4>${esc(g.name)} <span class="muted">(${g.channels.length}×)</span></h4><table><thead><tr><th>${L('scan.nr')}</th><th>${L('scan.mux')}</th><th>${L('scan.provider')}</th><th>${L('scan.video')}</th><th>${L('scan.last_seen')}</th><th>${L('scan.note')}</th><th></th></tr></thead><tbody>
  ${g.channels.map(c=>`<tr${c.enabled?'':' class="muted"'}><td><b>${c.number||'–'}</b>${snapBox('ch',c.uuid)}${c.enabled?'':` <span class="tag">${L('common.disabled')}</span>`}</td>
   <td>${c.services.map(s=>esc(s.mux)+(s.sid!=null?` <span class="muted small">SID ${s.sid}</span>`:'')).join('<br>')||'–'}</td>
   <td>${c.services.map(s=>esc(s.provider)).join('<br>')}</td>
   <td>${c.services.map(s=>(s.hd?'HD':'SD')+(s.encrypted?' 🔒':'')).join('<br>')}</td>
   <td>${c.services.map(s=>ago(s.last_seen)+(s.missing?` <span class="tag">${L('scan.missing')}</span>`:'')+(s.enabled?'':` <span class="tag">${L('common.disabled')}</span>`)).join('<br>')}</td>
   <td>${c.autorecs.length?`<span class="tag" style="color:var(--bad)">${L('scan.has_autorec',{t:esc(c.autorecs.join(', '))})}</span> `:''}${c.planned?`<span class="tag">${L('scan.dup_planned',{n:c.planned})}</span>`:''}</td>
   <td style="white-space:nowrap"><button class="b bad sm" onclick="scanDupDel('${c.uuid}',${c.number||0},this.dataset.n,${c.autorecs.length+c.planned})" data-n="${esc(c.name)}">${L('scan.dup_remove')}</button></td></tr>`).join('')}</tbody></table>`).join('')}</details>`;snapWatch()}
async function scanDupDel(uuid,nr,name,busy){
 if(!confirm(L('scan.dup_confirm',{name,nr})+(busy?'\n\n'+L('scan.dup_busy'):'')+'\n\n'+L('chn.del_keep')))return;
 try{await api('/api/scan-delete',{uuids:[uuid]});msg(L('scan.dup_removed',{name,nr}),true);scanDups()}catch(e){msg(e.message)}}
// ---------- Veraltete Transponder-Kopien ----------
// Gleiches Signal (ONID/TSID) mehrfach gespeichert, die Kopie ohne Empfang und ohne Sender kann weg
async function scanStale(){let r;try{r=await api('/api/scan-stale')}catch(e){return}const box=$('#scanstale');if(!box||cur!='scan')return;
 if(!r.groups.length){box.innerHTML='';return}
 const par=m=>`${m.delsys} ${esc(m.modulation)} · ${m.symbolrate?m.symbolrate/1000:'?'} kS/s`;
 const n=r.groups.reduce((k,g)=>k+g.stale.length,0);
 box.innerHTML=`<details class="dupbox"><summary><b>${L('scan.stale',{n})}</b> <span class="muted">– ${L('scan.stale_hint')}</span></summary>
 <table><thead><tr><th><input type="checkbox" checked onchange="document.querySelectorAll('.sst').forEach(c=>c.checked=this.checked)"></th><th>${L('scan.mux')}</th><th>${L('scan.stale_params')}</th><th>${L('scan.stale_svcs')}</th><th>${L('scan.stale_instead')}</th></tr></thead><tbody>
 ${r.groups.flatMap(g=>g.stale.map(m=>`<tr><td><input type="checkbox" class="sst" value="${m.uuid}" checked></td><td><b>${esc(m.name)}</b><br><span class="muted small">TSID ${g.tsid} · ${L('scan.stale_since',{d:m.created?new Date(m.created*1000).toLocaleDateString(LOCALE):'?'})}</span></td>
  <td>${par(m)}</td><td>${m.services}</td>
  <td>${g.good.length?g.good.map(x=>`<b>${esc(x.name)}</b> <span class="muted">${par(x)}</span>`).join('<br>'):`<span class="muted">${L('scan.stale_none')}</span>`}</td></tr>`)).join('')}</tbody></table>
 <div class="bar" style="margin-top:8px"><button class="b bad" onclick="scanStaleOff()">${L('scan.stale_disable')}</button></div></details>`}
async function scanStaleOff(){const uuids=[...document.querySelectorAll('.sst:checked')].map(c=>c.value);if(!uuids.length)return msg(L('common.nothing_selected'));
 if(!confirm(L('scan.stale_confirm',{n:uuids.length})))return;
 try{const r=await api('/api/scan-mux-disable',{uuids});msg(L('scan.stale_disabled',{n:r.disabled.length}),true);scanStale()}catch(e){msg(e.message)}}
// ---------- Deaktivierte Kopie wieder probieren ----------
// Hat der Eintrag mit Sendern keinen Empfang mehr und gibt es eine deaktivierte Kopie mit anderen Empfangsdaten,
// hat der Sender vielleicht umgestellt: Kopie einschalten und suchen lassen, dann Sender umhängen oder zurück
const muxPar=m=>`${m.delsys} ${esc(m.modulation)} · ${m.symbolrate?m.symbolrate/1000:'?'} kS/s`;
async function scanRevive(){let r;try{r=await api('/api/scan-revivable')}catch(e){return}const box=$('#scanrevive');
 if(!box||cur!='scan')return;
 box.innerHTML=r.groups.map(g=>`<div class="alert" style="margin:8px 0">${L('scan.rev_hint',{name:esc(g.broken[0].name),
  par:muxPar(g.broken[0]),n:g.broken.reduce((k,m)=>k+m.channels,0)})}
  ${g.spare.map(m=>`<div class="bar" style="margin:6px 0 0" data-rev="${m.uuid}"><span>${L('scan.rev_spare',{par:muxPar(m)})}</span>
   <button class="b sm" onclick="scanReviveTry('${m.uuid}')">${L('scan.rev_try')}</button></div>`).join('')}</div>`).join('')}
async function scanReviveTry(uuid){const row=document.querySelector(`[data-rev="${uuid}"]`);
 const say=t=>{if(row)row.innerHTML=`<span>${t}</span>`};say(L('scan.rev_running'));
 try{await api('/api/scan-revive-try',{uuid})}catch(e){say('');return msg(e.message)}
 for(let i=0;i<60;i++){await new Promise(x=>setTimeout(x,3000));let s;try{s=await api('/api/scan-revive-status?uuid='+uuid)}catch(e){continue}
  if(s.busy)continue;
  if(s.ok){if(row)row.innerHTML=`<span>${L('scan.rev_ok',{n:s.services})}</span><button class="b sm" onclick="scanReviveMove('${uuid}')">${L(
    'scan.rev_move')}</button><button class="b sec sm" onclick="scanReviveUndo('${uuid}')">${L('scan.rev_undo')}</button>`;return}
  break}
 try{await api('/api/scan-revive-undo',{uuid})}catch(e){}
 msg(L('scan.rev_failed'));scanRevive()}
async function scanReviveMove(uuid){if(!confirm(L('scan.rev_move_q')))return;
 try{const r=await api('/api/scan-revive-move',{uuid});msg(L('scan.rev_moved',{n:r.moved.length})+(r.missing.length?'\n'+L(
  'scan.rev_missing',{list:r.missing.join(', ')}):''),!r.missing.length);scanRevive();scanStale()}catch(e){msg(e.message)}}
async function scanReviveUndo(uuid){try{await api('/api/scan-revive-undo',{uuid});scanRevive()}catch(e){msg(e.message)}}
// ---------- Standbilder ----------
// Nur im Hintergrund: Platzhalter sofort, Bilder einzeln nacheinander und nur für sichtbare Zeilen, jede Minute
// erneuert, solange der Reiter offen ist. Die Seite bleibt ohne Bilder voll bedienbar.
const snapBox=(k,u)=>`<div class="snapbox" data-snap="${k}=${u}"><span class="muted small">${L('scan.snap_wait')}</span></div>`;
let SNAPQ=[],SNAPBUSY=false,SNAPOBS=null;
function snapWatch(){if(!('IntersectionObserver' in window))return;SNAPOBS?.disconnect();
 SNAPOBS=new IntersectionObserver(es=>es.forEach(e=>{e.target._vis=e.isIntersecting;if(e.isIntersecting)snapQueue(e.target)}),{rootMargin:'100px'});
 document.querySelectorAll('.snapbox').forEach(b=>SNAPOBS.observe(b))}
function snapQueue(b){if(!SNAPQ.includes(b)&&Date.now()-(b._at||0)>55000)SNAPQ.push(b);snapNext()}
async function snapNext(){if(SNAPBUSY)return;
 while(SNAPQ.length){const b=SNAPQ.shift();if(cur!='scan'||!b.isConnected||!b._vis)continue;
  SNAPBUSY=true;b._at=Date.now();
  try{const r=await fetch('/api/snapshot?'+b.dataset.snap);
   if(r.ok){const url=URL.createObjectURL(await r.blob());let img=b.querySelector('img');
    if(!img){b.innerHTML='';img=document.createElement('img');img.alt='';b.append(img)}
    if(img.src.startsWith('blob:'))URL.revokeObjectURL(img.src);img.src=url;b.title=L('scan.snap_at',{t:hm(Date.now()/1000)})}
   else if(!b.querySelector('img'))b.innerHTML=`<span class="muted small">${L('scan.snap_none')}</span>`}
  catch(e){}finally{SNAPBUSY=false}}}
setInterval(()=>{if(cur=='scan')document.querySelectorAll('.snapbox').forEach(b=>{if(b._vis)snapQueue(b)})},60000);
// ---------- Frequenz-Suchlauf für Kabelnetze ----------
// Nur sichtbar, wenn TVHeadend ein DVB-C-Netz hat. Probiert das Kanalraster durch, behält Transponder mit Diensten.
let CABT=null;
async function renderCable(){let r;try{r=await api('/api/cable')}catch(e){return}const box=$('#cablebox');if(!box||cur!='scan')return;
 clearTimeout(CABT);const j=r.job;
 if(!r.networks.length&&!j){box.innerHTML='';return}
 if(j&&!j.finished){box.innerHTML=`<div class="dupbox"><b>${L('cab.title')}</b> – ${L('cab.progress',{n:j.checked||0,total:j.total,found:j.locked||0})}
  <div class="prog" style="max-width:none"><div style="width:${j.total?Math.round((j.checked||0)/j.total*100):0}%"></div></div>
  <div class="bar"><button class="b bad sm" onclick="cableCancel()">${L('scan.cancel')}</button><span class="muted small">${L('cab.running_hint')}</span></div></div>`;
  CABT=setTimeout(()=>{if(cur=='scan')renderCable()},10000);return}
 if(j&&j.finished){box.innerHTML=`<div class="dupbox"><b>${L('cab.title')}</b> – ${L(j.cancelled?'cab.done_cancelled':'cab.done',{n:j.found.length,removed:j.removed||0,skipped:j.skipped||0})}
  ${j.found.length?`<table><thead><tr><th>${L('cab.freq')}</th><th>${L('cab.sr')}</th><th>${L('cab.mod')}</th><th>TSID</th><th>${L('scan.stale_svcs')}</th></tr></thead><tbody>
   ${j.found.map(f=>`<tr><td><b>${(f.frequency/1e6).toFixed(1)} MHz</b></td><td>${f.symbolrate}</td><td>${esc(f.modulation)}</td><td>${f.tsid}</td><td>${f.services}</td></tr>`).join('')}</tbody></table>`:''}
  <div class="bar" style="margin-top:8px">${j.found.length?`<button class="b" onclick="scanEval()">${L('scan.eval')}</button>`:''}<button class="b sec sm" onclick="cableClear()">${L('cab.hide')}</button></div></div>`;return}
 const n=r.networks[0];
 box.innerHTML=`<details class="dupbox"><summary><b>${L('cab.title')}</b> <span class="muted">– ${L('cab.hint')}</span></summary>
  <form class="ed" onsubmit="event.preventDefault();cableStart(this)" oninput="cableCount(this)">
  ${r.networks.length>1?`<label class="wide">${L('cab.network')}<select name="network">${r.networks.map(x=>`<option value="${x.uuid}">${esc(x.name)} (${x.muxes})</option>`).join('')}</select></label>`
   :`<input type="hidden" name="network" value="${n.uuid}">`}
  <label>${L('cab.from')}<input type="number" name="from" step="any" min="40" max="1006" value="${n.raster}"></label>
  <label>${L('cab.to')}<input type="number" name="to" step="any" min="40" max="1006" value="${n.top}"></label>
  <label>${L('cab.step')}<input type="number" name="step" step="0.25" min="1" max="16" value="8"></label>
  <label>${L('cab.srs')}<input name="srs" value="${n.symbolrate}" placeholder="6900, 6875"></label>
  <div class="wide"><span class="muted">${L('cab.mod')}:</span> ${['QAM/256','QAM/64','QAM/128','QAM/AUTO'].map(m=>`<label class="chk"><input type="checkbox" name="mod" value="${m}" ${m==n.modulation?'checked':''}> ${m=='QAM/AUTO'?L('cab.auto'):m}</label>`).join('')}</div>
  <p class="muted small wide" style="margin:0">${L('cab.form_hint',{n:n.muxes})}</p>
  <div class="wide bar" style="margin:0"><button class="b">${L('cab.start')}</button><span class="muted" id="cabcount"></span></div></form></details>`;
 cableCount(box.querySelector('form'))}
function cableReq(f){return {network:f.network.value,from:+f.from.value,to:+f.to.value,step:+f.step.value,
 symbolrates:f.srs.value.split(/[ ,;]+/).filter(Boolean).map(Number),modulations:[...f.querySelectorAll('[name=mod]:checked')].map(x=>x.value)}}
function cableCount(f){const r=cableReq(f),nf=r.step>0?Math.max(0,Math.floor((r.to-r.from)/r.step)+1):0;
 $('#cabcount').textContent=L('cab.count',{n:nf*r.symbolrates.length*r.modulations.length,f:nf})}
async function cableStart(f){const r=cableReq(f);if(!confirm(L('cab.confirm')))return;
 try{await api('/api/cable-start',r);msg(L('cab.started'),true);renderCable()}catch(e){msg(e.message)}}
async function cableCancel(){if(!confirm(L('cab.cancel_confirm')))return;try{await api('/api/cable-cancel',{});renderCable()}catch(e){msg(e.message)}}
async function cableClear(){try{await api('/api/cable-clear',{});renderCable()}catch(e){msg(e.message)}}
