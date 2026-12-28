// Detailfenster einer Sendung: Angaben, Bild, Aufnahme/Serienaufnahme, geplante Aufnahme löschen oder
// überspringen, Wiederholungen, Erinnerung per ntfy. Geöffnet aus Programm, Suche, Heute Abend, Favoriten …
// Kennung allein ist nicht eindeutig: Nach einem Neustart vergibt TVHeadend sie neu, eine archivierte Sendung
// hätte dann die Kennung einer anderen – deshalb Sender und Startzeit mitschicken (evArgs)
const evArgs=e=>`${+e.eventId},'${esc(e.channelUuid||'')}',${+e.start||0}`;
const evQuery=(id,ch,start)=>'id='+id+(ch&&start?'&ch='+encodeURIComponent(ch)+'&start='+start:'');
async function showEvent(id,ch,start){let e;try{e=await api('/api/epg/event?'+evQuery(id,ch,start))}catch(err){
 return msg(err.message)}
 const d=e.dvr;
 const schema=await formSchema('dvrautorec'),cfg=(schema.props.find(p=>p.id=='config_name')||{enum:[]}).enum;
 const flags=['hd','widescreen','subtitled','audiodesc','deafsigned','new','repeat'].filter(k=>e[k]).map(k=>({hd:'HD',
  widescreen:'16:9',subtitled:L('ev.subtitled'),audiodesc:L('ev.audiodesc'),deafsigned:L('ev.signed'),new:L('ev.new'),
  repeat:L('ev.repeat')})[k]);
 const extra=[[L('ev.episode'),e.episodeOnscreen],[L('ev.season'),e.seasonNumber?
  `S${e.seasonNumber} E${e.episodeNumber||'?'}`:e.season_pending?'…':''],[L('ev.year'),e.copyright_year],[L('ev.age'),e.ageRating],[L(
  'ev.rating'),e.starRating],[L('ev.category'),(e.category||[]).join(', ')],[L('ev.keywords'),(e.keyword||[]).join(', ')],
  [L('ev.first_aired'),e.first_aired?fmt(e.first_aired):'']].filter(x=>x[1]);
 const wdv=(new Date(e.start*1000).getDay()+6)%7+1;
 EVENT=e;if(e.poster_pending)setTimeout(()=>eventPoster(e),1500);if(e.season_pending)setTimeout(()=>eventSeason(e),1500);
  dialog(`<h2 style="margin:0 40px 4px 0">${esc(e.title)}</h2>${e.subtitle?`<div class="muted">${esc(e.subtitle)}</div>`:''}
 <p><b>${esc(e.channelName)}</b> · ${esc(wday(e.start))}, ${hm(e.start)}–${hm(e.stop)} (${Math.round((e.stop-
  e.start)/60)} min)${flags.length?' · '+flags.join(' · '):''}</p>
 ${e.image?`<img src="${esc(e.image)}" alt="" style="max-width:100%;max-height:220px;border-radius:6px">`:''}
 <div id="evposter">${e.poster?posterFig(e.poster):e.poster_pending?
  `<figure class="wp muted" style="font-size:12px">${L('ev.searching_image')}</figure>`:''}</div>
 ${e.summary&&e.summary!=e.description?`<p><i>${esc(e.summary)}</i></p>`:''}<p style="white-space:pre-line">${esc(
  e.description||L('rec.no_desc'))}</p>
 ${extra.length?`<table>${extra.map(x=>`<tr${x[0]==L('ev.season')?` id="evse"${e.seasonNumber?'':' hidden'}`:
  ''}><td class="muted">${x[0]}</td><td>${esc(x[1])}</td></tr>`).join('')}</table>`:''}
 ${d?`<p class="tag">${d.enabled===false?L('ev.skipped'):d.sched_status=='recording'?L('up.recording_now'):L('ev.planned')}</p>`:''}
 ${e.stop<=Date.now()/1000?`<p class="muted" style="margin-top:14px">${e.archived?L('ev.over_archived'):L(
  'ev.over')}</p><div id="evts"></div>`:`<div class="bar" style="margin-top:14px">${d?'':`<select id="evcfg">${cfg.map(o=>
  `<option value="${esc(o.key)}">${esc(o.val)}</option>`).join('')}</select>`}
  ${e.start<=Date.now()/1000&&e.channelUuid?`<a class="b" style="text-decoration:none" href="${playHref(
   e.channelUuid)}" data-play="${e.channelUuid}" title="${L('live.play_tip')}">▶ ${L('common.play')}</a>
  <button class="b sec" data-ch="${e.channelUuid}" data-n="${esc(e.channelName||
   '')}" onclick="openTeletext(this.dataset.ch,this.dataset.n)">${L('common.teletext')}</button>`:''}
  ${!d?`<button class="b" id="evrec" onclick="recordEvent(this)">${L('ev.record')}</button>`
   :d.enabled===false?`<button class="b" onclick="evEnable()">${L('up.reenable')}</button>`
   :`<button class="b sec" onclick="editUpcoming(EVENT.dvr.uuid,EVENT.title)">${L(
    'common.edit')}</button><button class="b bad" onclick="evCancel()">${d.sched_status=='recording'?L('up.stop'):d.autorec?
    L('up.skip'):L('common.delete')}</button>`}
  ${e.start>Date.now()/1000?`<button class="b sec" id="rembtn" onclick="toggleRemind(${e.eventId})">${remLabel(e.eventId)}</button>`:''}
  <button class="b sec" onclick="$('#serform').hidden=!$('#serform').hidden">${L('ev.series')} …</button></div>`}
 ${e.start<=Date.now()/1000?
  `<div class="bar" style="margin-top:10px"><button class="b sec" onclick="findRepeats(this,${evArgs(e)})">🔁 ${L(
  'ev.find_repeats')}</button></div><div id="reps"></div>`:''}
 <div class="bar" style="margin-top:8px"><button class="b sec" onclick="favFromEvent()">☆ ${L('fav.add')}</button>
  <a class="b sec" style="text-decoration:none" href="https://www.themoviedb.org/search?query=${encodeURIComponent(
   e.title)}" target="_blank" rel="noopener" title="${L('fav.tmdb_tip')}">TMDB ↗</a></div>
 <form id="serform" hidden onsubmit="event.preventDefault();saveSeries(this)"><h3>${L('ev.series')}</h3>
  ${idnodeForm(schema,{name:e.title,title:'^'+e.title.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+'$',channel:e.channelUuid,weekdays:[wdv]})}
  <div class="bar" style="margin-top:12px"><button class="b">${L('ev.series_create')}</button>${previewBtn}</div><div class="arprev"></div></form>`);
 if(e.stop<=Date.now()/1000&&e.channelUuid)eventTimeshift(e)}
