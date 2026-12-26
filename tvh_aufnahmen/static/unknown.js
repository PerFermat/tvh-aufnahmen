// Reiter „Nicht eingetragene Dateien“: Import
function renderUnknown(){
 if(!S.unknown.length){$('#main').innerHTML=`<p class="muted">${L('unk.none')}</p>`;return}
 const found=HTSB?S.unknown.filter(u=>htsMatch(u.path,u.size)).length:0;
 let h=`<details class="htsbox"${HTSB?'':' open'}><summary>📂 ${L('hts.title')}${HTSB?` – <b>${L('hts.found',{n:found,m:S.unknown.length})}</b>`:
  ''}</summary><p class="muted small">${L('hts.unk_hint')}</p>${htsSourceHtml('unk')}</details>
 <div class="bar"><button class="b sec" onclick="bulk()">${L('unk.bulk')}</button>
 <button class="b bad" onclick="unkDelete()">${L('unk.delete_sel')}</button>
 <label><input type="checkbox" onchange="document.querySelectorAll('.cu').forEach(c=>c.checked=this.checked)"> ${L('common.select_all')}</label></div>
 <table><tr><th></th><th>${L('common.file')}</th><th>${L('unk.suggestion')}</th><th>${L('common.size')}</th><th></th></tr>`;
 S.unknown.forEach((u,i)=>{h+=`<tr><td><input type="checkbox" class="cu" data-i="${i}"></td><td class="f">${esc(u.rel)}</td>
 <td>${(m=>m?`<span class="tag ok">📂 ${L(m.meta?'hts.from_meta':'hts.from')}</span> ${esc(m.title)}${m.subtitle?' – '+esc(m.subtitle):''}<br><span class="muted">${esc(
  m.channelname||L('unk.channel_unknown'))} · ${fmt(m.start)}</span>`:`${esc(u.suggest.title)}<br><span class="muted">${esc(u.suggest.channelname||L(
  'unk.channel_unknown'))} · ${fmt(u.suggest.start)}${u.suggest.duration_known?'':' · '+L('unk.duration_guessed')}</span>`)(unkMeta(u))}</td>
 <td>${gb(u.size)}</td><td class="acts"><button class="b" onclick="edit(${i})">${L(
  'common.edit')}</button> <button class="b bad" onclick="unkDelete([${i}])">${L('common.delete')}</button></td></tr><tr id="ed${i}" hidden><td colspan="5"></td></tr>`});
 $('#main').innerHTML=h+'</table>'}
// Vorschlag: aus der Sicherung (falls geladen und gefunden) oder der Metadaten-Datei daneben, sonst aus Dateiname und Ordner
const unkMeta=u=>htsMatch(u.path,u.size)||(u.meta?{...u.meta,meta:true}:null);
const unkSug=u=>{const m=unkMeta(u);return m?{title:m.title,subtitle:m.subtitle,description:m.description,
 channelname:m.channelname,start:m.start,stop:m.stop,hts:m}:u.suggest};
function edit(i){const row=$('#ed'+i);if(!row.hidden){row.hidden=true;return}
 const u=S.unknown[i],s=unkSug(u);row.hidden=false;
 row.firstElementChild.innerHTML=`<form class="ed" onsubmit="event.preventDefault();save(${i},this)">
 <label class="wide">${L('common.title')}<input name="title" required value="${esc(s.title)}"></label>
 <label class="wide">${L('unk.subtitle')}<input name="subtitle" value="${esc(s.subtitle||'')}"></label>
 <label>${L('common.channel')}<input name="channelname" list="chans" value="${esc(s.channelname)}" placeholder="${L('unk.unknown')}"></label>
 <label>${L('common.start')}<input type="datetime-local" name="start" required value="${dtl(s.start)}"></label>
 <label>${L('common.end')}<input type="datetime-local" name="stop" required value="${dtl(s.stop)}"></label>
 <label class="wide">${L('common.description')}<textarea name="description" rows="5">${esc(s.description||'')}</textarea></label>
 <label class="wide">${L('common.comment')}<input name="comment" value="${L('unk.imported')}"></label>
 <div class="wide" style="display:flex;gap:10px"><button class="b">${L('unk.add')}</button>
  <button type="button" class="b sec" onclick="$('#ed${i}').hidden=true">${L('common.close')}</button></div></form>`}
