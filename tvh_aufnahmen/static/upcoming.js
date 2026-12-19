// Reiter „Geplante Aufnahmen“: alle zukünftigen Termine, auch die einzelnen Termine von Serienaufnahmen
let UPQ='',UP=[],UPSEL=new Set();  // UPSEL: angehakte Termine (Mehrfachbearbeitung)
async function renderUpcoming(){let d;
 try{[d]=await Promise.all([api('/api/upcoming'),loadReminders()])}catch(e){$('#main').innerHTML='<p class="muted">'+esc(e.message)+'</p>';return}
 if(cur!='upcoming')return;UP=d.upcoming;UPSEL=new Set(UP.filter(e=>UPSEL.has(e.uuid)).map(e=>e.uuid));
 $('#main').innerHTML=`<div class="bar tools"><input type="search" placeholder="${L('up.search')}" value="${esc(
  UPQ)}" oninput="UPQ=this.value;fillUpcoming()" style="flex:1;min-width:220px"><span id="upsel" class="bar" style="margin:0"></span></div>
 ${d.conflicts.length?`<div class="alert">⚠ <b>${L('up.conflicts',{n:d.conflicts.length})}</b> ${L('up.conflicts_hint',
  {n:d.tuners})}<ul>${d.conflicts.map(g=>`<li>${esc(wday(g.start))} ${L('ar.from',{t:hm(g.start)})}${g.network?' – '+esc(L('up.conflict_iptv_g',{net:g.network,limit:g.limit})):''}: ${g.uuids.map(u=>
  UP.find(e=>e.uuid==u)).filter(Boolean).map(e=>
  `<span class="cfl">${esc(e.disp_title)} <span class="muted">(${esc(e.channelname)})</span>${e.broadcast&&
   e.sched_status!='recording'?` <button class="b sec sm" onclick="altDialog('${e.uuid}')">${L('up.alt')}</button>`:
   ''}</span>`).join(' · ')}</li>`).join('')}</ul></div>`:''}
 ${REM.length?`<h3>🔔 ${L('up.reminders')}</h3><ul class="remlist">${REM.map(r=>`<li>${esc(wday(r.start))} ${hm(
  r.start)} · ${esc(r.channel)} · <a onclick="showEvent(${r.eventId})"><b>${esc(
  r.title)}</b></a> <button class="b sec sm" onclick="toggleRemind(${r.eventId})">${L(
  'common.delete')}</button></li>`).join('')}</ul>`:''}
 <p class="muted" id="upcount"></p><table><thead><tr><th><input type="checkbox" id="upall" title="${L('rec.all_visible')}"
  onchange="document.querySelectorAll('.cu').forEach(c=>{c.checked=this.checked;upPick(c)})"></th><th>${L('ar.th_when')}</th><th>${L('common.channel')}</th><th>${L(
  'common.title')}</th><th>${L('up.series')}</th><th></th></tr></thead><tbody id="upbody"></tbody></table>`;
  fillUpcoming()}
function fillUpcoming(){const words=UPQ.toLowerCase().split(/\s+/).filter(Boolean);
 const list=UP.filter(e=>words.every(w=>[e.disp_title,e.disp_subtitle,e.channelname,e.autorec_caption].join(' ').toLowerCase().includes(w)));
 $('#upcount').textContent=L('up.count',{n:list.length,total:UP.length});
 $('#upbody').innerHTML=list.map(e=>`<tr><td><input type="checkbox" class="cu" value="${e.uuid}" ${UPSEL.has(
  e.uuid)?'checked':''} onchange="upPick(this)"></td><td style="white-space:nowrap">${esc(wday(
  e.start))}<br><span class="muted">${hm(e.start)}–${hm(e.stop)}</span></td>
 <td>${esc(e.channelname)}</td><td><b>${esc(e.disp_title)}</b>${e.disp_subtitle?'<br><span class="muted">'+esc(
  e.disp_subtitle.split('\n')[0])+'</span>':''}${e.sched_status=='recording'?
  `<br><span class="tag" style="color:var(--bad)">${L('up.recording_now')}</span>`:''}${e.enabled===false?
  `<br><span class="tag">${L('common.disabled')}</span>`:''}${e.conflict?`<br><span class="tag conflict">⚠ ${L(
  'up.conflict_tag')}</span>`:''}</td>
 <td>${e.autorec?esc(e.autorec_caption||L('up.series')):`<span class="muted">${L('up.single')}</span>`}</td>
 <td style="white-space:nowrap"><button class="b sec" onclick="editUpcoming('${e.uuid}')">${L(
  'common.edit')}</button> ${e.enabled===false?`<button class="b sec" onclick="enableUpcoming('${e.uuid}')">${L('up.reenable')}</button>`
  :`<button class="b bad" onclick="cancelUpcoming('${e.uuid}')">${e.sched_status=='recording'?L('up.stop'):e.autorec?L(
   'up.skip'):L('common.delete')}</button>`}</td></tr>`).join('')
 upSelBar()}
