// Reiter „Programm“: Fernsehzeitschrift für einen ganzen Tag – Sender als Spalten, sechs Zeilen zu je 4 Stunden.
// In einer Zeile stehen alle Sendungen, die in diesem Zeitraum beginnen; die Schnellauswahl springt nur dorthin.
let EPG=null,EPGS=0,EPGQ='',EPGSEQ=0,EPGPT=null;  // EPGPT: Sprungziel, das noch aussteht
const BLOCKS=[0,4,8,12,16,20],CELLMAX=10,EPGX=new Set();  // EPGX: aufgeklappte Zellen
const dkey=t=>{const d=new Date(t*1000);return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())};
const wday=t=>new Date(t*1000).toLocaleDateString(LOCALE,{weekday:'long',day:'numeric',month:'long'});
const blockOf=t=>Math.floor(new Date(t*1000).getHours()/4)*4;
async function renderEpg(start,jump){
 if(start!==undefined)EPGS=start;
 const now=Date.now()/1000,fresh=!$('#epgwrap');
 // Sprungziel: angegeben; „Jetzt“ → aktueller Block; Reiter neu geöffnet → aktueller Block (heute) bzw. Tagesanfang
 EPGPT=jump??(start!==undefined?(start?0:blockOf(now)):fresh?(EPGS&&dkey(EPGS)!=dkey(now)?0:blockOf(now)):EPGPT);
 const seq=++EPGSEQ;let day;
 if(fresh)$('#main').innerHTML=`<div id="epgbar" class="epgbar"></div><div id="epgwrap" class="epgwrap"><p class="muted">${L('epg.loading')}</p></div>`;
 try{day=await api('/api/epg'+(EPGS?'?start='+EPGS:''))}catch(e){if(seq===EPGSEQ)$('#epgwrap').innerHTML='<p class="muted">'+esc(e.message)+'</p>';return}
 if(seq!==EPGSEQ||cur!='epg')return;  // inzwischen neuer angefordert oder Reiter gewechselt – verwerfen
 EPG=day;EPGS=EPG.start;const target=EPGPT;EPGPT=null;
 // Zeile 1 immer sichtbar und kompakt (bei genug Breite oben im Kopf); Zeile 2 (Filter, Suche) über 🔍 aufklappbar
 $('#hdrslot').innerHTML='';
 $('#epgbar').innerHTML=`<div class="epgnav"><button class="b sec sq" onclick="renderEpg(EPG.prev,0)" title="${L('epg.prev_day')}">‹</button>
 <input type="date" value="${dkey(EPG.start)}" onchange="epgDay(this.value)" title="${esc(wday(EPG.start))}">
 <button class="b sec sq" onclick="renderEpg(EPG.next,0)" title="${L('epg.next_day')}">›</button>
 <span class="seg blocks">${BLOCKS.map(h=>`<button id="jb${h}" onclick="epgJump(${h})" title="${L('epg.block',{a:h,b:h+4})}">${h}<span class="to">–${h+4}</span></button>`).join('')}</span>
 <button class="b sec" onclick="renderEpg(0)">${L('epg.now')}</button></div>
 <div class="bar tools" style="margin:8px 0 0">${listSel('fillEpg()')}
 <input type="search" id="epgq" placeholder="${L('epg.search')}" value="${esc(EPGQ)}" oninput="epgTyped(this.value)" onkeydown="if(event.key=='Enter'){clearTimeout(EPGQT);epgSearch(EPGFULL)}" style="flex:1;min-width:160px">
 <label class="chk" title="${L('epg.full_tip')}"><input type="checkbox" ${EPGFULL?'checked':''} onchange="EPGFULL=this.checked;store('epgfull',EPGFULL?'1':'');if(EPGQ.trim().length>=2)epgSearch(EPGFULL)"> ${L('epg.full')}</label></div>`;
 const keep=$('#epgwrap').scrollTop,keepX=$('#epgwrap').scrollLeft;fillEpg();
 placeEpgNav();toolsState();
 if(target!==null)epgJump(target);else{$('#epgwrap').scrollTop=keep;epgMark()}
 $('#epgwrap').scrollLeft=keepX;
 if(EPG.posters_pending)setTimeout(()=>epgPosters(EPG),4000)}
// Bilder werden auf dem Server im Hintergrund gesucht – hier nachfragen und eintragen, sobald sie da sind
async function epgPosters(day,tries=0){if(day!==EPG||cur!='epg'||tries>60)return;
 const open=EPG.events.filter(e=>e.poster_pending),keys=[...new Set(open.map(e=>e.poster_key))];if(!keys.length)return;
 let res;try{res=await api('/api/posters',{keys})}catch(e){return}
 if(day!==EPG)return;let found=false;
 open.forEach(e=>{const p=res[e.poster_key];if(p==='pending')return;delete e.poster_pending;if(p){e.poster=p;found=true}});
 if(found&&cur=='epg'){const w=$('#epgwrap'),y=w.scrollTop,x=w.scrollLeft;fillEpg();w.scrollTop=y;w.scrollLeft=x;epgMark()}
 if(EPG.events.some(e=>e.poster_pending))setTimeout(()=>epgPosters(day,tries+1),5000)}
