// Reiter „Live-TV“: Sender mit laufender und folgenden Sendungen, Abspielen und Videotext
let LIVE=null,LQ='',liveTimer=null;
async function renderLive(){
 if(!$('#lbody')){$('#main').innerHTML=`<div class="bar"><input id="lq" class="tools" type="search" placeholder="${L(
  'live.search')}" value="${esc(LQ)}" style="flex:1;min-width:220px" oninput="LQ=this.value;fillLive()"><span class="tools" id="lsel"></span></div>
 <p class="muted" id="lcount">${L('live.loading')}</p><table><tbody id="lbody"></tbody></table>`;if(LIVE)fillLive()}
 clearTimeout(liveTimer);
 try{LIVE=await api('/api/live')}catch(e){if(cur=='live')$('#lcount').textContent=e.message;return}
 if(cur!='live'||!$('#lbody'))return;
 fillLive();liveTimer=setTimeout(()=>{if(cur=='live'&&!$('#lchv'))renderLive()},20000)}
// Klick aufs Senderlogo (Live-TV, Programm): Programm dieses Senders – alle laufenden und kommenden Sendungen mit
// Aufnehmen/Erinnern. Die Ansicht liegt über der Seite, von der sie aufgerufen wurde (die bleibt unverändert darunter):
// „Zurück“ oder die Zurück-Geste des Handys (Verlaufseintrag) zeigt sie wieder an derselben Stelle.
let CHV=null;  // {scroll, hidden:[[Element, display]], uuid}
if('scrollRestoration' in history)history.scrollRestoration='manual';  // die Stelle stellt chClose selbst wieder her
// uuid: Sender; at: zu dieser Uhrzeit springen (Wechsel zum Nachbarsender – gleiche Stelle im Programm)
async function chProgramme(uuid,at){const main=$('#main');let view=$('#lchv');
 const c=(LIVE&&LIVE.channels.find(x=>x.uuid==uuid))||(typeof EPG=='object'&&EPG&&EPG.channels.find(x=>x.uuid==uuid))||{name:''};
 if(!view||!CHV){chClose(true);
  CHV={scroll:scrollY,hidden:[...main.children].map(x=>[x,x.style.display])};CHV.hidden.forEach(([x])=>x.style.display='none');
  main.insertAdjacentHTML('beforeend',`<div id="lchv"><div class="bar lchbar"></div><div id="lchlist"></div></div>`);
  view=$('#lchv');chSwipe(view);
  if(!(history.state&&history.state.chv))history.pushState({chv:uuid},'');else history.replaceState({chv:uuid},'')}
 else history.replaceState({chv:uuid},'');
 CHV.uuid=uuid;$('#lchv .lchbar').innerHTML=chBar(uuid,c);$('#lchlist').innerHTML=`<p class="muted">${L('live.loading')}</p>`;
 if(!at)scrollTo(0,0);
 // Kopf und Datum bleiben beim Scrollen stehen: das Datum unter dem Kopf, bis der nächste Tag es ablöst
 const bar=$('#lchv .lchbar');view.style.setProperty('--lchb',bar.offsetHeight+'px');
 let r;try{r=await api('/api/epg-channel?uuid='+uuid)}catch(e){if($('#lchlist'))$('#lchlist').innerHTML=`<p class="alert">${esc(
  e.message)}</p>`;return}
 const box=$('#lchlist');if(!box||$('#lchv')!==view||CHV.uuid!==uuid)return;  // inzwischen weitergewischt
 if(!c.name&&r.channel)$('#lchhead').innerHTML=chHead(r.channel);
 // auf dem Handy kompakt wie unter dem Live-Bild (zwei Zeilen, Symbol-Knöpfe)
 box.innerHTML=r.events.length?(matchMedia('(max-width: 760px)').matches?plRows(r.events,true):evTable(r.events,{noch:true,
  thumbs:true})):`<p class="muted">${L('live.ch_none')}</p>`;
 if(at){chScrollTo(at);CHV.at=[at,scrollY]}  // Uhrzeit merken, solange nicht selbst gescrollt wird
 evPosters(r.events,()=>$('#lchlist')===box&&CHV&&CHV.uuid===uuid)}
