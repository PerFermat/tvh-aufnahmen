// Reiter „Favoriten“: Stichwörter in frei anlegbaren Kategorien; links die Kategorien zum Aufklappen, rechts die
// Treffer des gewählten Favoriten (Titel bzw. auch Beschreibung, gefiltert wie eine Serienaufnahme)
let FAV=null,FSEL=store('favsel')||'',FCHANS=null;
const FOPEN=new Set((store('favopen')||'').split(',').filter(Boolean));
async function renderFav(){try{FAV=await api('/api/favorites')}catch(e){$('#main').innerHTML='<p class="muted">'+esc(e.message)+'</p>';return}
 if(cur!='fav')return;
 if(FSEL&&!(FSEL.startsWith('cat:')?FAV.cats.some(c=>'cat:'+c.id==FSEL):FAV.items.some(i=>i.id==FSEL)))FSEL='';
 $('#main').innerHTML=`<p class="muted" style="margin-top:0">${L(
  'fav.hint')}</p><div class="favgrid"><div id="favleft"></div><div id="favright"></div></div>`;
 favLeft();favHits()}
function favLeft(){const items=c=>FAV.items.filter(i=>i.cat==c.id).sort((a,b)=>a.term.localeCompare(b.term));
 if(FBULK)FBULK.forEach(id=>{if(!FAV.items.some(i=>i.id==id))FBULK.delete(id)});
 $('#favleft').innerHTML=(FBULK?`<div class="favbulkbar"><b>${L('fav.bulk_n',{n:FBULK.size})}</b>
  <button class="b sec sm" onclick="favBulkPick('all')">${L('fav.bulk_all')}</button><button class="b sec sm"
   onclick="favBulkPick('none')">${L('fav.bulk_none')}</button><button class="b sm" ${FBULK.size?'':'disabled'}
   onclick="favBulkEdit()">${L('common.edit')}</button><button class="b bad sm" ${FBULK.size?'':'disabled'}
   onclick="favBulkDel()">${L('common.delete')}</button><button class="b sec sm" onclick="favBulkMode(false)">${L(
   'fav.bulk_done')}</button></div>`:'')+FAV.cats.map(c=>`<details class="favcat" ${FOPEN.has(c.id)?'open':''} ontoggle="favToggle('${c.id}',this.open)">
  <summary title="${L(items(c).length==1?'fav.cat_tip1':'fav.cat_tip',{n:items(c).length})}"><span class="favdot" style="background:${esc(
   c.color||FAVC)}"></span><b>${esc(c.name)}</b> <span class="muted">(${c.count??0})</span></summary>
  <ul class="favlist">${FBULK?(items(c).length?`<li class="all" onclick="favBulkPick('cat:${c.id}')"><span>☑ ${L(
   'fav.bulk_cat')}</span></li>`:''):items(c).length?`<li class="all${FSEL=='cat:'+c.id?' on':
   ''}" onclick="favPick('cat:${c.id}')"><span>★ ${L('fav.all',{name:esc(c.name)})}</span></li>`:''}${items(c).map(i=>
   `<li class="${i.id==FSEL&&!FBULK?'on':''}${FBULK&&FBULK.has(i.id)?' sel':''}" onclick="${FBULK?`favBulkPick('${i.id}')`:
    `favPick('${i.id}')`}">${FBULK?`<input type="checkbox" tabindex="-1" ${FBULK.has(i.id)?'checked':''}>`:''}<span${i.regex?
   ` class="favrx" title="${L('fav.regex')}"`:''}>${esc(i.term)}</span>${i.notify?' <span title="'+
   L('fav.notify_on')+'">🔔</span>':''}${i.record?' <span title="'+L('fav.record_on')+'">⏺</span>':''}${i.season_from?` <span class="tag se" title="${esc(L('fav.season_tip',{s:i.season_from}))}">${
   L('fav.season_short',{s:i.season_from})}</span>`:''}<span class="muted">${i.count}</span></li>`).join('')}</ul>
  <div class="bar" style="margin:4px 0 0"><button class="b sec sm" onclick="favEdit(null,{cat:'${c.id}'})">＋ ${L('fav.new')}</button>
   <button class="b sec sm" onclick="favCatName('${c.id}')">${L(
    'fav.rename')}</button><button class="b sec sm" onclick="favCatDel('${c.id}')">${L(
    'common.delete')}</button><label class="favcolor" title="${L('fav.color_tip')}">${L('fav.color')}<input type="color"
    value="${esc(c.color||FAVC)}" onchange="favCatColor('${c.id}',this.value)"></label></div></details>`).join('')
  +`<div class="bar" style="margin-top:10px"><button class="b sec" onclick="favCatName()">＋ ${L('fav.cat_new')}</button>${
   FAV.items.length&&!FBULK?`<button class="b sec" onclick="favBulkMode(true)">☑ ${L('fav.bulk')}</button>`:''}</div>
  <div class="bar" style="margin-top:4px">${FAV.items.length?`<a class="b sec sm" style="text-decoration:none"
   href="/api/fav-export" title="${L('fav.export_tip')}">⤓ ${L('fav.export')}</a>`:''}<label class="b sec sm" title="${L(
   'fav.import_tip')}">⤒ ${L('fav.import')}<input type="file" accept=".json,application/json" hidden
   onchange="favImportFile(this)"></label></div>`
  +(FAV.cats.length?'':`<p class="muted">${L('fav.empty')}</p>`)}
function favToggle(id,open){open?FOPEN.add(id):FOPEN.delete(id);store('favopen',[...FOPEN].join(','))}
function favPick(id){FSEL=id;store('favsel',id);favLeft();favHits();if(innerWidth<760)$('#favright').scrollIntoView({behavior:'smooth'})}
async function favHits(){const box=$('#favright');if(!box)return;
 if(!FSEL){box.innerHTML=`<p class="muted">${L(FAV.items.length?'fav.pick':'fav.empty_items')}</p>`;return}
 box.innerHTML=`<p class="muted">${L('common.loading')}</p>`;
 const isCat=FSEL.startsWith('cat:'),sel=FSEL;
 let r;try{r=await api('/api/fav-hits?'+(isCat?'cat='+FSEL.slice(4):'id='+FSEL))}catch(
  e){box.innerHTML='<p class="muted">'+esc(e.message)+'</p>';return}
 if(cur!='fav'||FSEL!=sel)return;const it=r.item;
 if(isCat){box.innerHTML=`<div class="bar"><h3 style="margin:0">★ ${L('fav.all',{name:esc(it.cat.name)})}</h3></div>
  <p class="muted">${L('fav.hits_all',{n:r.events.length,k:FAV.items.filter(i=>
   i.cat==it.cat.id).length})}</p>${r.events.length?evTable(r.events):''}`;return}
 box.innerHTML=`<div class="bar"><h3 style="margin:0">★ ${esc(it.term)}</h3><span class="muted">${favDesc(it)}</span>
  <button class="b sec sm" onclick="favEdit('${it.id}')">${L(
   'common.edit')}</button><button class="b bad sm" onclick="favDel('${it.id}')">${L('common.delete')}</button></div>
  <p class="muted">${L('fav.hits',{n:r.events.length})}</p>${r.events.length?evTable(r.events):''}`}
// Kurzbeschreibung der Filter
// Ausschluss-Begriffe: einzeln hinzufügen, oben als Liste mit ✕ zum Entfernen (gespeichert als Liste) – so stört ein
// Komma in einem regulären Ausdruck nicht
let FEX=[];
const exList=v=>Array.isArray(v)?v.filter(Boolean):(String(v||'').trim()?[String(v).trim()]:[]);
function exHtml(v){FEX=exList(v);return `<div class="wide exbox" title="${L('fav.exclude_tip')}"><span>${L('fav.exclude')}</span>
 <div class="exl" id="exl">${exChips()}</div><div class="exadd"><input id="exin" maxlength="200" placeholder="${L('fav.exclude_ph')}"
 onkeydown="if(event.key=='Enter'){event.preventDefault();exAdd()}"><button type="button" class="b sec" onclick="exAdd()">＋ ${L(
 'fav.exclude_add')}</button></div></div>`}
const exChips=()=>FEX.map((x,i)=>`<span class="exchip">${esc(x)}<button type="button" title="${L('fav.exclude_del')}"
 onclick="exDel(${i})">✕</button></span>`).join('');
function exDirty(){$('#exl').innerHTML=exChips();const g=$('#exl').closest('.favbf');if(g)g.querySelector('.bk').checked=true}
function exAdd(){const i=$('#exin'),v=i.value.trim();if(v&&!FEX.includes(v))FEX.push(v);i.value='';i.focus();exDirty()}
function exDel(i){FEX.splice(i,1);exDirty()}
function favDesc(it){const p=[L(it.fulltext?'fav.scope_full':'fav.scope_title')];
 if(it.tag){const t=TAGS.find(x=>x.uuid==it.tag);p.push(t?t.name:L('fav.list'))}
 if(it.channels&&it.channels.length)p.push(L('fav.n_channels',{n:it.channels.length}));
 if(it.weekdays&&it.weekdays.length&&it.weekdays.length<7)p.push(days(it.weekdays));
 if(it.start||it.start_window)p.push((it.start||'…')+'–'+(it.start_window||'…'));
 if(it.minduration)p.push('≥ '+Math.round(it.minduration/60)+' min');
 if(it.maxduration)p.push('≤ '+Math.round(it.maxduration/60)+' min');
 if(it.season_from)p.push(L('fav.season_tip',{s:it.season_from}));
 if(exList(it.exclude).length)p.push(L('fav.excl_desc',{t:exList(it.exclude).join(', ')}));
 return esc(p.join(' · '))}
// ---------- Kategorien ----------
async function favCatName(id){const c=FAV.cats.find(x=>x.id==id),name=prompt(L(c?'fav.cat_rename':'fav.cat_ask'),c?c.name:'');if(!name)return null;
 try{FAV=await api('/api/fav-cat',{id,name});if(!c)FOPEN.add(FAV.saved),store('favopen',[...FOPEN].join(','));
  if(cur=='fav')favLeft();return FAV.saved}catch(e){msg(e.message);return null}}
const FAVC='#f59e0b';// Standardfarbe (wie im Server)
async function favCatColor(id,color){try{FAV=await api('/api/fav-cat-color',{id,color});renderFav()}catch(e){
 msg(e.message)}}
async function favCatDel(id){const c=FAV.cats.find(x=>x.id==id),n=FAV.items.filter(i=>i.cat==id).length;
 if(!confirm(L('fav.cat_del',{name:c.name})+(n?'\n'+L('fav.cat_del_items',{n}):'')))return;
 try{FAV=await api('/api/fav-cat-delete',{id});renderFav()}catch(e){msg(e.message)}}
// ---------- Favorit bearbeiten ----------
async function favEdit(id,preset){if(!FAV)try{FAV=await api('/api/favorites')}catch(e){return msg(e.message)}
 if(!FCHANS)try{FCHANS=(await api('/api/channels')).channels}catch(e){FCHANS=[]}
 const it=Object.assign({fulltext:true,channels:[],tag:'',weekdays:[1,2,3,4,5,6,7],start:'',start_window:'',minduration:0,maxduration:0,notify:false,record:false,record_dedup:true},
  FAV.items.find(x=>x.id==id)||{},preset||{});
 dialog(`<h2 style="margin:0 90px 12px 0">${id?L('fav.edit'):L(
  'fav.new')}</h2><form class="ed" onsubmit="event.preventDefault();favSave(this,'${id||''}')">
  <label class="wide">${L('fav.term')}<input name="term" required minlength="2" maxlength="200" value="${esc(it.term||
   '')}" placeholder="${L('fav.term_ph')}"></label>
  <label class="chk wide" title="${L('fav.regex_hint')}"><input type="checkbox" name="regex" ${it.regex?'checked':''}> ${L(
   'fav.regex')}</label>
  ${exHtml(it.exclude)}
  <label class="wide">${L(
   'fav.cat')}<select name="cat" onchange="if(this.value=='+')favNewCatInForm(this)">${FAV.cats.map(c=>
   `<option value="${c.id}" ${c.id==it.cat?'selected':''}>${esc(c.name)}</option>`).join('')}<option value="+">＋ ${L(
   'fav.cat_new')} …</option></select></label>
  <div class="wide"><span class="muted">${L('fav.scope')}</span>
   <label class="chk"><input type="radio" name="fulltext" value="0" ${it.fulltext?'':'checked'}> ${L('fav.scope_title')}</label>
   <label class="chk"><input type="radio" name="fulltext" value="1" ${it.fulltext?'checked':''}> ${L('fav.scope_full')}</label></div>
  ${favChanHtml(it)}
  ${favDaysHtml(it)}
  <label>${L('fav.from')}<input type="time" name="start" value="${esc(it.start||'')}"></label>
  <label>${L('fav.to')}<input type="time" name="start_window" value="${esc(it.start_window||'')}"></label>
  <label>${L('fav.mindur')}<input type="number" name="mind" min="0" max="600" value="${Math.round(it.minduration/60)||''}"></label>
  <label>${L('fav.maxdur')}<input type="number" name="maxd" min="0" max="600" value="${Math.round(it.maxduration/60)||''}"></label>
  <label>${L('fav.season')}<input type="number" name="season_from" min="0" max="99" value="${it.season_from||
   ''}" placeholder="${L('fav.season_all')}"></label>
  <div class="wide muted small" id="favse" style="margin:-4px 0 0">${L('fav.season_hint')}</div>
  <label class="chk wide"><input type="checkbox" name="notify" ${it.notify?'checked':''}> 🔔 ${L('fav.notify')}</label>
  <p class="muted small wide" style="margin:0">${L('fav.notify_hint')}</p>
  <div class="wide"><label class="chk"><input type="checkbox" name="record" ${it.record?'checked':''}> ⏺ ${L('fav.record')}</label>
   <label class="chk"><input type="checkbox" name="record_dedup" ${it.record_dedup?'checked':''}> ${L('fav.record_dedup')}</label></div>
  <p class="muted small wide" style="margin:0">${L('fav.record_hint')}</p>
  <div class="wide bar" style="margin:0"><button class="b">${L('common.save')}</button></div></form>`);
 const f=$('#dlg form');['term','regex','fulltext'].forEach(n=>f.querySelectorAll(`[name=${n}]`).forEach(x=>
  x.addEventListener('change',()=>favSeasons(f))));favSeasons(f);
 if(!FAV.cats.length)favNewCatInForm($('#dlg select[name=cat]'))}
// Unter „Nur ab Staffel“: welche Staffeln das Programm gerade zeigt und wie viele es laut Trakt gibt
let FSEQ=0;
async function favSeasons(f){const n=++FSEQ,box=$('#favse');if(!box||f.term.value.trim().length<2)return;
 let r;try{r=await api('/api/fav-seasons',{term:f.term.value,regex:f.regex.checked,fulltext:f.fulltext.value=='1'})}catch(
  e){return}
 if(n!=FSEQ||!$('#favse'))return;
 if(!r.trakt){box.textContent=L('fav.season_no_trakt');return}
 if(!r.series.length){box.textContent=L('fav.season_hint');return}
 box.innerHTML=r.series.map(s=>`<div><b>${esc(s.title)}</b>: ${s.seasons.length?L('fav.season_epg',{s:s.seasons.join(', ')}):
  L('fav.season_epg_none')}${s.unknown?' · '+L('fav.season_unknown',{n:s.unknown}):''}${s.trakt?' · '+L('fav.season_trakt',
  {n:s.trakt.seasons}):s.pending?' · '+L('fav.season_pending'):''}</div>`).join('');
 if(r.series.some(s=>s.pending))setTimeout(()=>{if(n==FSEQ)favSeasons(f)},3000)}
// Formularteile, auch für die Sammelbearbeitung
function favChanHtml(it){const mode=it.channels.length?'sel':it.tag?'tag':'all',own=TAGS.filter(t=>t.own),other=TAGS.filter(
  t=>!t.own);
 return `<label class="wide">${L(
   'common.channel')}<select name="chmode" onchange="this.form.querySelector('.favtag').hidden=this.value!='tag';this.form.querySelector('.favch').hidden=this.value!='sel'">
   <option value="all" ${mode=='all'?'selected':''}>${L('ar.all_channels')}</option><option value="tag" ${mode=='tag'?
    'selected':''}>${L('fav.ch_list')}</option><option value="sel" ${mode=='sel'?'selected':''}>${L('fav.ch_sel')}</option></select></label>
  <label class="wide favtag" ${mode=='tag'?'':'hidden'}>${L('fav.list')}<select name="tag">${own.length?
   `<optgroup label="${L('chn.own_lists')}">${own.map(t=>`<option value="${t.uuid}" ${t.uuid==it.tag?'selected':''}>${esc(
   t.name)}</option>`).join('')}</optgroup>`:''}${other.length?`<optgroup label="${L('chn.tvh_tags')}">${other.map(t=>
   `<option value="${t.uuid}" ${t.uuid==it.tag?'selected':''}>${esc(t.name)}</option>`).join('')}</optgroup>`:''}</select></label>
  <div class="wide favch" ${mode=='sel'?'':'hidden'}><input type="search" placeholder="${L(
   'chn.search')}" oninput="const q=this.value.toLowerCase();this.nextElementSibling.querySelectorAll('label').forEach(l=>l.hidden=!l.textContent.toLowerCase().includes(q))">
   <div class="favchbox">${FCHANS.map(c=>
    `<label class="chk"><input type="checkbox" name="ch" value="${c.uuid}" ${it.channels.includes(c.uuid)?'checked':
    ''}> ${c.number?c.number+' ':''}${esc(c.name)}</label>`).join('')}</div></div>`}
const favDaysHtml=it=>`<div class="wide"><span class="muted">${L('fav.weekdays')}</span> ${[1,2,3,4,5,6,7].map(d=>
   `<label class="chk"><input type="checkbox" name="wd" value="${d}" ${it.weekdays.includes(d)?'checked':''}> ${days([
   d])}</label>`).join('')}</div>`;
async function favNewCatInForm(sel){const id=await favCatName();if(!id){sel.value=FAV.cats[0]?FAV.cats[0].id:'';return}
 sel.innerHTML=FAV.cats.map(c=>`<option value="${c.id}" ${c.id==id?'selected':''}>${esc(c.name)}</option>`).join('')+
  `<option value="+">＋ ${L('fav.cat_new')} …</option>`}
const favChanVal=f=>({channels:f.chmode.value=='sel'?[...f.querySelectorAll('[name=ch]:checked')].map(x=>x.value):[],
 tag:f.chmode.value=='tag'?f.tag.value:''});
const favDaysVal=f=>[...f.querySelectorAll('[name=wd]:checked')].map(x=>+x.value);
async function favSave(f,id){if($('#exin')&&$('#exin').value.trim())exAdd();  // noch nicht hinzugefügt: mitnehmen
 const req={id:id||undefined,cat:f.cat.value,term:f.term.value,regex:f.regex.checked,fulltext:f.fulltext.value=='1',
  exclude:FEX.slice(),
  ...favChanVal(f),weekdays:favDaysVal(f),start:f.start.value,start_window:f.start_window.value,
  minduration:(+f.mind.value||0)*60,maxduration:(+f.maxd.value||0)*60,notify:f.notify.checked,
  record:f.record.checked,record_dedup:f.record_dedup.checked,season_from:+f.season_from.value||0};
 if(req.cat=='+'||!req.cat)return msg(L('fav.cat_missing'));
 try{FAV=await api('/api/fav-item',req);$('#dlg').close();FSEL=FAV.saved;store('favsel',FSEL);FOPEN.add(req.cat);store(
  'favopen',[...FOPEN].join(','));
  const it=FAV.items.find(i=>i.id==FSEL);msg(L('fav.saved',{t:req.term,n:it?it.count:0}),true);if(cur=='fav')renderFav()}catch(e){msg(e.message)}}
async function favDel(id){const it=FAV.items.find(i=>i.id==id);if(!confirm(L('fav.del',{t:it.term})))return;
 try{FAV=await api('/api/fav-item-delete',{id});FSEL='';store('favsel','');renderFav()}catch(e){msg(e.message)}}
// Aus dem Detailfenster einer Sendung: Titel als Stichwort, nur im Titel suchen
function favFromEvent(){if(!EVENT)return;favEdit(null,{term:EVENT.title,fulltext:false})}
// ---------- Sammelbearbeitung ----------
// Auswahlmodus: Favoriten ankreuzen (einzeln, je Kategorie, alle), dann nur die angehakten Felder für alle ändern
let FBULK=null;
function favBulkMode(on){FBULK=on?new Set():null;favLeft()}
function favBulkPick(x){const ids=x=='all'?FAV.items.map(i=>i.id):x=='none'?[]:x.startsWith('cat:')?FAV.items.filter(i=>
  i.cat==x.slice(4)).map(i=>i.id):null;
 if(x=='none')FBULK.clear();else if(ids){const all=ids.every(id=>FBULK.has(id));ids.forEach(id=>all&&x!='all'?
  FBULK.delete(id):FBULK.add(id))}else FBULK.has(x)?FBULK.delete(x):FBULK.add(x);
 favLeft()}
// Gruppen des Formulars: Schlüssel, die zusammen übernommen werden
const FBGROUPS={ch:['channels','tag'],wd:['weekdays'],time:['start','start_window'],dur:['minduration','maxduration'],
 scope:['fulltext'],excl:['exclude'],notify:['notify'],record:['record','record_dedup'],season:['season_from'],cat:['cat']};
async function favBulkEdit(){if(!FCHANS)try{FCHANS=(await api('/api/channels')).channels}catch(e){FCHANS=[]}
 const sel=FAV.items.filter(i=>FBULK.has(i.id));if(!sel.length)return;
 const def={fulltext:true,channels:[],tag:'',weekdays:[1,2,3,4,5,6,7],start:'',start_window:'',minduration:0,maxduration:0,
  notify:false,record:false,record_dedup:true,season_from:0,exclude:'',cat:sel[0].cat},val=(i,k)=>JSON.stringify(i[k]??def[k]);
 const same=g=>FBGROUPS[g].every(k=>sel.every(i=>val(i,k)==val(sel[0],k)));
 const it={};Object.keys(def).forEach(k=>{const g=Object.keys(FBGROUPS).find(g=>FBGROUPS[g].includes(k));
  it[k]=same(g)?(sel[0][k]??def[k]):def[k]});
 const grp=(g,label,body)=>`<fieldset class="favbf wide" data-g="${g}"><legend><label class="chk"><input type="checkbox"
  class="bk" name="bk_${g}"> ${label}</label>${same(g)?'':` <span class="muted small">· ${L('fav.bulk_differs')}</span>`}</legend>
  <div class="ed">${body}</div></fieldset>`;
 dialog(`<h2 style="margin:0 90px 6px 0">${L('fav.bulk_title',{n:sel.length})}</h2><p class="muted small">${L(
  'fav.bulk_hint')}</p><form class="ed" onsubmit="event.preventDefault();favBulkSave(this)"
  onchange="const g=event.target.closest('.favbf');if(g&&!event.target.classList.contains('bk'))g.querySelector('.bk').checked=true">
  ${grp('ch',L('common.channel'),favChanHtml(it))}
  ${grp('wd',L('fav.weekdays').replace(/:$/,''),favDaysHtml(it))}
  ${grp('time',L('fav.from')+' / '+L('fav.to'),`<label>${L('fav.from')}<input type="time" name="start" value="${esc(
   it.start)}"></label><label>${L('fav.to')}<input type="time" name="start_window" value="${esc(it.start_window)}"></label>`)}
  ${grp('dur',L('fav.mindur')+' / '+L('fav.maxdur'),`<label>${L('fav.mindur')}<input type="number" name="mind" min="0"
   max="600" value="${Math.round(it.minduration/60)||''}"></label><label>${L('fav.maxdur')}<input type="number" name="maxd"
   min="0" max="600" value="${Math.round(it.maxduration/60)||''}"></label>`)}
  ${grp('scope',L('fav.scope').replace(/:$/,''),`<div class="wide"><label class="chk"><input type="radio" name="fulltext" value="0"
   ${it.fulltext?'':'checked'}> ${L('fav.scope_title')}</label><label class="chk"><input type="radio" name="fulltext" value="1"
   ${it.fulltext?'checked':''}> ${L('fav.scope_full')}</label></div>`)}
  ${grp('excl',L('fav.exclude'),exHtml(it.exclude))}
  ${grp('notify','🔔 '+L('fav.notify'),`<label class="chk wide"><input type="checkbox" name="notify" ${it.notify?'checked':
   ''}> ${L('fav.bulk_notify_on')}</label>`)}
  ${grp('record','⏺ '+L('fav.record'),`<label class="chk"><input type="checkbox" name="record" ${it.record?'checked':
   ''}> ${L('fav.record')}</label><label class="chk"><input type="checkbox" name="record_dedup" ${it.record_dedup?
   'checked':''}> ${L('fav.record_dedup')}</label>`)}
  ${grp('season',L('fav.season'),`<label>${L('fav.season')}<input type="number" name="season_from" min="0" max="99"
   value="${it.season_from||''}" placeholder="${L('fav.season_all')}"></label>`)}
  ${grp('cat',L('fav.bulk_move'),`<label class="wide">${L('fav.cat')}<select name="cat">${FAV.cats.map(c=>
   `<option value="${c.id}" ${c.id==it.cat?'selected':''}>${esc(c.name)}</option>`).join('')}</select></label>`)}
  <div class="wide bar" style="margin:0"><button class="b">${L('fav.bulk_apply',{n:sel.length})}</button></div></form>`)}
async function favBulkSave(f){if($('#exin')&&$('#exin').value.trim())exAdd();const on=g=>f['bk_'+g].checked,fields={};
 if(on('ch'))Object.assign(fields,favChanVal(f));
 if(on('wd'))fields.weekdays=favDaysVal(f);
 if(on('time'))Object.assign(fields,{start:f.start.value,start_window:f.start_window.value});
 if(on('dur'))Object.assign(fields,{minduration:(+f.mind.value||0)*60,maxduration:(+f.maxd.value||0)*60});
 if(on('scope'))fields.fulltext=f.fulltext.value=='1';
 if(on('excl'))fields.exclude=FEX.slice();
 if(on('notify'))fields.notify=f.notify.checked;
 if(on('record'))Object.assign(fields,{record:f.record.checked,record_dedup:f.record_dedup.checked});
 if(on('season'))fields.season_from=+f.season_from.value||0;
 if(on('cat'))fields.cat=f.cat.value;
 if(!Object.keys(fields).length)return msg(L('fav.bulk_nothing'));
 try{FAV=await api('/api/fav-bulk',{ids:[...FBULK],fields});$('#dlg').close();msg(L('fav.bulk_saved',{n:FAV.changed}),true);
  renderFav()}catch(e){msg(e.message)}}
async function favBulkDel(){const n=FBULK.size;if(!n||!confirm(L('fav.bulk_del',{n})))return;
 try{FAV=await api('/api/fav-bulk-delete',{ids:[...FBULK]});FBULK.clear();renderFav()}catch(e){msg(e.message)}}
// ---------- Export/Import ----------
// Datei lesen, Inhalt zeigen, dann ergänzen oder ersetzen
let FIMP=null;
async function favImportFile(inp){const f=inp.files[0];inp.value='';if(!f)return;
 try{FIMP=JSON.parse(await f.text())}catch(e){return msg(L('fav.import_bad'))}
 if(!FIMP||FIMP.kind!='tvh-aufnahmen-favorites'||!Array.isArray(FIMP.items))return msg(L('fav.import_bad'));
 dialog(`<h2 style="margin:0 90px 8px 0">${L('fav.import')}</h2><p>${L('fav.import_info',{f:esc(f.name),c:(FIMP.cats||[]).length,
  n:FIMP.items.length,d:esc(FIMP.created||'?')})}</p><p class="muted small">${L('fav.import_hint')}</p>
  <div class="bar"><button class="b" onclick="favImport('merge')">${L('fav.import_merge')}</button><button class="b bad"
   onclick="favImport('replace')">${L('fav.import_replace')}</button></div>`)}
async function favImport(mode){if(mode=='replace'&&!confirm(L('fav.import_replace_q',{n:FAV.items.length})))return;
 try{FAV=await api('/api/fav-import',{data:FIMP,mode});$('#dlg').close();FIMP=null;
  msg(L('fav.import_done',{n:FAV.added,s:FAV.skipped})+(FAV.lost?' '+L('fav.import_lost',{n:FAV.lost}):''),true);
  renderFav()}catch(e){msg(e.message)}}