// Die Zeitschrift bekommt die ganze restliche Bildschirmhöhe (eigener Scrollbereich mit festem Kopf)
function sizeEpg(){const w=$('#epgwrap');if(!w||cur!='epg')return;
 w.style.maxHeight=Math.max(260,innerHeight-(w.getBoundingClientRect().top+scrollY)-14)+'px'}
// Tag, Blöcke und „Jetzt“ in den Kopf, wenn das Fenster breit genug ist – spart eine Zeile
const WIDE=matchMedia('(min-width:980px)');
function placeEpgNav(){const nav=document.querySelector('.epgnav'),slot=$('#hdrslot');if(!nav||!slot)return;
 if(cur=='epg'&&WIDE.matches){if(nav.parentNode!==slot)slot.appendChild(nav)}
 else if(nav.parentNode===slot)$('#epgbar')?.prepend(nav);
 sizeEpg()}
addEventListener('resize',()=>placeEpgNav());
function epgDay(v){if(!v)return;const [y,m,d]=v.split('-').map(Number);renderEpg(new Date(y,m-1,d,12).getTime()/1000,0)}
// Oberkante eines Blocks: auf dem Handy die Blockzeile darüber, sonst die Zeile selbst
const blkTop=h=>{const b=$('#bb'+h);return b&&b.offsetHeight?b.offsetTop:$('#blk'+h).offsetTop};
function epgJump(h){const w=$('#epgwrap'),r=$('#blk'+h);if(!r)return;
 w.scrollTop=blkTop(h)-w.querySelector('thead').offsetHeight;w.scrollIntoView({block:'nearest'});epgMark()}
function epgMark(){const w=$('#epgwrap'),th=w&&w.querySelector('thead');if(!th)return;  // sichtbaren Block in der Schnellauswahl markieren
 const top=w.scrollTop+th.offsetHeight+5,h=BLOCKS.filter(b=>blkTop(b)<=top).pop()??0;
 BLOCKS.forEach(b=>$('#jb'+b)&&($('#jb'+b).className=b==h?'on':''));
 // Handy: Die Blockleisten sind durchsichtig – oben angeheftet soll nur die des aktuellen Blocks zu sehen sein
 BLOCKS.forEach(b=>{const bb=$('#bb'+b);if(bb)bb.classList.toggle('gone',b<h)})}
// Höhe der Senderzeile als CSS-Variable: darunter bleiben Uhrzeit (breit) bzw. Blockzeile (Handy) stehen
function epgHead(){const t=$('#epgwrap thead');if(t)$('#epgwrap').style.setProperty('--eh',t.offsetHeight+'px')}
window.addEventListener('resize',()=>{if(cur=='epg')epgHead()});
function epgMore(k){EPGX.add(k);const w=$('#epgwrap'),y=w.scrollTop,x=w.scrollLeft;fillEpg();w.scrollTop=y;w.scrollLeft=x}
// Zellen füllen: Erst ohne Beschreibung zeichnen und messen. Die vollste Zelle der Zeile (mindestens ROW_MIN px)
// bestimmt die Höhe. Innerhalb der Zelle steht jede Sendung möglichst an der Stelle ihrer Uhrzeit (die Zeile ist
// eine Zeitachse über 4 Stunden) – so stehen gleichzeitige Sendungen verschiedener Sender nebeneinander.
// Den freien Platz bis zur nächsten Sendung bekommt die Beschreibung (lange Sendungen also mehr), bei viel Platz ein Bild –
// ohne Beschreibung das Bild allein, sobald es hineinpasst.
let EPGSEAM=null;
const ROW_MIN=300,LINE_PX=16,IMG_PX=110,MIN_DESC=2,MAX_DESC=40,EV_GAP=7;
const blockAt=h=>{const d=new Date(EPGS*1000);d.setHours(h,0,0,0);return d.getTime()/1000};
// Über eine Blockgrenze: Der Kasten der Sendung reicht bis zur Unterkante ihrer Zeile (spill) und geht in der
// nächsten Zeile ohne Text weiter (cont='blank') – beide Teile wirken wie ein Kasten. Nur am Tagesanfang, wo
// der erste Teil auf einer anderen Seite steht, kommt der Titel als Fortsetzung (cont='title').
function evHtml(e,cont,spill){const a=`data-s="${e.start}" data-e="${e.stop}" data-id="${e.eventId}" onclick="showEvent(${e.eventId})"`;
 if(cont=='blank')return `<div class="ev cont blank${spill?' spill':''}" ${a} title="${esc(e.title)} · ${hm(e.start)}–${hm(e.stop)}"></div>`;
 if(cont)return `<div class="ev cont${e.planned?' pl':''}${e.fav?' fav':''}${spill?' spill':''}" ${a}${favTip(e)}>
  <b>${esc(e.title)}</b><div class="muted tt">${hm(e.start)}–${hm(e.stop)} · ${L('epg.cont')}</div>
  ${e.subtitle&&e.subtitle!=e.title?`<div class="st">${esc(e.subtitle)}</div>`:''}</div>`;
 return `<div class="ev${e.planned?' pl':''}${e.fav?' fav':''}${spill?' spill':''}" ${a}${favTip(e)}>
  ${e.poster?`<img class="poster" src="${esc(e.poster.thumb)}" alt="" loading="lazy" hidden onerror="this.remove()" onload="clearTimeout(EPGSEAM);EPGSEAM=setTimeout(epgSeams,200)">`:''}
  <b>${esc(e.title)}</b><div class="muted tt">${hm(e.start)}–${hm(e.stop)}${e.hd?' · HD':''}</div>
  ${e.subtitle&&e.subtitle!=e.title?`<div class="st">${esc(e.subtitle)}</div>`:''}${e.description?`<div class="ds" hidden>${esc(e.description)}</div>`:''}</div>`}