let EVENT=null;
// Liegt die beendete Sendung (teilweise) im Timeshift-Puffer? Dann lässt sie sich daraus speichern
async function eventTimeshift(e){let r;try{r=await api(`/api/timeshift?ch=${e.channelUuid}&start=${e.start}&stop=${e.stop}`)}catch(err){return}
 const box=$('#evts');if(EVENT!==e||!box)return;
 if(r.pending){box.innerHTML=`<p class="tag idle">⏪ ${L('ts.pending')}</p>`;return}
 if(!r.from)return;
 box.innerHTML=`<p style="margin:14px 0 6px">⏪ ${r.full?L('ts.full'):L('ts.part',{a:hm(r.from),b:hm(r.to)})}</p>
  <button class="b" onclick="tsSave(this)">${L('ts.save')}</button>`}
// Aufnehmen einer laufenden Sendung, deren Anfang im Timeshift liegt: von Anfang an (true) oder ab jetzt (false)?
// undefined: nichts zu fragen (kommt erst, kein Puffer), null: abgebrochen
async function recAsk(ch,start,stop){const now=Date.now()/1000;if(!ch||start>now||stop<=now)return;
 let r;try{r=await api(`/api/timeshift?ch=${ch}&start=${start}&stop=${stop}`)}catch(e){return}
 if(!r.from||r.from>now-60)return;
 return new Promise(ok=>{const d=document.createElement('dialog'),end=res=>{ok(res);d.remove()};d.className='recask';
  d.innerHTML=`<h2>${L('ts.ask')}</h2><p>${L(!r.start_ok?'ts.ask_part':start-r.rec_from>=30?'ts.ask_pre':'ts.ask_begin',
   {s:hm(start),a:hm(r.rec_from)})}</p><div class="bar"><button class="b" data-r="1">⏪ ${r.start_ok?L('ts.ask_start'):L('ts.ask_since',
   {a:hm(r.from)})}</button><button class="b sec" data-r="0">${L('ts.ask_now')}</button><button class="b sec" data-r="">${L('chn.cancel')}</button></div>`;
  d.onclick=e=>{const b=e.target.closest('[data-r]');if(b)end(b.dataset.r?b.dataset.r=='1':null)};
  d.addEventListener('close',()=>end(null));document.body.append(d);d.showModal()})}
async function tsSave(b){const e=EVENT;b.disabled=true;
 try{await api('/api/timeshift-save',{event:e.eventId,ch:e.channelUuid,start:e.start});$('#dlg').close();msg(L('ts.saved',{t:e.title}),true)}
 catch(err){b.disabled=false;msg(err.message)}}