function payload(u,f){const ch=S.channels.find(c=>c.name===f.channelname),m=unkMeta(u);
 return {...(m?{start_extra:m.start_extra,stop_extra:m.stop_extra,playcount:m.playcount,playposition:m.playposition,episode:m.episode,extra:m.extra}:{}),path:u.path,title:f.title,subtitle:f.subtitle,description:f.description,comment:f.comment,
  channelname:f.channelname,channel:ch?ch.uuid:'',start:Math.floor(new Date(f.start).getTime()/1000),stop:Math.floor(
   new Date(f.stop).getTime()/1000)}}
async function save(i,form){const f=Object.fromEntries(new FormData(form));
 try{await api('/api/import',payload(S.unknown[i],f));msg(L('unk.added',{t:f.title}),true);await load()}catch(e){msg(e.message)}}
async function bulk(){const sel=[...document.querySelectorAll('.cu:checked')].map(c=>S.unknown[c.dataset.i]);
 if(!sel.length)return msg(L('common.nothing_selected'));
 if(!confirm(L('unk.confirm_bulk',{n:sel.length})))return;
 let ok=0,err=[];for(const u of sel){const s=unkSug(u);
  try{await api('/api/import',payload(u,{title:s.title,subtitle:s.subtitle||'',description:s.description||'',channelname:s.channelname||'',
   comment:L('unk.imported'),start:dtl(s.start),stop:dtl(s.stop)}));
   ok++}catch(e){err.push(u.rel+': '+e.message)}}
 msg(L('unk.added_n',{n:ok})+(err.length?'. '+L('common.error',{err:err.join('; ')}):''),!err.length);await load()}
// Dateien endgültig löschen (z. B. Rest eines abgebrochenen Schnitts) – der Server löscht nur, was zu keinem Eintrag
// gehört und seit ein paar Minuten nicht mehr geschrieben wird
async function unkDelete(idx){const sel=(idx||[...document.querySelectorAll('.cu:checked')].map(c=>+c.dataset.i)).map(i=>S.unknown[i]);
 if(!sel.length)return msg(L('common.nothing_selected'));
 if(!confirm(L('unk.confirm_delete',{n:sel.length,size:gb(sel.reduce((a,u)=>a+u.size,0))})+'\n\n'+sel.map(u=>u.rel).join('\n')))return;
 try{const r=await api('/api/delete-unknown',{paths:sel.map(u=>u.path)});
  msg(L('unk.deleted_n',{n:r.deleted})+(r.skipped.length?'\n'+L('unk.delete_skipped',{list:r.skipped.join(', ')}):''),!r.skipped.length);
  await load()}catch(e){msg(e.message)}}
// ---------- Daten aus einer Sicherung des TVHeadend-Ordners (hts_import.py) ----------
// Einmal laden (Ordner im Browser, Archiv hochladen oder Pfad auf dem Server), dann je Datei über den Namen zuordnen –
// für „Nicht eingetragene Dateien“ (ctx 'unk') und den Reiter „Metadaten“ (ctx = uuid der Aufnahme)
let HTSB=null;  // {entries:[{name,size,title,subtitle,description,channelname,start,stop,…}], src}
const HTSRX=/(^|\/)[0-9a-f]{32}$/;  // wie hts_import.ENTRY_RE: Dateiname = uuid, ob unter dvr/log oder einzeln
function htsMatch(path,size){if(!HTSB)return null;const n=(path||'').split('/').pop(),c=HTSB.entries.filter(e=>e.name==n);
 if(!c.length&&size)return HTSB.entries.find(e=>e.size==size)||null;  // umbenannt, z. B. „Film (1).ts“ – auf das Byte gleich groß
 return c.length>1&&size?(c.find(e=>e.size==size)||c[0]):c[0]||null}
function htsSourceHtml(ctx){return `<div class="ed htsb">
 <label class="wide">${L('hts.meta_file')}<input type="file" accept=".json" multiple onchange="htsMeta(this,'${ctx}')"></label>
 <label>${L('hts.folder')}<input type="file" webkitdirectory onchange="htsFolder(this,'${ctx}')"></label>
 <label>${L('hts.archive')}<input type="file" accept=".zip,.gz,.tgz,.tar" onchange="htsArchive(this,'${ctx}')"></label>
 <label class="wide">${L('hts.server')}<span class="bar" style="margin:0;flex-wrap:nowrap"><input id="htspath-${ctx}" placeholder="${L(
  'hts.server_ph')}" style="flex:1"><button type="button" class="b sec" onclick="htsPath('${ctx}')">${L('hts.load')}</button></span></label>
 <div class="wide muted small" id="htsinfo-${ctx}">${HTSB?L('hts.loaded',{n:HTSB.entries.length,src:esc(HTSB.src)}):''}</div></div>`}
