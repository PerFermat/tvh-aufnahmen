// Suche über das ganze Programm (alle Tage). Sie startet beim Tippen nach einer kurzen Pause (EPG_DELAY ms),
// Ergebnisse ersetzen die Zeitschrift; Feld leeren oder „Zurück“ zeigt wieder die Zeitschrift.
const EPG_DELAY=500;let EPGQT=null,EPGFULL=store('epgfull')=='1',EPGRSEQ=0;
function epgTyped(v){EPGQ=v;clearTimeout(EPGQT);
 if(!v.trim()){EPGR=null;EPGRSEQ++;fillEpg();epgNow();return}
 if(v.trim().length>=2)EPGQT=setTimeout(()=>epgSearch(EPGFULL),EPG_DELAY)}
function epgBack(){EPGQ='';EPGR=null;EPGRSEQ++;const i=$('#epgq');if(i)i.value='';fillEpg();epgNow();toolsState()}
async function epgSearch(full){const q=EPGQ.trim();if(q.length<2)return msg(L('epg.min2'));
 EPGFULL=!!full;const seq=++EPGRSEQ;
 if(!$('#epgwrap .srch'))$('#epgwrap').innerHTML=`<p class="muted" style="padding:12px">${L('epg.searching')}</p>`;
  // alte Treffer bis zu den neuen stehen lassen
 let r;try{r=await api('/api/epg-search?q='+encodeURIComponent(q)+(full?'&full=1':''))}catch(e){if(seq===EPGRSEQ)msg(e.message);return}
 if(cur!='epg'||seq!==EPGRSEQ)return;EPGR=r;  // inzwischen weitergetippt – veraltetes Ergebnis verwerfen
 $('#epgwrap').innerHTML=`<div class="srch"><div class="bar"><button class="b sec" onclick="epgBack()">‹ ${L('epg.back')}</button>
  <span class="muted">${L('epg.hits',{n:r.events.length,q:esc(q)})}${full?' ('+L('epg.hits_full')+')':''}</span>
</div>
  ${r.events.length?evTable(r.events):`<p class="muted">${L('epg.nothing')}</p>`}</div>`}
// Trefferliste nach Tagen (Programmsuche, Favoriten); ★ = trifft einen Favoriten
// Favoriten-Treffer: Stichwörter als Tooltip, Farbe der Kategorie als --fc (Streifen und Stern)
const favTip=e=>e.fav?` title="★ ${esc(e.fav.join(', '))}"${e.favc?` style="--fc:${esc(e.favc)}"`:''}`:'';
// Knöpfe hinter einem Treffer: Aufnehmen (oder „geplant“), Erinnern, Abspielen solange die Sendung läuft
function evActs(e,noplay){const now=Date.now()/1000,live=!noplay&&e.start<=now&&e.stop>now;
 return `<td class="acts">${live&&e.channelUuid?`<a class="b sm" style="text-decoration:none" href="${playHref(
  e.channelUuid)}" data-play="${e.channelUuid}" title="${L('live.play_tip')}">▶ ${L('common.play')}</a>`:''}
  ${e.planned?`<span class="tag ok">● ${L('ar.preview_planned')}</span>`:
   `<button class="b sm" ${recData(e)} onclick="quickRecord(${e.eventId},this)">${L('ev.record')}</button>`}
  ${e.start>now?`<button class="b sec sm" onclick="quickRemind(${e.eventId},this)">${remLabel(e.eventId)}</button>`:''}</td>`}
const recData=e=>` data-ch="${e.channelUuid||''}" data-s="${e.start}" data-e="${e.stop}"`;
async function quickRecord(id,btn){btn.disabled=true;const ev={channelUuid:btn.dataset.ch,start:+btn.dataset.s,stop:+btn.dataset.e};
 const front=await recAsk(ev.channelUuid,ev.start,ev.stop);if(front===null){btn.disabled=false;return}
 try{const r=await api('/api/record',{event:id,config:'',front});liveRec(ev);btn.outerHTML=btn.dataset.ico?`<span class="tag ok" title="${L(
  'ar.preview_planned')}">●</span>`:`<span class="tag ok">● ${L('ar.preview_planned')}</span>`;
  if(r.conflict)msg(conflictText(r)+'\n'+r.conflict.titles.join(
   ', '));else msg(L('ev.quick_planned'),true)}
 catch(e){btn.disabled=false;msg(e.message)}}
async function quickRemind(id,btn){await toggleRemind(id);if(btn.dataset.ico){btn.textContent=remIco(id);btn.title=remLabel(id)}
 else btn.textContent=remLabel(id)}