// ---------- Mehrfachbearbeitung ----------
function upPick(c){c.checked?UPSEL.add(c.value):UPSEL.delete(c.value);upSelBar()}
const upSelList=()=>UP.filter(e=>UPSEL.has(e.uuid));
function upSelBar(){const sel=upSelList(),el=$('#upsel');if(!el)return;
 el.innerHTML=sel.length?`<b>${L('up.sel',{n:sel.length})}</b>
  <button class="b bad" onclick="upBulkCancel()">${L('up.bulk_cancel')}</button>
  ${sel.some(e=>e.enabled===false)?`<button class="b sec" onclick="upBulkEnable()">${L('up.reenable')}</button>`:''}
  <button class="b sec" onclick="upBulkEdit()">${L('common.edit')}</button>
  <button class="b sec" onclick="UPSEL.clear();fillUpcoming()">✕</button>`:''}
async function upBulkDone(text){UPSEL.clear();msg(text,true);renderUpcoming()}
// Einzelaufnahmen werden gelöscht, Termine von Serienaufnahmen abgeschaltet (sonst plant die Serie sie neu)
async function upBulkCancel(){const sel=upSelList(),run=sel.filter(e=>e.sched_status=='recording'),
  rest=sel.filter(e=>!run.includes(e)&&!(e.autorec&&e.enabled===false));
 const d=rest.filter(e=>!e.autorec).length,k=rest.length-d;
 if(!rest.length)return msg(L('up.bulk_none'));
 if(!confirm(L('up.bulk_confirm',{d,s:k})+(run.length?'\n'+L('up.bulk_running',{n:run.length}):'')))return;
 try{const r=await api('/api/upcoming-bulk-cancel',{uuids:sel.map(e=>e.uuid)});
  upBulkDone(L('up.bulk_done',{d:r.deleted,s:r.disabled}))}catch(e){msg(e.message)}}
async function upBulkEnable(){try{const r=await api('/api/upcoming-bulk-enable',{uuids:upSelList().map(e=>e.uuid)});
  upBulkDone(L('up.bulk_enabled',{n:r.enabled}))}catch(e){msg(e.message)}}
async function upBulkEdit(){const sel=upSelList();let schema;try{schema=await upEditSchema()}catch(e){return msg(e.message)}
 dialog(`<h2 style="margin:0 90px 6px 0">${L('up.bulk_title',{n:sel.length})}</h2><p class="muted small">${L('up.bulk_hint')}</p>
 <form class="ed" onsubmit="event.preventDefault();upBulkSave(this)"
  onchange="const g=event.target.closest('.favbf');if(g&&!event.target.classList.contains('bk'))g.querySelector('.bk').checked=true">
 ${schema.props.map(p=>`<fieldset class="favbf wide" data-id="${p.id}"><legend><label class="chk"><input type="checkbox"
  class="bk"> ${esc(p.caption)}</label></legend><div class="ed">${idnodeField(p)}</div></fieldset>`).join('')}
 <div class="wide bar" style="margin:0"><button class="b">${L('up.bulk_apply',{n:sel.length})}</button></div></form>`)}
