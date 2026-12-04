// Aktualisierung: schwebender Knopf oben rechts, sobald GitHub eine neuere Version hat (Kanal in den Einstellungen)
let UPD=null;
async function checkUpd(){try{UPD=await api('/api/update')}catch(e){return}updBtn()}
function updBtn(){let b=$('#updbtn');
 if(!UPD||!UPD.available||UPD.channel=='off'){if(b)b.remove();return}
 if(!b){b=document.createElement('button');b.id='updbtn';b.className='updbtn';b.onclick=showUpdate;document.body.append(b)}
 b.title=L('upd.btn_tip');b.innerHTML=`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"
  stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5 12l7-7 7 7"/></svg>${esc(L('upd.btn',{v:UPD.latest}))}`}
const updCur=u=>u.current+(u.current_sha?'+'+u.current_sha:'');
function showUpdate(){const u=UPD;
 dialog(`<h2>${esc(L('upd.title',{v:u.latest}))}</h2><p>${esc(L('upd.from_to',{a:updCur(u),b:u.latest}))}</p>
 ${u.commits&&u.commits.length?`<h3>${L('upd.changes')}</h3><ul class="updlist">${u.commits.map(c=>
  `<li>${esc(c)}</li>`).join('')}</ul>`:u.notes?`<h3>${L('upd.changes')}</h3><div class="updnotes">${esc(u.notes)}</div>`:
  u.title?`<p>${esc(u.title)}</p>`:''}
 ${u.url?`<p><a href="${esc(u.url)}" target="_blank" rel="noopener">${L('upd.more')}</a></p>`:''}
 ${u.blocker?`<p class="alert">${esc(u.blocker)}</p>`:`<p class="muted small">${L('upd.note')}</p>
 <div class="bar" id="updacts"><button class="b" onclick="runUpdate()">${L('upd.install')}</button><button class="b sec"
  onclick="$('#dlg').close()">${L('upd.later')}</button></div>`}`)}
// Einspielen, dann warten, bis sich das neu gestartete Programm meldet, und die Seite neu laden
async function runUpdate(){const a=$('#updacts'),wait=ms=>new Promise(r=>setTimeout(r,ms));
 a.innerHTML=`<span class="muted">${L('upd.running')}</span>`;
 try{await api('/api/update-install',{ref:UPD.ref})}catch(e){a.innerHTML=`<p class="alert">${esc(e.message)}</p>`;return}
 a.innerHTML=`<span class="muted">${L('upd.restarting')}</span>`;const t0=Date.now();await wait(3000);
 while(Date.now()-t0<90000){try{const s=await api('/api/update');if(!s.busy){
   a.innerHTML=`<span>${esc(L('upd.done',{v:updCur(s)}))}</span>`;await wait(1200);location.reload();return}}catch(e){}
  await wait(2000)}
 a.innerHTML=`<p class="alert">${esc(L('upd.timeout'))}</p>`}
// Abschnitt in den Einstellungen; force: jetzt bei GitHub nachsehen
async function renderUpdCfg(force){let u;try{u=await(force?api('/api/update-check',{}):api('/api/update'))}catch(e){
  return msg(e.message)}
 UPD=u;updBtn();if(!$('#updcfg'))return;
 const when=u.checked?' · <span class="muted">'+L('cfg.upd_checked',{t:new Date(u.checked*1000).toLocaleString(LOCALE,
  {weekday:'short',hour:'2-digit',minute:'2-digit'})})+'</span>':'';
 $('#updcfg').innerHTML=`<h3>${L('cfg.upd')}</h3><p class="muted">${L('cfg.upd_hint')}</p>
 <div class="ed"><label class="wide">${L('cfg.upd_channel')}<select onchange="setUpdChannel(this.value)">${['release','dev',
  'off'].map(c=>`<option value="${c}" ${u.channel==c?'selected':''}>${L('cfg.upd_'+c)}</option>`).join('')}</select></label>
 <p class="wide" style="margin:0">${esc(L('cfg.upd_current',{v:updCur(u)}))}${u.channel!='off'?when:''}</p>
 ${u.channel=='off'?'':`<p class="wide" style="margin:0">${u.error?`<span class="bad-t">${esc(L('cfg.upd_error',
  {e:u.error}))}</span>`:u.available?`<a href="#" onclick="event.preventDefault();showUpdate()">${esc(L('upd.title',
  {v:u.latest}))}</a>`:u.checked?L('cfg.upd_none'):''}</p>
 <div class="wide bar" style="margin:0"><button class="b sec" onclick="this.disabled=true;renderUpdCfg(true)">${L(
  'cfg.upd_check')}</button></div>`}</div>`}
async function setUpdChannel(c){try{UPD=await api('/api/update-config',{channel:c});msg(L('cfg.saved'),true);
 renderUpdCfg()}catch(e){msg(e.message)}}
checkUpd();setInterval(checkUpd,3600e3);