// Getroffene Stichwörter sichtbar als Marken (in „Alle in …“ und in der Suche; ein einzelner Favorit liefert keine)
// Staffel/Folge, soweit bekannt (EPG oder Trakt)
const seTag=e=>e.se?` <span class="se">S${String(e.se[0]).padStart(2,'0')} E${String(e.se[1]).padStart(2,'0')}</span>`:
 e.se_unknown?` <span class="se unk" title="${L('fav.season_unknown_tip')}">S?</span>`:'';
const favKw=e=>e.fav?`<span class="favkws">${e.fav.map(t=>`<span class="favkw">${esc(t)}</span>`).join('')}</span>`:'';
// opt.thumbs: kleines Bild vor dem Titel (fester Platz links, Höhe wie die Zeile – nachgeladene Bilder verschieben nichts);
// opt.noch: ohne Sender-Spalte (Programm eines einzelnen Senders); opt.player: unter dem Live-Bild – kein Detailfenster
// (es würde den Player ersetzen) und kein „Abspielen“ (läuft ja schon)
function evTable(events,opt={}){const days={};events.forEach(e=>(days[dkey(e.start)]??=[]).push(e));
 return Object.values(days).map(evs=>`<section class="evday"><h3>${esc(wday(evs[0].start))}</h3><table>${evs.map(e=>`<tr data-s="${e.start}" class="hit${e.fav?
  ' fav':''}"${opt.player?'':` onclick="if(!event.target.closest('.acts'))showEvent(${evArgs(e)})"`}${favTip(e)}>
   <td style="white-space:nowrap;width:110px"><b>${hm(e.start)}</b>–${hm(e.stop)}</td>${opt.noch?'':`<td class="evch">${e.icon?`<img class="evlogo" src="${esc(e.icon)}" alt="" loading="lazy" title="${esc(
    e.channelName||'')}">`:''}<span>${esc(e.channelName||'')}</span></td>`}
   <td${opt.thumbs?` class="evt th"${e.poster_key?` data-pk="${esc(e.poster_key)}"`:''}`:''}>${opt.thumbs&&e.poster?
    evThumb(e.poster):''}<b>${e.planned?'<span class="dot"></span>':''}${e.fav?'<span class="favstar">★</span> ':''}${esc(
    e.title)}</b>${seTag(e)}${favKw(e)}${e.subtitle&&e.subtitle!=e.title?`<div class="muted">${esc(e.subtitle.split('\n')[0])}</div>`:
    ''}${e.description?`<div class="muted ds2">${esc(e.description)}</div>`:''}</td>${evActs(e,opt.player)}</tr>`).join(
    '')}</table></section>`).join('')}
const evThumb=p=>`<img class="evthumb" src="${esc(p.thumb)}" alt="" loading="lazy" onerror="this.remove()">`;
// Noch unbekannte Bilder: nur für Zeilen, die gerade zu sehen sind (± eine Bildschirmhöhe), beim Server nachfragen –
// er sucht sie dann vorrangig; gefundene direkt in die Zeilen setzen (ohne neu zu zeichnen, Scrollstelle bleibt).
// Alle 3 s, solange alive() gilt (Sender gewechselt, Ansicht verlassen → aufhören), höchstens 20 Minuten.
async function evPosters(events,alive,tries=0){if(!alive()||tries>400)return;
 const near=new Set(),h=innerHeight;
 document.querySelectorAll('td.evt[data-pk]').forEach(td=>{if(td.querySelector('.evthumb'))return;const r=td.getBoundingClientRect();
  if(r.height&&r.bottom>-h&&r.top<2*h)near.add(td.dataset.pk)});
 const keys=[...new Set(events.filter(e=>e.poster_pending&&near.has(e.poster_key)).map(e=>e.poster_key))].slice(0,40);
 if(keys.length){let res;try{res=await api('/api/posters',{keys,urgent:true})}catch(e){res=null}
  if(res&&alive()){events.forEach(e=>{const p=res[e.poster_key];if(p===undefined||p==='pending')return;delete e.poster_pending;if(p)e.poster=p});
   document.querySelectorAll('td.evt[data-pk]').forEach(td=>{const p=res[td.dataset.pk];
    if(p&&p!=='pending'&&!td.querySelector('.evthumb'))td.insertAdjacentHTML('afterbegin',evThumb(p))})}}
 if(events.some(e=>e.poster_pending))setTimeout(()=>evPosters(events,alive,tries+1),3000)}
let EPGR=null;