// Wie hts_import.slim: Texte je Sprache → erster Text; nur Einträge mit Datei
function htsSlim(e){const f=(e.files||[]).find(x=>x&&x.filename);if(!f)return null;
 const t=v=>v&&typeof v=='object'?Object.values(v).find(x=>typeof x=='string'&&x)||'':typeof v=='string'?v:'',n=k=>parseInt(e[k])||0;
 const r={name:f.filename.split('/').pop(),size:f.size||0,title:t(e.title),subtitle:t(e.subtitle),description:t(e.description),
  channelname:e.channelname||'',start:n('start'),stop:n('stop'),start_extra:n('start_extra'),stop_extra:n('stop_extra'),
  playcount:n('playcount'),playposition:n('playposition'),episode:e.episode&&typeof e.episode=='object'?e.episode:null};return r.title?r:null}
async function htsFolder(inp,ctx){const files=[...inp.files].filter(f=>HTSRX.test(f.webkitRelativePath||f.name)&&f.size<1048576);
 const out=[];for(const f of files){try{const e=htsSlim(JSON.parse(await f.text()));if(e)out.push(e)}catch(e){}}
 htsLoaded({entries:out},(inp.files[0]&&inp.files[0].webkitRelativePath||'').split('/')[0],ctx)}
// Metadaten-Dateien aus dem Download-Dialog (metafile.py; geprüft wie dort in parse)
async function htsMeta(inp,ctx){const out=[],files=[...inp.files];if(!files.length)return;
 for(const f of files){try{const d=JSON.parse(await f.text());
  if(d.format=='tvh-aufnahmen-metadaten'&&d.title&&d.stop>d.start)out.push({...d,meta:true})}catch(e){}}
 if(!out.length)return msg(L('hts.meta_bad'));htsLoaded({entries:out},files.map(f=>f.name).join(', '),ctx)}
async function htsArchive(inp,ctx){const f=inp.files[0];if(!f)return;$('#htsinfo-'+ctx).textContent=L('hts.reading');
 try{const r=await fetch('/api/hts-read',{method:'POST',body:f}),j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(j.error||r.status);
  htsLoaded(j,f.name,ctx)}catch(e){$('#htsinfo-'+ctx).textContent='';msg(e.message)}}
async function htsPath(ctx){const p=$('#htspath-'+ctx).value.trim();if(!p)return;$('#htsinfo-'+ctx).textContent=L('hts.reading');
 try{htsLoaded(await api('/api/hts-read-path',{path:p}),p,ctx)}catch(e){$('#htsinfo-'+ctx).textContent='';msg(e.message)}}
// Geladen: in „Nicht eingetragene Dateien“ gleich die Formulare der gefundenen Dateien ausgefüllt öffnen – so sieht
// man vor dem Eintragen, was übernommen wird
function htsLoaded(r,src,ctx){if(!r.entries.length){$('#htsinfo-'+ctx).textContent='';return msg(L('hts.none'))}
 HTSB={entries:r.entries,src:src||''};if(ctx!='unk')return htsFillMeta(ctx);if(cur!='unknown')return;renderUnknown();
 const hit=S.unknown.map((u,i)=>htsMatch(u.path,u.size)?i:-1).filter(i=>i>=0);
 hit.slice(0,20).forEach(i=>edit(i));
 msg(hit.length?L('hts.found',{n:hit.length,m:S.unknown.length}):L('hts.no_match',{n:r.entries.length}),!!hit.length)}
// Reiter „Metadaten“: Titel, Untertitel und Beschreibung aus der Sicherung in das Formular – gespeichert wird mit „Speichern“
function htsFillMeta(u){const r=R(u),one=HTSB.entries.length==1&&HTSB.entries[0],m=htsMatch(r.rel,r.size)||(one&&one.meta?one:null),f=$('#rt-meta form');
 if($('#htsinfo-'+u))$('#htsinfo-'+u).textContent=L('hts.loaded',{n:HTSB.entries.length,src:HTSB.src});
 if(!m)return msg(L('hts.not_found',{f:r.rel.split('/').pop()}));
 f.title.value=m.title;f.subtitle.value=m.subtitle;f.description.value=m.description;msg(L('hts.filled'),true)}