const chHead=c=>`${c.icon?`<img class="lchlogo" src="${c.icon}" alt="">`:''}<b>${c.number?c.number+' ':''}${esc(c.name)}</b>`;
// Kopfzeile: links „Zurück“, in der Mitte der Sender zwischen ‹ und ›, rechts „Abspielen“ (auf dem Handy nur Symbole)
const chBar=(uuid,c)=>`<button class="b sec" onclick="chBack()" title="${L('live.ch_back')}">←<span class="lchtxt"> ${L(
 'live.ch_back')}</span></button><span class="lchmid"><button class="b sec ico" onclick="chStep(-1)" title="${L(
 'live.ch_prev')}">‹</button><span id="lchhead">${chHead(c)}</span><button class="b sec ico" onclick="chStep(1)" title="${L(
 'live.ch_next')}">›</button></span><a class="b" style="text-decoration:none" href="${playHref(uuid)}" data-play="${uuid}"
 title="${L('live.play_tip')}">▶<span class="lchtxt"> ${L('common.play')}</span></a>`;
// Höhe des festgehaltenen Kopfs (App-Leiste, Senderkopf, Datum) – darunter beginnt der sichtbare Teil der Liste
const chTop=()=>{const h=$('#lchv .evday>h3');return ($('#top')?$('#top').offsetHeight:0)+$('#lchv .lchbar').offsetHeight+(h?h.offsetHeight:0)};
// Beginn der obersten sichtbaren Sendung
function chTopTime(){const top=chTop();const tr=[...document.querySelectorAll('#lchlist tr[data-s]')].find(
 r=>r.getBoundingClientRect().bottom>top+4);return tr?+tr.dataset.s:null}
// zu der Sendung springen, die zur Zeit t läuft (bzw. der ersten danach)
function chScrollTo(t){const rows=[...document.querySelectorAll('#lchlist tr[data-s]')];if(!rows.length)return;
 let r=rows[0];for(const x of rows){if(+x.dataset.s<=t)r=x;else break}
 scrollTo(0,Math.max(0,r.getBoundingClientRect().top+scrollY-chTop()))}
// Nachbarsender (Reihenfolge nach Nummer, gewählte Senderliste) – zur gleichen Uhrzeit
async function chStep(d){if(!CHV)return;
 const at=CHV.at&&Math.abs(CHV.at[1]-scrollY)<2?CHV.at[0]:chTopTime()??Date.now()/1000;  // mehrmals wechseln: ohne Abdrift
 const list=chFilter(await zapList()).filter(x=>x.number);if(!list.length)return;
 const i=list.findIndex(x=>x.uuid==CHV.uuid),c=list[((i<0?(d>0?-1:0):i)+d+list.length)%list.length];
 if(c&&c.uuid!=CHV.uuid)chProgramme(c.uuid,at)}
// Wischen nach links: nächster Sender, nach rechts: vorheriger (nur deutlich waagrecht)
function chSwipe(v){let s=null;
 v.addEventListener('touchstart',e=>{s=e.touches.length==1?[e.touches[0].clientX,e.touches[0].clientY]:null},{passive:true});
 v.addEventListener('touchend',e=>{if(!s)return;const t=e.changedTouches[0],dx=t.clientX-s[0],dy=t.clientY-s[1];s=null;
  if(Math.abs(dx)>70&&Math.abs(dx)>2*Math.abs(dy))chStep(dx<0?1:-1)},{passive:true})}
// Zurück: über den Verlauf (dann kommt popstate), sonst direkt
function chBack(){if(history.state&&history.state.chv)history.back();else chClose()}
function chClose(keep){const v=$('#lchv');if(v)v.remove();if(!CHV)return;
 CHV.hidden.forEach(([x,d])=>{if(x.isConnected)x.style.display=d});const y=CHV.scroll;CHV=null;
 if(!keep)requestAnimationFrame(()=>scrollTo(0,y))}