async function upBulkSave(f){const schema=await upEditSchema(),all=readIdnodeForm(f,schema),fields={};
 f.querySelectorAll('.favbf').forEach(g=>{if(g.querySelector('.bk').checked)fields[g.dataset.id]=all[g.dataset.id]});
 if(!Object.keys(fields).length)return msg(L('fav.bulk_nothing'));
 try{const r=await api('/api/upcoming-bulk-save',{uuids:upSelList().map(e=>e.uuid),fields});$('#dlg').close();
  upBulkDone(L('up.bulk_saved',{n:r.saved}))}catch(e){msg(e.message)}}
// Konflikt lösen: andere Ausstrahlungen derselben Sendung, je mit „frei“ oder dem, womit sie kollidieren würden
async function altDialog(uuid){const e=UP.find(x=>x.uuid==uuid);
 dialog(`<h2 style="margin:0 90px 6px 0">${L('up.alt_title',{t:esc(e.disp_title)})}</h2><p class="muted">${esc(wday(
  e.start))} ${hm(e.start)} · ${esc(e.channelname)}</p><div id="altlist"><p class="muted">${L('common.loading')}</p></div>`);
 let r;try{r=await api('/api/alternatives?uuid='+uuid)}catch(err){$('#altlist').innerHTML='<p class="muted">'+esc(err.message)+'</p>';return}
 const a=r.alternatives.sort((x,y)=>(y.free-x.free)||(x.start-y.start));
 $('#altlist').innerHTML=a.length?`<p class="muted">${L(e.autorec?'up.alt_hint_series':'up.alt_hint')}</p><table><tbody>${a.map(x=>`<tr>
  <td style="white-space:nowrap">${esc(wday(x.start))}<br><span class="muted">${hm(x.start)}–${hm(x.stop)}</span></td>
  <td>${esc(x.channelName)}${x.hd?' <span class="tag">HD</span>':''}</td>
  <td>${x.free?`<span class="tag ok">${L('up.alt_free')}</span>`:`<span class="tag conflict">⚠ ${L('up.alt_clash',{t:
   esc(x.clash.join(', '))})}</span>`}</td>
  <td><button class="b${x.free?'':' sec'}" onclick="altMove('${uuid}',${x.eventId})">${L(
   'up.alt_move')}</button></td></tr>`).join('')}</tbody></table>`
  :`<p>${L('up.alt_none')}</p>`}
async function altMove(uuid,event){try{const r=await api('/api/move-recording',{uuid,event});$('#dlg').close();
  msg(r.conflict?L('up.alt_moved_clash'):L('up.alt_moved'),!r.conflict);renderUpcoming()}catch(err){msg(err.message)}}
async function cancelUpcoming(uuid){const e=UP.find(x=>x.uuid==uuid);
 const q=e.sched_status=='recording'?L('up.confirm_stop',{t:e.disp_title})
  :L(e.autorec?'up.confirm_skip':'up.confirm_delete',{t:e.disp_title,day:wday(e.start),time:hm(e.start)});
 if(!confirm(q))return;try{await api('/api/upcoming-cancel',{uuid});msg(L('up.done',{t:e.disp_title}),true);
  renderUpcoming()}catch(err){msg(err.message)}}
async function enableUpcoming(uuid){const e=UP.find(x=>x.uuid==uuid);
 try{await api('/api/upcoming-enable',{uuid});msg(L('up.done',{t:e.disp_title}),true);renderUpcoming()}catch(err){msg(err.message)}}
// Geplanten Termin bearbeiten (Ordner, Profil, Vor-/Nachlauf …) – Felder wie UPCOMING_EDIT in epg.py
const UPEDIT=['directory','config_name','pri','start_extra','stop_extra','retention','removal','comment'];
async function upEditSchema(){const s=await formSchema('dvrentry');return {props:UPEDIT.map(id=>s.props.find(p=>p.id==id)).filter(Boolean)}}
async function editUpcoming(uuid,title){let schema,v;
 try{[schema,v]=await Promise.all([upEditSchema(),api('/api/upcoming-entry?uuid='+uuid)])}catch(e){return msg(e.message)}
 const e=(UP||[]).find(x=>x.uuid==uuid);title=title||(e&&e.disp_title)||'';
 dialog(`<h2 style="margin:0 90px 4px 0">${L('up.edit_title')}</h2><div class="muted">${esc(title)}${e?' · '+esc(wday(
  e.start))+' '+hm(e.start)+' · '+esc(e.channelname):''}</div>
 ${e&&e.autorec?`<p class="muted small">${L('up.edit_series_hint')}</p>`:''}
 <form class="ed" style="margin-top:12px" onsubmit="event.preventDefault();saveUpcoming(this,'${uuid}','${esc(
  title).replace(/'/g,'')}')">${schema.props.map(p=>idnodeField(p,v[p.id])).join('')}
 <div class="bar wide" style="margin-top:12px"><button class="b">${L('common.save')}</button></div></form>`)}