function layoutEpg(){
 // In Phasen über alle Zellen: erst messen, dann ändern, dann wieder messen … – abwechselnd je Zelle müsste der
 // Browser bei jeder Messung die ganze (große) Tabelle neu berechnen (bei 100 Sendern über 20 Sekunden).
 const work=[];
 // A. messen: Grundhöhen, Zeitachse je Zelle, Höhen der Sendungen (noch ohne Beschreibung)
 for(const tr of document.querySelectorAll('table.epg tbody tr[id^="blk"]')){
  const h=+tr.id.slice(3),B=blockAt(h),E=blockAt(h+4);
  const cells=[...tr.querySelectorAll('td > .cell')],base=cells.map(c=>c.offsetHeight);
  const H=Math.max(ROW_MIN,...base);
  cells.forEach((c,i)=>{const evs=[...c.querySelectorAll(':scope > .ev')];if(!evs.length)return;
   const first=c.querySelector(':scope > .more.first'),more=c.querySelector(':scope > .more:not(.first)');
   const top0=first?first.offsetHeight+EV_GAP:0,bottom=H-(more?more.offsetHeight+EV_GAP:0);
   const y=t=>top0+(Math.min(Math.max(t,B),E)-B)/(E-B)*(bottom-top0);  // Uhrzeit → Höhe in der Zelle
   work.push({c,evs,y,bottom,H,base:base[i],hs:evs.map(ev=>ev.offsetHeight)})})}
 // B. ändern – Beschreibungen: Platz bis zur Uhrzeit der nächsten Sendung, zusammen höchstens der freie Platz der Zelle
 for(const w of work){const {evs,y,bottom}=w;
  const free=evs.map((ev,j)=>Math.max(0,(j+1<evs.length?y(+evs[j+1].dataset.s):bottom)-y(+ev.dataset.s)-w.hs[j]-EV_GAP));
  const sum=free.reduce((a,b)=>a+b,0),k=sum>0?Math.min(1,(w.H-w.base)/sum):0;
  evs.forEach((ev,j)=>{const d=ev.querySelector('.ds'),img=ev.querySelector('.poster');
   // ohne Beschreibung: das Bild allein, wenn sein Platz bis zur nächsten Sendung reicht (die Zeile wächst nicht)
   if(!d){if(img&&free[j]*k>=IMG_PX)img.hidden=false;return}
   let n=Math.min(MAX_DESC,Math.floor(free[j]*k/LINE_PX));
   if(img&&n*LINE_PX>=IMG_PX+4*LINE_PX){img.hidden=false;n-=Math.ceil(IMG_PX/LINE_PX)}
   if(n>=MIN_DESC){d.hidden=false;d.style.webkitLineClamp=n}})}
 // C. messen: Lage der Sendungen in der Zelle, Innen- und Außenabstände
 for(const w of work){const ct=w.c.getBoundingClientRect().top;
  w.tops=w.evs.map(ev=>ev.getBoundingClientRect().top-ct);w.lastBottom=w.evs[w.evs.length-1].getBoundingClientRect().bottom-ct;
  w.pb=w.evs.map(ev=>parseFloat(getComputedStyle(ev).paddingBottom));w.mt=parseFloat(getComputedStyle(w.evs[0]).marginTop)}
 // D. ändern – verschieben: jede Sendung nach unten bis zu ihrer Uhrzeit, aber nie über das Zellenende hinaus.
 // Der Abstand gehört zur Sendung davor (deren Kasten wird länger, Hover und „Jetzt“ decken ihn mit ab). Läuft eine
 // Sendung aus dem Block davor herein, steht sie oben und bekommt ihn ebenso; sonst bleibt vor der ersten Platz frei.
 for(const w of work){const {evs,y,bottom,tops}=w,n=evs.length,room=bottom-w.lastBottom;if(room<=1)continue;
  const S=[];evs.forEach((ev,j)=>S[j]=Math.max(j?S[j-1]:0,y(+ev.dataset.s)-tops[j]));
  for(let j=n-1;j>=0;j--)S[j]=Math.max(0,Math.min(S[j],room,j+1<n?S[j+1]:room));
  const pb=[...w.pb];let moved=0;
  evs.forEach((ev,j)=>{const dlt=S[j]-(j?S[j-1]:0);if(dlt<1)return;moved+=dlt;
   if(j){pb[j-1]+=dlt;evs[j-1].style.paddingBottom=pb[j-1]+'px'}else ev.style.marginTop=w.mt+dlt+'px'});
  // die letzte Sendung bis zu ihrem Ende ziehen (höchstens bis zum Zellenende)
  const want=Math.min(y(+evs[n-1].dataset.e),bottom),lb=w.lastBottom+moved;
  if(want-lb>=1)evs[n-1].style.paddingBottom=pb[n-1]+want-lb+'px'}
 epgSeams();epgFlow();setTimeout(epgSeams,400)}