addEventListener('popstate',()=>{if($('#lchv')||CHV)chClose()})
// Aufnahme einer laufenden Sendung gestartet oder gestoppt: roten Punkt sofort zeigen, nicht erst beim nächsten Auffrischen
function liveRec(e,off){const now=Date.now()/1000,c=LIVE&&LIVE.channels.find(x=>x.uuid==e.channelUuid);
 if(!c||e.start>now||e.stop<=now)return;
 c.rec=off?null:[...new Set([...(c.rec||[]),e.title||c.now?.title||''])];if(cur=='live'&&$('#lbody'))fillLive()}
function fillLive(){const words=LQ.toLowerCase().split(/\s+/).filter(Boolean),now=Date.now()/1000;
 if($('#lsel'))$('#lsel').innerHTML=listSel('fillLive()');
 const list=chFilter(LIVE.channels).filter(c=>{const t=[c.name,c.now?.title,...c.next.map(e=>e.title)].join(
  ' ').toLowerCase();return words.every(w=>t.includes(w))});
 $('#lcount').textContent=L('live.count',{n:list.length,total:LIVE.channels.length});
 $('#lbody').innerHTML=list.map(c=>{const n=c.now,p=n?Math.min(100,Math.max(0,(now-n.start)/(n.stop-n.start)*100)):0;
  // Spalten: Nr. | Logo | Sender | Zeit | laufende Sendung | danach | Abspielen (auf dem Handy: Nr./Zeit inline)
  const rec=c.rec?`<span class="recdot" title="${esc(L('live.recording',{t:c.rec.join(', ')}))}"></span>`:'';
  return `<tr><td class="lnr">${rec}${c.number||''}</td><td class="logo lchl" onclick="chProgramme('${c.uuid}')" title="${L('live.ch_epg_tip')}">${c.icon?`<img src="${c.icon}" alt="" loading="lazy">`:
  `<span class="nologo">📋</span>`}</td>
 <td class="lname"><span class="mnum">${rec}${c.number?c.number+' ':''}</span><b>${esc(c.name)}</b></td>
 <td class="ltime">${n?`${hm(n.start)}–${hm(n.stop)}`:''}</td>
 <td>${n?`<a class="evl" onclick="showEvent(${evArgs(n)})" title="${L('common.details')}"><b>${esc(
  n.title)}</b></a> <span class="muted mtime">${hm(n.start)}–${hm(n.stop)}</span>${n.archived?
  ` <span class="tag arch" title="${L('live.cached_tip')}">${L('live.cached')}</span>`:''}${n.subtitle&&n.subtitle!=n.title?
  '<br><span class="muted">'+esc(n.subtitle.split('\n')[0])+'</span>':''}
  <div class="prog"><div style="width:${p.toFixed(1)}%"></div></div>`:`<span class="muted">${L('live.no_epg')}</span>`}
  <div class="nxt-in">${c.next.map(nextLink).join('')}</div></td>
 <td class="nxt-col">${c.next.map(nextLink).join('')||'<span class="muted">–</span>'}</td>
 <td style="white-space:nowrap"><a class="b" style="text-decoration:none;display:inline-block" href="${playHref(
  c.uuid)}" data-play="${c.uuid}" title="${L('live.play_tip')}">${L('common.play')}</a>
 <button class="b sec" data-ch="${c.uuid}" data-n="${esc(
  c.name)}" onclick="openTeletext(this.dataset.ch,this.dataset.n)" title="${L('live.teletext_tip')}">${L(
  'common.teletext')}</button></td></tr>`}).join('')}
// nächste Sendung: Zeit und Titel, ein Klick öffnet die Details (wie im Programm)
const nextLink=e=>`<div class="nxt"><span class="muted">${hm(
 e.start)}</span><a class="evl" onclick="showEvent(${evArgs(e)})" title="${L('common.details')}">${esc(e.title)}</a></div>`;