const posterFig=p=>`<figure class="wp"><a href="${esc(p.page)}" target="_blank" rel="noopener"><img src="${esc(
 p.thumb)}" alt="" onerror="this.closest('figure').remove()"></a><figcaption class="muted">${L(
 'ev.image')}: <a href="${esc(p.page)}" target="_blank" rel="noopener">${esc(p.caption)}${p.kind?' – '+L('ev.kind_'+
 p.kind):''}</a> (${p.src=='tvmaze'?'TVmaze':p.src=='trakt'?'Trakt':p.src=='wikidata'||String(p.thumb).includes(
 'Special:FilePath')?'Wikidata':'Wikipedia'})</figcaption></figure>`;
// Staffel/Folge für die geöffnete Sendung: wird gerade bei Trakt nachgeschlagen – nachfragen, bis es da ist.
// Bis dahin ist die Zeile verborgen (kein „wird gesucht“, das wieder verschwindet und beim Lesen stört)
async function eventSeason(e,tries=0){if(EVENT!==e||!$('#dlg').open||!$('#evse'))return;
 let r;try{r=await api('/api/epg/season?'+evQuery(e.eventId,e.channelUuid,e.start))}catch(err){r={pending:true}}
 if(EVENT!==e||!$('#evse'))return;
 if(r.se){[e.seasonNumber,e.episodeNumber]=r.se;$('#evse').lastElementChild.textContent=`S${r.se[0]} E${r.se[1]}`;
  $('#evse').hidden=false}
 else if(r.pending&&tries<30)setTimeout(()=>eventSeason(e,tries+1),2000)}
// Bild für die geöffnete Sendung: Der Server sucht es vorrangig, hier nachfragen, bis es da ist (max. 1 Minute)
async function eventPoster(e,tries=0){if(EVENT!==e||!$('#dlg').open)return;
 let res;try{res=await api('/api/posters',{keys:[e.poster_key],urgent:true})}catch(err){return}
 const p=res[e.poster_key],box=$('#evposter');if(EVENT!==e||!box)return;
 if(p==='pending'){if(tries<30)setTimeout(()=>eventPoster(e,tries+1),2000);else box.innerHTML='';return}
 box.innerHTML=p?posterFig(p):''}
// Nach einer Änderung im Detailfenster die offene Ansicht nachziehen: Programm neu, in Listen (Favoriten, Suche)
// den Knopf „Aufnehmen“ bzw. die Marke „geplant“ der Sendung austauschen. planned=null (Serienaufnahme, kann
// viele Sendungen betreffen): Favoritenliste neu laden
function afterPlan(e,planned){if(cur=='epg')renderEpg();
 if(planned===null){if(cur=='fav')favHits();return}
 if(typeof EPGR=='object'&&EPGR)EPGR.events.filter(x=>x.eventId==e.eventId).forEach(x=>x.planned=planned);
 document.querySelectorAll('tr.hit').forEach(tr=>{if(!(tr.getAttribute('onclick')||'').includes(`showEvent(${e.eventId},`))return;
  const old=tr.querySelector('.acts [onclick^="quickRecord"],.acts .tag.ok');if(!old)return;
  old.outerHTML=planned?`<span class="tag ok">● ${L('ar.preview_planned')}</span>`:
   `<button class="b sm" ${recData(e)} onclick="quickRecord(${e.eventId},this)">${L('ev.record')}</button>`})}
// Geplante Aufnahme aus dem Detailfenster löschen, überspringen (Serie) oder stoppen – wie im Reiter „Geplant“
async function evCancel(){const e=EVENT,d=e.dvr;
 const q=d.sched_status=='recording'?L('up.confirm_stop',{t:e.title})
  :L(d.autorec?'up.confirm_skip':'up.confirm_delete',{t:e.title,day:wday(e.start),time:hm(e.start)});
 if(!confirm(q))return;try{await api('/api/upcoming-cancel',{uuid:d.uuid});$('#dlg').close();msg(L('up.done',{t:e.title}),true);
  liveRec(e,true);afterPlan(e,false)}catch(err){msg(err.message)}}
async function evEnable(){const e=EVENT;
 try{await api('/api/upcoming-enable',{uuid:e.dvr.uuid});$('#dlg').close();msg(L('up.done',{t:e.title}),true);
  afterPlan(e,true)}catch(err){msg(err.message)}}