// Nahtstellen über die Blockgrenze: genau bis zur Unterkante der Tabellenzelle bzw. ab deren Oberkante (über die
// Trennlinie) – per Innenabstand verlängert und per negativem Außenabstand ausgeglichen, die Zelle bleibt gleich hoch.
// Wiederholbar (z. B. nachdem Bilder geladen sind und eine Zeile sich noch ändert).
function epgSeams(){
 // erst alles messen, dann alles ändern – abwechselnd würde jede Messung die ganze Tabelle neu berechnen lassen
 const spills=[...document.querySelectorAll('table.epg .ev.spill')],blanks=[...document.querySelectorAll('table.epg .ev.cont.blank')];
 const m=[...blanks.map(ev=>[ev,ev.getBoundingClientRect().top-ev.closest('td').getBoundingClientRect().top,'paddingTop','marginTop']),
  ...spills.map(ev=>[ev,ev.closest('td').getBoundingClientRect().bottom-ev.getBoundingClientRect().bottom,'paddingBottom','marginBottom'])]
  .filter(x=>Math.abs(x[1])>=.5).map(([ev,d,pad,mar])=>{const cs=getComputedStyle(ev);return [ev,d,pad,mar,parseFloat(cs[pad]),parseFloat(cs[mar]),ev.offsetHeight]});
 for(const [ev,d0,pad,mar,p,mg,h] of m){
  if(ev.dataset.fixed){ev.style.height=h+d0+'px';ev.style[mar]=mg-d0+'px'}  // feste Höhe (siehe epgFlow): Höhe statt Innenabstand
  else{const d=Math.max(d0,-p);ev.style[pad]=p+d+'px';ev.style[mar]=mg-d+'px'}}
 if(m.length&&document.querySelector('table.epg .ev[data-fixed]'))epgFlow()}
// Text und Bild laufen über die Blockgrenze, als gäbe es sie nicht: Der erste Teil zeigt alles (Beschreibung bis
// MAX_DESC Zeilen, Bild), abgeschnitten an der Zeilenkante; die Teile in den folgenden Zeilen zeigen denselben
// Inhalt, um die schon sichtbare Höhe nach oben verschoben. Alle Teile behalten ihre Höhe aus dem Layout.
function epgFlow(){
 const groups=[...document.querySelectorAll('table.epg .ev.spill:not(.cont)')].map(sp=>[sp,[...document.querySelectorAll(`table.epg .ev.cont.blank[data-id="${sp.dataset.id}"]`)]]).filter(g=>g[1].length);
 // 1. messen: Höhen und obere Innenabstände
 const all=groups.flatMap(([sp,parts])=>[sp,...parts]);
 const H=new Map(all.map(ev=>[ev,ev.offsetHeight])),PT=new Map(all.map(ev=>[ev,parseFloat(getComputedStyle(ev).paddingTop)]));
 // 2. ändern: Höhen festschreiben, ersten Teil aufklappen, Folgeteile mit verschobener Kopie füllen
 for(const ev of all)if(!ev.dataset.fixed){ev.style.boxSizing='border-box';ev.style.height=H.get(ev)+'px';ev.dataset.fixed=1}
 for(const [sp,parts] of groups){
  if(!sp.dataset.open){const d=sp.querySelector('.ds'),img=sp.querySelector('.poster');
   if(d){d.hidden=false;d.style.webkitLineClamp=MAX_DESC}if(img)img.hidden=false;sp.dataset.open=1}
  // Kopie ohne onload – sonst stieße jedes geladene Bild der Kopie diese Funktion erneut an (Endlosschleife)
  const inner=sp.innerHTML.replace(/ onload="[^"]*"/g,'');
  let seen=H.get(sp)-PT.get(sp);
  for(const b of parts){const off=Math.round(seen+PT.get(b));
   if(b.dataset.off!=off){b.innerHTML=`<div class="flow" style="margin-top:${-off}px">${inner}</div>`;b.dataset.off=off}
   seen+=H.get(b)}}}
// Volle Zelle: CELLMAX Sendungen zeigen, aber die laufende muss dabei sein – davor liegende
// verschwinden dann oben unter „+ n frühere“, spätere wie bisher unten unter „+ n weitere“.
function cellCut(all,k){if(EPGX.has(k)||all.length<=CELLMAX)return 0;const now=Date.now()/1000,i=all.findIndex(e=>e.start<=now&&now<e.stop);
 return i<CELLMAX?0:Math.min(i,all.length-CELLMAX)}