async function saveUpcoming(form,uuid,title){const conf=readIdnodeForm(form,await upEditSchema());conf.uuid=uuid;
 try{await api('/api/upcoming-save',conf);$('#dlg').close();msg(L('up.saved',{t:title}),true);if(
  cur=='upcoming')renderUpcoming()}catch(e){msg(e.message)}}
// Aufnahme von Hand: fester Sender, Titel und Zeitraum – unabhängig von den Programmdaten
async function manualRecording(){const schema=await formSchema('dvrautorec');
 const chans=(schema.props.find(p=>p.id=='channel')||{enum:[]}).enum.filter(o=>o.key),cfgs=(schema.props.find(p=>
  p.id=='config_name')||{enum:[]}).enum;
 const now=new Date(),d=new Date(Math.ceil(now.getTime()/900000)*900000),e=new Date(d.getTime()+3600000),last=store('manualchan');
 const ymd=x=>x.getFullYear()+'-'+pad(x.getMonth()+1)+'-'+pad(x.getDate()),hhmm=x=>pad(x.getHours())+':'+pad(x.getMinutes());
 dialog(`<h2 style="margin:0 90px 12px 0">${L('hdr.new_rec')}</h2>
 <form class="ed" onsubmit="event.preventDefault();saveManual(this)">
  <label class="wide">${L('common.channel')}<select name="channel" required>${chans.map(o=>`<option value="${esc(
   o.key)}" ${o.key==last?'selected':''}>${esc(o.val)}</option>`).join('')}</select></label>
  <label class="wide">${L('common.title')}<input name="title" required placeholder="${L('up.title_ph')}"></label>
  <label class="wide">${L('up.subtitle_opt')}<input name="subtitle"></label>
  <label>${L('common.date')}<input type="date" name="date" value="${ymd(d)}" required></label>
  <label>${L('up.begin')}<input type="time" name="from" value="${hhmm(d)}" required></label>
  <label>${L('common.end')}<input type="time" name="to" value="${hhmm(e)}" required></label>
  <label>${L('up.pre')}<input type="number" name="pre" min="0" max="60" value="2"></label>
  <label>${L('up.post')}<input type="number" name="post" min="0" max="120" value="5"></label>
  ${cfgs.length>1?`<label>${L('up.profile')}<select name="config">${cfgs.map(o=>`<option value="${esc(o.key)}">${esc(
   o.val)}</option>`).join('')}</select></label>`:''}
  <p class="muted wide" style="margin:0">${L('up.overnight')}</p>
  <div class="wide bar" style="margin:0"><button class="b">${L('up.plan')}</button></div></form>`)}
async function saveManual(f){const start=new Date(f.date.value+'T'+f.from.value);let stop=new Date(f.date.value+'T'+f.to.value);
 if(stop<=start)stop=new Date(stop.getTime()+86400000);
 try{const r=await api('/api/record-manual',{channel:f.channel.value,title:f.title.value,subtitle:f.subtitle.value,
  start:Math.floor(start/1000),stop:Math.floor(stop/1000),start_extra:+f.pre.value,stop_extra:+f.post.value,config:f.config?f.config.value:''});
  store('manualchan',f.channel.value);$('#dlg').close();
  if(r.conflict)msg(L('up.planned',{t:f.title.value})+'\n\n⚠ '+conflictText(r)+'\n'+r.conflict.titles.join(', '));
  else msg(L('up.planned',{t:f.title.value})+`, ${wday(start/1000)} ${hm(start/1000)}–${hm(stop/1000)}`,true);
  if(cur=='upcoming')renderUpcoming()}catch(e){msg(e.message)}}