async function recordEvent(b){const e=EVENT;b.disabled=true;const front=await recAsk(e.channelUuid,e.start,e.stop);
 if(front===null||EVENT!==e||!$('#evcfg')){b.disabled=false;return}
 try{const r=await api('/api/record',{event:e.eventId,config:$('#evcfg').value,front});$('#dlg').close();liveRec(e);
 if(r.conflict)msg(L('up.planned',{t:EVENT.title})+'\n\n⚠ '+conflictText(r)+'\n'+r.conflict.titles.join(', '));
 else if(front)msg(L(r.front?'ts.rec_ok':'ts.rec_gone',{t:EVENT.title}),!!r.front);
 else msg(L('up.planned',{t:EVENT.title}),true);afterPlan(EVENT,true)}catch(err){b.disabled=false;msg(err.message)}}
async function saveSeries(form){const schema=await formSchema('dvrautorec'),conf=readIdnodeForm(form,schema);
 try{await api('/api/autorec-save',conf);$('#dlg').close();msg(L('ev.series_created',{t:conf.name||conf.title}),true);
  afterPlan(EVENT,null)}catch(e){msg(e.message)}}


// Wiederholungen einer laufenden oder vergangenen Sendung in den kommenden Tagen
async function findRepeats(btn,id,ch,start){btn.disabled=true;$('#reps').innerHTML=`<p class="muted">${L('ev.searching')}</p>`;
 let r;try{r=await api('/api/repeats?'+evQuery(id,ch,start))}catch(e){$('#reps').innerHTML='';btn.disabled=false;return msg(e.message)}
 btn.disabled=false;
 $('#reps').innerHTML=r.repeats.length?`<p class="muted" style="margin:6px 0">${L(r.episode?'ev.repeats_ep':'ev.repeats',{n:r.repeats.length})}:</p>
 <table class="reps">${r.repeats.map(e=>`<tr><td style="white-space:nowrap"><b>${esc(wday(
  e.start))}</b><br><span class="muted">${hm(e.start)}–${hm(e.stop)}</span></td>
  <td>${esc(e.channelName||'')}${e.hd?' <span class="tag">HD</span>':
   ''}<br><a class="evl" onclick="showEvent(${evArgs(e)})">${esc(e.title)}</a>${e.subtitle&&e.subtitle!=e.title?
   ' <span class="muted">– '+esc(e.subtitle.split('\n')[0])+'</span>':''}</td>
  <td style="white-space:nowrap">${e.planned?`<span class="tag keep">${L('ev.planned_tag')}</span>`:
   `<button class="b" onclick="recordRepeat(${e.eventId},this)">${L('ev.record')}</button>`}</td></tr>`).join('')}</table>`
  :`<p class="muted">${L(r.episode?'ev.no_repeats_ep':'ev.no_repeats')}</p>`;
 // frühere Ausstrahlungen aus dem EPG-Archiv
 if(r.past&&r.past.length)$('#reps').insertAdjacentHTML('beforeend',`<details class="past"><summary class="muted">${L(
  r.episode?'ev.past_ep':'ev.past',{n:r.past.length})}</summary>
 <table class="reps">${r.past.map(e=>`<tr><td style="white-space:nowrap"><b>${esc(wday(e.start))} ${new Date(
  e.start*1000).getFullYear()}</b><br><span class="muted">${hm(e.start)}–${hm(e.stop)}</span></td>
  <td>${esc(e.channelName||'')}${e.hd?' <span class="tag">HD</span>':
   ''}<br><a class="evl" onclick="showEvent(${evArgs(e)})">${esc(e.title)}</a>${e.subtitle&&e.subtitle!=e.title?
   ' <span class="muted">– '+esc(e.subtitle.split('\n')[0])+'</span>':''}</td></tr>`).join('')}</table></details>`)}
async function recordRepeat(id,btn){btn.disabled=true;
 try{const r=await api('/api/record',{event:id,config:''});btn.outerHTML=`<span class="tag keep">${L('ev.planned_tag')}</span>`;
  if(r.conflict)msg(L('ev.planned_simple')+' – ⚠ '+conflictText(r)+
   '\n'+r.conflict.titles.join(', '));
  else msg(L('ev.planned_simple'),true)}catch(e){btn.disabled=false;msg(e.message)}}
// Erinnerung per ntfy kurz vor Beginn; Tippen auf die Nachricht öffnet den Sender
let REM=[];
const remLabel=id=>REM.some(r=>r.eventId==id)?'🔕 '+L('ev.remind_off'):'🔔 '+L('ev.remind');
async function loadReminders(){try{REM=(await api('/api/reminders')).reminders}catch(e){warn('reminders',e)}}
async function toggleRemind(id){const on=!REM.some(r=>r.eventId==id);
 try{REM=(await api('/api/remind',{event:id,on})).reminders;const b=$('#rembtn');if(b)b.textContent=remLabel(id);
  msg(on?L('ev.reminded'):L('ev.remind_removed'),true);if(cur=='upcoming')renderUpcoming()}catch(e){msg(e.message)}}
loadReminders();