function fillEpg(){if(EPGQ.trim().length>=2)return epgSearch(EPGFULL);  // Suchtext da: Ergebnisliste statt Zeitschrift
 const chans=chFilter(EPG.channels).filter(c=>c.epg);
 const evs=EPG.events,cell={};evs.forEach(e=>{(cell[blockOf(e.start)+'|'+e.channelUuid]??=[]).push(e)});EPGCELLS=cell;
 // Fortsetzungen: was vor Blockbeginn anfängt und danach noch läuft, steht oben im nächsten Block (Block 0 aus dem Vortag)
 const cont={},all=[...(EPG.carry||[]),...evs];
 for(const h of BLOCKS){const B=blockAt(h);for(const e of all)if(e.start<B&&e.stop>B)cont[h+'|'+e.channelUuid]??=e}
 if(!chans.length||!evs.length){$('#epgwrap').innerHTML=`<p class="muted">${L('epg.empty')}</p>`;return}
 const rows=BLOCKS.map(h=>{
  const cells=chans.map(c=>{const k=EPGS+'|'+h+'|'+c.uuid,all=cell[h+'|'+c.uuid]||[];const from=cellCut(all,k);return {k,all,from,cont:from?null:cont[h+'|'+c.uuid],list:EPGX.has(k)?all:all.slice(from,from+CELLMAX)}});
  return `<tr class="blkbar" id="bb${h}"><th colspan="${chans.length+1}"><div><span>${L('epg.block',{a:h,b:h+4})}</span></div></th></tr><tr id="blk${h}"><th class="tm"><div>${h}–${h+4}<br><span class="muted">${L('epg.oclock')}</span></div></th>${cells.map(x=>{const after=x.all.length-x.from-x.list.length;return `<td><div class="cell">${x.from?`<button class="b sec more first" onclick="epgMore('${x.k}')">+ ${L('epg.earlier',{n:x.from})}</button>`:''}${x.cont?evHtml(x.cont,h?'blank':'title',h<20&&!x.list.length&&x.cont.stop>blockAt(h+4)):''}${x.list.map((e,i)=>evHtml(e,false,h<20&&!after&&i==x.list.length-1&&e.stop>blockAt(h+4))).join('')}${after>0?`<button class="b sec more" onclick="epgMore('${x.k}')">+ ${L('epg.more',{n:after})}</button>`:''}</div></td>`}).join('')}</tr>`});
 $('#epgwrap').innerHTML=`<table class="epg"><thead><tr><th class="tm"></th>${chans.map(c=>`<th><div class="chh">${c.number?`<span class="chnr">${c.number}</span>`:''}${c.icon?`<img src="${c.icon}" alt="" loading="lazy">`:''}</div><div>${esc(c.name)}</div></th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table>`;
 epgHead();EPGCUT=cutSig();epgNow();layoutEpg();$('#epgwrap').onscroll=epgMark;epgMark()}
// Fingerabdruck aller Ausschnitte – ändert er sich (die laufende Sendung ist aus dem Ausschnitt gewandert), neu zeichnen
let EPGCUT='',EPGCELLS={};
const cutSig=()=>Object.entries(EPGCELLS).map(([k,a])=>cellCut(a,EPGS+'|'+k)).join(',');
// Laufende Sendung je Sender hervorheben, mit Fortschritt; jede Minute aktualisiert.
// Nur Rahmen, Hintergrund und eine eingeblendete Leiste – die Zellenhöhen bleiben dadurch gleich.
function epgNow(){const now=Date.now()/1000;
 document.querySelectorAll('table.epg .ev').forEach(el=>{const s=+el.dataset.s,e=+el.dataset.e,on=s<=now&&now<e;
  el.classList.toggle('now',on);el.classList.toggle('past',e<=now);if(on)el.style.setProperty('--p',((now-s)/(e-s)*100).toFixed(1)+'%');else el.style.removeProperty('--p')})}
setInterval(()=>{if(cur!='epg'||!$('table.epg'))return;
 if(cutSig()!==EPGCUT){const w=$('#epgwrap'),y=w.scrollTop,x=w.scrollLeft;fillEpg();w.scrollTop=y;w.scrollLeft=x}else epgNow()},60000);
async function showEvent(id){let e;try{e=await api('/api/epg/event?id='+id)}catch(err){return msg(err.message)}
 const d=e.dvr;
 const schema=await formSchema('dvrautorec'),cfg=(schema.props.find(p=>p.id=='config_name')||{enum:[]}).enum;
 const flags=['hd','widescreen','subtitled','audiodesc','deafsigned','new','repeat'].filter(k=>e[k]).map(k=>({hd:'HD',widescreen:'16:9',subtitled:L('ev.subtitled'),audiodesc:L('ev.audiodesc'),deafsigned:L('ev.signed'),new:L('ev.new'),repeat:L('ev.repeat')})[k]);
 const extra=[[L('ev.episode'),e.episodeOnscreen],[L('ev.season'),e.seasonNumber?`S${e.seasonNumber} E${e.episodeNumber||'?'}`:''],[L('ev.year'),e.copyright_year],[L('ev.age'),e.ageRating],[L('ev.rating'),e.starRating],[L('ev.category'),(e.category||[]).join(', ')],[L('ev.keywords'),(e.keyword||[]).join(', ')],[L('ev.first_aired'),e.first_aired?fmt(e.first_aired):'']].filter(x=>x[1]);
 const wdv=(new Date(e.start*1000).getDay()+6)%7+1;
 EVENT=e;if(e.poster_pending)setTimeout(()=>eventPoster(e),1500);dialog(`<h2 style="margin:0 40px 4px 0">${esc(e.title)}</h2>${e.subtitle?`<div class="muted">${esc(e.subtitle)}</div>`:''}
 <p><b>${esc(e.channelName)}</b> · ${esc(wday(e.start))}, ${hm(e.start)}–${hm(e.stop)} (${Math.round((e.stop-e.start)/60)} min)${flags.length?' · '+flags.join(' · '):''}</p>
 ${e.image?`<img src="${esc(e.image)}" alt="" style="max-width:100%;max-height:220px;border-radius:6px">`:''}
 <div id="evposter">${e.poster?posterFig(e.poster):e.poster_pending?`<figure class="wp muted" style="font-size:12px">${L('ev.searching_image')}</figure>`:''}</div>
 ${e.summary&&e.summary!=e.description?`<p><i>${esc(e.summary)}</i></p>`:''}<p style="white-space:pre-line">${esc(e.description||L('rec.no_desc'))}</p>
 ${extra.length?`<table>${extra.map(x=>`<tr><td class="muted">${x[0]}</td><td>${esc(x[1])}</td></tr>`).join('')}</table>`:''}
 ${d?`<p class="tag">${d.enabled===false?L('ev.skipped'):d.sched_status=='recording'?L('up.recording_now'):L('ev.planned')}</p>`:''}
 ${e.stop<=Date.now()/1000?`<p class="muted" style="margin-top:14px">${e.archived?L('ev.over_archived'):L('ev.over')}</p>`:`<div class="bar" style="margin-top:14px">${d?'':`<select id="evcfg">${cfg.map(o=>`<option value="${esc(o.key)}">${esc(o.val)}</option>`).join('')}</select>`}
  ${e.start<=Date.now()/1000&&e.channelUuid?`<a class="b" style="text-decoration:none" href="${playHref(e.channelUuid)}" data-play="${e.channelUuid}" title="${L('live.play_tip')}">▶ ${L('common.play')}</a>
  <button class="b sec" data-ch="${e.channelUuid}" data-n="${esc(e.channelName||'')}" onclick="openTeletext(this.dataset.ch,this.dataset.n)">${L('common.teletext')}</button>`:''}
  ${!d?`<button class="b" onclick="recordEvent(${e.eventId})">${L('ev.record')}</button>`
   :d.enabled===false?`<button class="b" onclick="evEnable()">${L('up.reenable')}</button>`
   :`<button class="b sec" onclick="editUpcoming(EVENT.dvr.uuid,EVENT.title)">${L('common.edit')}</button><button class="b bad" onclick="evCancel()">${d.sched_status=='recording'?L('up.stop'):d.autorec?L('up.skip'):L('common.delete')}</button>`}
  ${e.start>Date.now()/1000?`<button class="b sec" id="rembtn" onclick="toggleRemind(${e.eventId})">${remLabel(e.eventId)}</button>`:''}
  <button class="b sec" onclick="$('#serform').hidden=!$('#serform').hidden">${L('ev.series')} …</button></div>`}
 ${e.start<=Date.now()/1000?`<div class="bar" style="margin-top:10px"><button class="b sec" onclick="findRepeats(${e.eventId},this)">🔁 ${L('ev.find_repeats')}</button></div><div id="reps"></div>`:''}
 <div class="bar" style="margin-top:8px"><button class="b sec" onclick="favFromEvent()">☆ ${L('fav.add')}</button>
  <a class="b sec" style="text-decoration:none" href="https://www.themoviedb.org/search?query=${encodeURIComponent(e.title)}" target="_blank" rel="noopener" title="${L('fav.tmdb_tip')}">TMDB ↗</a></div>
 <form id="serform" hidden onsubmit="event.preventDefault();saveSeries(this)"><h3>${L('ev.series')}</h3>
  ${idnodeForm(schema,{name:e.title,title:'^'+e.title.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+'$',channel:e.channelUuid,weekdays:[wdv]})}
  <div class="bar" style="margin-top:12px"><button class="b">${L('ev.series_create')}</button>${previewBtn}</div><div class="arprev"></div></form>`)}
let EVENT=null;
const posterFig=p=>`<figure class="wp"><a href="${esc(p.page)}" target="_blank" rel="noopener"><img src="${esc(p.thumb)}" alt="" onerror="this.closest('figure').remove()"></a><figcaption class="muted">${L('ev.image')}: <a href="${esc(p.page)}" target="_blank" rel="noopener">${esc(p.caption)}${p.kind?' – '+L('ev.kind_'+p.kind):''}</a> (${p.src=='tvmaze'?'TVmaze':p.src=='trakt'?'Trakt':p.src=='wikidata'||String(p.thumb).includes('Special:FilePath')?'Wikidata':'Wikipedia'})</figcaption></figure>`;
// Bild für die geöffnete Sendung: Der Server sucht es vorrangig, hier nachfragen, bis es da ist (max. 1 Minute)
async function eventPoster(e,tries=0){if(EVENT!==e||!$('#dlg').open)return;
 let res;try{res=await api('/api/posters',{keys:[e.poster_key],urgent:true})}catch(err){return}
 const p=res[e.poster_key],box=$('#evposter');if(EVENT!==e||!box)return;
 if(p==='pending'){if(tries<30)setTimeout(()=>eventPoster(e,tries+1),2000);else box.innerHTML='';return}
 box.innerHTML=p?posterFig(p):''}
// Geplante Aufnahme aus dem Detailfenster löschen, überspringen (Serie) oder stoppen – wie im Reiter „Geplant“
async function evCancel(){const e=EVENT,d=e.dvr;
 const q=d.sched_status=='recording'?L('up.confirm_stop',{t:e.title})
  :L(d.autorec?'up.confirm_skip':'up.confirm_delete',{t:e.title,day:wday(e.start),time:hm(e.start)});
 if(!confirm(q))return;try{await api('/api/upcoming-cancel',{uuid:d.uuid});$('#dlg').close();msg(L('up.done',{t:e.title}),true);if(cur=='epg')renderEpg()}catch(err){msg(err.message)}}
async function evEnable(){const e=EVENT;
 try{await api('/api/upcoming-enable',{uuid:e.dvr.uuid});$('#dlg').close();msg(L('up.done',{t:e.title}),true);if(cur=='epg')renderEpg()}catch(err){msg(err.message)}}
async function recordEvent(id){try{const r=await api('/api/record',{event:id,config:$('#evcfg').value});$('#dlg').close();
 if(r.conflict)msg(L('up.planned',{t:EVENT.title})+'\n\n⚠ '+L('up.conflict_msg',{n:r.conflict.titles.length-1,tuners:r.tuners})+'\n'+r.conflict.titles.join(', '));
 else msg(L('up.planned',{t:EVENT.title}),true);if(cur=='epg')renderEpg()}catch(e){msg(e.message)}}
async function saveSeries(form){const schema=await formSchema('dvrautorec'),conf=readIdnodeForm(form,schema);
 try{await api('/api/autorec-save',conf);$('#dlg').close();msg(L('ev.series_created',{t:conf.name||conf.title}),true);if(cur=='epg')renderEpg()}catch(e){msg(e.message)}}

// Suche über das ganze Programm (alle Tage). Sie startet beim Tippen nach einer kurzen Pause (EPG_DELAY ms),
// Ergebnisse ersetzen die Zeitschrift; Feld leeren oder „Zurück“ zeigt wieder die Zeitschrift.
const EPG_DELAY=500;let EPGQT=null,EPGFULL=store('epgfull')=='1',EPGRSEQ=0;
function epgTyped(v){EPGQ=v;clearTimeout(EPGQT);
 if(!v.trim()){EPGR=null;EPGRSEQ++;fillEpg();epgNow();return}
 if(v.trim().length>=2)EPGQT=setTimeout(()=>epgSearch(EPGFULL),EPG_DELAY)}
function epgBack(){EPGQ='';EPGR=null;EPGRSEQ++;const i=$('#epgq');if(i)i.value='';fillEpg();epgNow();toolsState()}
async function epgSearch(full){const q=EPGQ.trim();if(q.length<2)return msg(L('epg.min2'));
 EPGFULL=!!full;const seq=++EPGRSEQ;
 if(!$('#epgwrap .srch'))$('#epgwrap').innerHTML=`<p class="muted" style="padding:12px">${L('epg.searching')}</p>`;  // alte Treffer bis zu den neuen stehen lassen
 let r;try{r=await api('/api/epg-search?q='+encodeURIComponent(q)+(full?'&full=1':''))}catch(e){if(seq===EPGRSEQ)msg(e.message);return}
 if(cur!='epg'||seq!==EPGRSEQ)return;EPGR=r;  // inzwischen weitergetippt – veraltetes Ergebnis verwerfen
 $('#epgwrap').innerHTML=`<div class="srch"><div class="bar"><button class="b sec" onclick="epgBack()">‹ ${L('epg.back')}</button>
  <span class="muted">${L('epg.hits',{n:r.events.length,q:esc(q)})}${full?' ('+L('epg.hits_full')+')':''}</span>
</div>
  ${r.events.length?evTable(r.events):`<p class="muted">${L('epg.nothing')}</p>`}</div>`}
// Trefferliste nach Tagen (Programmsuche, Favoriten); ★ = trifft einen Favoriten
const favTip=e=>e.fav?` title="★ ${esc(e.fav.join(', '))}"`:'';
// Knöpfe hinter einem Treffer: Aufnehmen (oder „geplant“), Erinnern, Abspielen solange die Sendung läuft
function evActs(e){const now=Date.now()/1000,live=e.start<=now&&e.stop>now;
 return `<td class="acts">${live&&e.channelUuid?`<a class="b sm" style="text-decoration:none" href="${playHref(e.channelUuid)}" data-play="${e.channelUuid}" title="${L('live.play_tip')}">▶ ${L('common.play')}</a>`:''}
  ${e.planned?`<span class="tag ok">● ${L('ar.preview_planned')}</span>`:`<button class="b sm" onclick="quickRecord(${e.eventId},this)">${L('ev.record')}</button>`}
  ${e.start>now?`<button class="b sec sm" onclick="quickRemind(${e.eventId},this)">${remLabel(e.eventId)}</button>`:''}</td>`}
async function quickRecord(id,btn){btn.disabled=true;
 try{const r=await api('/api/record',{event:id,config:''});btn.outerHTML=`<span class="tag ok">● ${L('ar.preview_planned')}</span>`;
  if(r.conflict)msg(L('up.conflict_msg',{n:r.conflict.titles.length-1,tuners:r.tuners})+'\n'+r.conflict.titles.join(', '));else msg(L('ev.quick_planned'),true)}
 catch(e){btn.disabled=false;msg(e.message)}}
async function quickRemind(id,btn){await toggleRemind(id);btn.textContent=remLabel(id)}
function evTable(events){const days={};events.forEach(e=>(days[dkey(e.start)]??=[]).push(e));
 return Object.values(days).map(evs=>`<h3>${esc(wday(evs[0].start))}</h3><table>${evs.map(e=>`<tr class="hit${e.fav?' fav':''}" onclick="if(!event.target.closest('.acts'))showEvent(${e.eventId})"${favTip(e)}>
   <td style="white-space:nowrap;width:110px"><b>${hm(e.start)}</b>–${hm(e.stop)}</td><td style="width:180px">${esc(e.channelName||'')}</td>
   <td><b>${e.planned?'<span class="dot"></span>':''}${e.fav?'<span class="favstar">★</span> ':''}${esc(e.title)}</b>${e.subtitle&&e.subtitle!=e.title?`<div class="muted">${esc(e.subtitle.split('\n')[0])}</div>`:''}${e.description?`<div class="muted ds2">${esc(e.description)}</div>`:''}</td>${evActs(e)}</tr>`).join('')}</table>`).join('')}
let EPGR=null;

// Wiederholungen einer laufenden oder vergangenen Sendung in den kommenden Tagen
async function findRepeats(id,btn){btn.disabled=true;$('#reps').innerHTML=`<p class="muted">${L('ev.searching')}</p>`;
 let r;try{r=await api('/api/repeats?id='+id)}catch(e){$('#reps').innerHTML='';btn.disabled=false;return msg(e.message)}
 btn.disabled=false;
 $('#reps').innerHTML=r.repeats.length?`<p class="muted" style="margin:6px 0">${L(r.episode?'ev.repeats_ep':'ev.repeats',{n:r.repeats.length})}:</p>
 <table class="reps">${r.repeats.map(e=>`<tr><td style="white-space:nowrap"><b>${esc(wday(e.start))}</b><br><span class="muted">${hm(e.start)}–${hm(e.stop)}</span></td>
  <td>${esc(e.channelName||'')}${e.hd?' <span class="tag">HD</span>':''}<br><a class="evl" onclick="showEvent(${e.eventId})">${esc(e.title)}</a>${e.subtitle&&e.subtitle!=e.title?' <span class="muted">– '+esc(e.subtitle.split('\n')[0])+'</span>':''}</td>
  <td style="white-space:nowrap">${e.planned?`<span class="tag keep">${L('ev.planned_tag')}</span>`:`<button class="b" onclick="recordRepeat(${e.eventId},this)">${L('ev.record')}</button>`}</td></tr>`).join('')}</table>`
  :`<p class="muted">${L(r.episode?'ev.no_repeats_ep':'ev.no_repeats')}</p>`;
 // frühere Ausstrahlungen aus dem EPG-Archiv
 if(r.past&&r.past.length)$('#reps').insertAdjacentHTML('beforeend',`<details class="past"><summary class="muted">${L(r.episode?'ev.past_ep':'ev.past',{n:r.past.length})}</summary>
 <table class="reps">${r.past.map(e=>`<tr><td style="white-space:nowrap"><b>${esc(wday(e.start))} ${new Date(e.start*1000).getFullYear()}</b><br><span class="muted">${hm(e.start)}–${hm(e.stop)}</span></td>
  <td>${esc(e.channelName||'')}${e.hd?' <span class="tag">HD</span>':''}<br><a class="evl" onclick="showEvent(${e.eventId})">${esc(e.title)}</a>${e.subtitle&&e.subtitle!=e.title?' <span class="muted">– '+esc(e.subtitle.split('\n')[0])+'</span>':''}</td></tr>`).join('')}</table></details>`)}
async function recordRepeat(id,btn){btn.disabled=true;
 try{const r=await api('/api/record',{event:id,config:''});btn.outerHTML=`<span class="tag keep">${L('ev.planned_tag')}</span>`;
  if(r.conflict)msg(L('ev.planned_simple')+' – ⚠ '+L('up.conflict_msg',{n:r.conflict.titles.length-1,tuners:r.tuners})+'\n'+r.conflict.titles.join(', '));
  else msg(L('ev.planned_simple'),true)}catch(e){btn.disabled=false;msg(e.message)}}
// Erinnerung per ntfy kurz vor Beginn; Tippen auf die Nachricht öffnet den Sender
let REM=[];
const remLabel=id=>REM.some(r=>r.eventId==id)?'🔕 '+L('ev.remind_off'):'🔔 '+L('ev.remind');
async function loadReminders(){try{REM=(await api('/api/reminders')).reminders}catch(e){warn('reminders',e)}}
async function toggleRemind(id){const on=!REM.some(r=>r.eventId==id);
 try{REM=(await api('/api/remind',{event:id,on})).reminders;const b=$('#rembtn');if(b)b.textContent=remLabel(id);
  msg(on?L('ev.reminded'):L('ev.remind_removed'),true);if(cur=='upcoming')renderUpcoming()}catch(e){msg(e.message)}}
loadReminders();
// Teile derselben Sendung (über eine Blockgrenze) gemeinsam hervorheben
['mouseover','mouseout'].forEach(t=>document.addEventListener(t,ev=>{const e=ev.target.closest?.('table.epg .ev[data-id]');if(!e)return;
 document.querySelectorAll(`table.epg .ev[data-id="${e.dataset.id}"]`).forEach(x=>x.classList.toggle('hov',t=='mouseover'))}));
