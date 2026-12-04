// Reiter „Live-TV“: Sender mit laufender und folgenden Sendungen, Abspielen und Videotext
let LIVE=null,LQ='',liveTimer=null;
async function renderLive(){
 if(!$('#lbody')){$('#main').innerHTML=`<div class="bar"><input id="lq" class="tools" type="search" placeholder="${L(
  'live.search')}" value="${esc(LQ)}" style="flex:1;min-width:220px" oninput="LQ=this.value;fillLive()"><span class="tools" id="lsel"></span></div>
 <p class="muted" id="lcount">${L('live.loading')}</p><table><tbody id="lbody"></tbody></table>`;if(LIVE)fillLive()}
 clearTimeout(liveTimer);
 try{LIVE=await api('/api/live')}catch(e){if(cur=='live')$('#lcount').textContent=e.message;return}
 if(cur!='live'||!$('#lbody'))return;
 fillLive();liveTimer=setTimeout(()=>{if(cur=='live')renderLive()},60000)}
function fillLive(){const words=LQ.toLowerCase().split(/\s+/).filter(Boolean),now=Date.now()/1000;
 if($('#lsel'))$('#lsel').innerHTML=listSel('fillLive()');
 const list=chFilter(LIVE.channels).filter(c=>{const t=[c.name,c.now?.title,...c.next.map(e=>e.title)].join(
  ' ').toLowerCase();return words.every(w=>t.includes(w))});
 $('#lcount').textContent=L('live.count',{n:list.length,total:LIVE.channels.length});
 $('#lbody').innerHTML=list.map(c=>{const n=c.now,p=n?Math.min(100,Math.max(0,(now-n.start)/(n.stop-n.start)*100)):0;
  // Spalten: Nr. | Logo | Sender | Zeit | laufende Sendung | danach | Abspielen (auf dem Handy: Nr./Zeit inline)
  const rec=c.rec?`<span class="recdot" title="${esc(L('live.recording',{t:c.rec.join(', ')}))}"></span>`:'';
  return `<tr><td class="lnr">${rec}${c.number||''}</td><td class="logo">${c.icon?`<img src="${c.icon}" alt="" loading="lazy">`:''}</td>
 <td class="lname"><span class="mnum">${rec}${c.number?c.number+' ':''}</span><b>${esc(c.name)}</b></td>
 <td class="ltime">${n?`${hm(n.start)}–${hm(n.stop)}`:''}</td>
 <td>${n?`<a class="evl" onclick="showEvent(${n.eventId})" title="${L('common.details')}"><b>${esc(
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
 e.start)}</span><a class="evl" onclick="showEvent(${e.eventId})" title="${L('common.details')}">${esc(e.title)}</a></div>`;
