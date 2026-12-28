// Reiter „Einstellungen“
// Gruppen als Reiter oben, darunter nur die gewählte – das Gerät merkt sich die zuletzt gewählte
let CFGG=store('cfggroup')||'general',CFGC=null;
const CFG_GROUPS=[
 ['general','cfg.g_general',c=>cfgGeneral(c)+'<div id="updcfg"></div>',()=>renderUpdCfg()],
 ['play','cfg.g_play',()=>'<div id="qualitycfg"></div>',()=>renderQuality()],
 ['guide','cfg.g_guide',()=>'<div id="favcfg"></div><div id="rsscfg"></div><div id="traktcfg"></div>',c=>{renderFavCfg();renderRssCfg();renderTrakt(c)}],
 ['rec','cfg.g_rec',()=>'<div id="adscfg"></div><div id="tscfg"></div>',()=>{renderAdsCfg();renderTsCfg()}],
 ['power','cfg.g_power',()=>'<div id="powercfg"></div>',()=>renderPowerCfg()],
 ['notify','cfg.g_notify',()=>'<div id="notifycfg"></div>',()=>renderNotify()],
 ['access','cfg.g_access',()=>'<div id="authcfg"></div>',()=>renderAuth()]];
async function renderConfig(){let c;try{c=await api('/api/config')}catch(e){$('#main').textContent=e.message;return}
 if(cur!='config')return;CFGC=c;if(!CFG_GROUPS.some(g=>g[0]==CFGG))CFGG='general';
 $('#main').innerHTML=`<div class="seg cfgtabs">${CFG_GROUPS.map(([id,k])=>`<button id="cg-${id}" onclick="cfgTab('${id}')">${L(
  k)}</button>`).join('')}</div><div id="cfgbody"></div>`;cfgTab(CFGG)}
function cfgTab(id){const g=CFG_GROUPS.find(x=>x[0]==id);if(!g||!CFGC)return;CFGG=id;store('cfggroup',id);
 document.querySelectorAll('.cfgtabs button').forEach(b=>b.classList.toggle('on',b.id=='cg-'+id));
 $('#cfgbody').innerHTML=g[2](CFGC);g[3](CFGC)}
function cfgGeneral(c){return `<h3>${L('cfg.ui_lang')}</h3>
 <div class="ed" style="margin-bottom:12px"><label>${L('cfg.ui_lang_label')}<select onchange="setUiLang(this.value)">
  <option value="" ${UILANG?'':'selected'}>${L('cfg.ui_lang_browser')}</option>
  ${(window.LANGS||[]).map(l=>`<option value="${esc(l.code)}" ${UILANG==l.code?'selected':''}>${esc(l.name)}</option>`).join('')}</select></label>
  <p class="muted wide" style="margin:0">${L('cfg.ui_lang_hint')}</p></div>
 <h3>${L('cfg.connection')}</h3>
 <form class="ed" onsubmit="event.preventDefault();saveConfig(this)">
 <label class="wide">${L('cfg.recdir')}<input name="recdir" required value="${esc(c.recdir)}" placeholder="/media/HDD/recordings"></label>
 <label class="wide">${L('cfg.server')}<input name="tvh" required value="${esc(c.tvh)}" placeholder="http://localhost:9981"></label>
 <label>${L('cfg.user')}<input name="user" value="${esc(c.user)}" autocomplete="off"></label>
 <label>${L('cfg.password')}<input type="password" name="password" autocomplete="new-password" placeholder="${c.has_password?
  L('cfg.stored'):''}"></label>
 <label>${L('cfg.epg_lang')}<input name="lang" value="${esc(c.lang)}" placeholder="ger"></label>
 <label class="wide">${L('cfg.tvhconf')}<input name="tvhconf" value="${esc(c.tvhconf)}" placeholder="~/.config/hts"></label>
 ${c.has_password?`<label style="flex-direction:row;align-items:center;gap:6px"><input type="checkbox" name="clear_password"> ${L(
  'cfg.clear_password')}</label>`:''}
 <div class="wide muted">${L('cfg.stored_in',{f:esc(c.config_file)})}</div>
 <div class="wide"><button class="b">${L('cfg.save')}</button></div></form>`}
async function renderAdsCfg(){let a;try{a=await api('/api/ads')}catch(e){return}if(!$('#adscfg'))return;const n=Object.keys(a.results).length;
 $('#adscfg').innerHTML=`<h3>${L('cfg.ads')}</h3><p class="muted">${L('cfg.ads_hint')}</p>${a.comskip?
  `<form class="ed" onsubmit="event.preventDefault();saveAdsCfg(this)">
  <label class="wide">${L('cfg.ads_mode')}<select name="mode">${['auto','manual','off'].map(m=>
   `<option value="${m}" ${a.mode==m?'selected':''}>${L('cfg.ads_'+m)}</option>`).join('')}</select></label>
  <label class="wide">${L('cfg.ads_days')}<input type="number" name="days" min="1" max="365" value="${a.days}"></label>
  <label>${L('cfg.ads_start')}<input type="number" name="start" step="1" min="-120" max="120" value="${a.start}"></label>
  <label>${L('cfg.ads_end')}<input type="number" name="end" step="1" min="-120" max="120" value="${a.end}"></label>
  <p class="muted small wide" style="margin:0">${L('cfg.ads_shift_hint')}</p>
  <label class="wide">${L('cfg.ads_gap')}<input type="number" name="gap" step="1" min="0" max="600" value="${a.gap||0}"></label>
  <p class="muted small wide" style="margin:0">${L('cfg.ads_gap_hint')}</p>
  <label class="wide" style="flex-direction:row;align-items:center;gap:6px"><input type="checkbox" name="previews" ${a.previews?'checked':''}> ${L('cfg.previews')}</label>
  <p class="muted small wide" style="margin:0">${L('cfg.previews_hint')}</p>
  ${Object.keys(a.learned||{}).length?`<div class="wide small">${L('cfg.learned')}: ${Object.entries(a.learned).map(([c,k])=>`${esc(c)} (${k})`).join(
   ', ')} <button type="button" class="b sec sm" onclick="learnReset()">${L('cfg.learn_reset')}</button></div>`:''}
  <p class="muted small wide" style="margin:0">${L('cfg.learned_hint')}</p>
  <div class="wide bar" style="margin:0"><button class="b">${L(
   'common.save')}</button><span class="muted small">${a.mode=='off'?'':L('cfg.ads_state',{n})+(a.running?' · '+L(
   'ads.running'):'')+(a.mode=='auto'&&a.pending?' · '+L('cfg.ads_pending',{n:a.pending}):'')}</span></div></form>`
  :`<p class="alert">${L('cfg.ads_missing')}</p>`}`}
async function renderTsCfg(){let t;try{t=await api('/api/timeshift-status')}catch(e){return}if(!$('#tscfg')||!t.available)return;
 $('#tscfg').innerHTML=`<h3>${L('ts.title')}</h3><p class="muted">${L('ts.hint')}</p>
 <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" ${t.auto?'checked':''} onchange="saveTsCfg(this,'auto')"> ${L('ts.auto')}</label>
 <h3>${L('sh.title')}</h3><p class="muted">${L('sh.hint')}</p>
 <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" ${t.player?'checked':''} onchange="saveTsCfg(this,'player')"> ${L('sh.on')}</label>`}
async function saveTsCfg(c,k){try{await api('/api/timeshift-config',{[k]:c.checked});msg(L('cfg.saved'),true)}catch(e){c.checked=!c.checked;msg(e.message)}}
async function learnReset(){if(!confirm(L('cfg.learn_reset_q')))return;
 try{await api('/api/learn-reset',{});ADS=null;renderAdsCfg()}catch(e){msg(e.message)}}
async function saveAdsCfg(f){try{await api('/api/ads-config',{mode:f.mode.value,start:+f.start.value,end:+f.end.value,
 gap:+f.gap.value,days:+f.days.value,previews:f.previews.checked});ADS=null;
 msg(L('cfg.saved'),true);renderAdsCfg()}catch(e){msg(e.message)}}
// Anmeldung für den Zugriff von außen: wann nötig, Benutzer anlegen/ändern/löschen
async function renderAuth(a){if(!a)try{a=await api('/api/users')}catch(e){return}if(cur!='config'||!$('#authcfg'))return;
 $('#authcfg').innerHTML=`<h3>${L('auth.title')}</h3>
 <p class="muted">${L('auth.hint')} ${a.me?L('auth.as',{u:esc(a.me)})+` <a href="#" onclick="logout();return false">${L(
  'auth.logout')}</a>`:a.local?L('auth.local')+(a.users.length?` <a href="/static/login.html">${L('login.title')}</a>`:
  ''):''}</p>
 <div class="ed" style="margin-bottom:12px"><label class="wide">${L('auth.mode')}<select onchange="authDo({action:'mode',mode:this.value})">
  ${['external','always','off'].map(m=>`<option value="${m}" ${a.mode==m?'selected':''}>${L('auth.mode_'+m)}</option>`).join('')}</select></label>
  ${a.mode=='off'?`<p class="wide bad-t" style="margin:0">⚠ ${L('auth.off_warn')}</p>`:''}
  ${a.mode!='off'&&!a.users.length?`<p class="wide warn-t" style="margin:0">${L('auth.no_users')}</p>`:''}</div>
 ${a.users.length?`<table><thead><tr><th>${L('cfg.user')}</th><th></th></tr></thead><tbody>${a.users.map(u=>
  `<tr><td><b>${esc(u)}</b>${u==a.me?` <span class="tag">${L('auth.you')}</span>`:''}</td>
  <td style="white-space:nowrap;text-align:right"><button class="b sec" data-u="${esc(
   u)}" onclick="authPw(this.dataset.u)">${L('auth.change_pw')}</button>
  <button class="b bad" data-u="${esc(u)}" onclick="authDel(this.dataset.u)">${L('common.delete')}</button></td></tr>`).join('')}</tbody></table>`:''}
 <form class="ed" style="margin-top:10px" onsubmit="event.preventDefault();authDo({action:'set',name:this.name.value,password:this.pw.value},this)">
  <label>${L('auth.new_user')}<input name="name" autocomplete="off" required></label>
  <label>${L('cfg.password')}<input type="password" name="pw" autocomplete="new-password" minlength="8" required></label>
  <div class="wide"><button class="b">${L('auth.add')}</button></div></form>`}
async function authDo(req,form){try{const a=await api('/api/users',req);msg(L('auth.saved'),true);if(form)form.reset();
 renderAuth(a)}catch(e){msg(e.message);renderAuth()}}
function authPw(u){const pw=prompt(L('auth.pw_prompt',{u}));if(pw)authDo({action:'set',name:u,password:pw})}
function authDel(u){if(confirm(L('auth.del_confirm',{u})))authDo({action:'delete',name:u})}
// Qualität beim Abspielen – gilt nur für dieses Gerät (Handy z. B. „Mobil“, PC „Home“)
async function renderQuality(){const q=await qualities();if(cur!='config'||!$('#qualitycfg'))return;
 const buf=`<h3>${L('cfg.pbuf')}</h3><p class="muted">${L('cfg.pbuf_hint')}</p><div class="ed"><label>${L(
  'cfg.pbuf')}<select onchange="store('pbuf',this.value);msg(L('cfg.pbuf_msg',{n:this.value}),true)">${[0,1,2,3,5,8].map(n=>
  `<option value="${n}" ${n==pbuf()?'selected':''}>${n?n+' s':L('cfg.pbuf_off')}</option>`).join('')}</select></label></div>`;
 if(q.length<2){$('#qualitycfg').innerHTML=buf;return}
 $('#qualitycfg').innerHTML=`<h3>${L('cfg.player')}</h3>
 <div class="ed" style="margin-bottom:12px">
  <label class="chk wide"><input type="radio" name="player" value="intern" ${playerMode()=='intern'?'checked':
   ''} onchange="store('player','intern');msg(L('cfg.player_int_msg'),true)"> <b>${L(
   'cfg.player_int')}</b>&nbsp;<span class="muted">– ${L('cfg.player_int_hint')}</span></label>
  <label class="chk wide"><input type="radio" name="player" value="extern" ${playerMode()=='extern'?'checked':
   ''} onchange="store('player','extern');msg(L('cfg.player_ext_msg'),true)"> <b>${L(
   'cfg.player_ext')}</b>&nbsp;<span class="muted">– ${L('cfg.player_ext_hint')}</span></label>
  ${canPlayInline()?'':`<p class="muted wide" style="margin:0">⚠ ${L('cfg.no_inline')}</p>`}</div>
 <h3>${L('cfg.quality')}</h3>
 <p class="muted">${L('cfg.quality_hint')}</p>
 <div class="ed">${q.map(x=>`<label class="chk wide"><input type="radio" name="quality" value="${esc(
  x.profile)}" ${x.profile==quality()?'checked':
  ''} onchange="store('quality',this.value);msg(L('cfg.quality_msg',{q:this.dataset.n}),true)" data-n="${esc(
  x.name)}"> <b>${esc(x.name)}</b>&nbsp;<span class="muted">– ${esc(x.info)}</span></label>`).join('')}</div>${buf}`}
// Benachrichtigungen aufs Handy über ntfy (App „ntfy“, kostenlos, ohne Konto)
async function renderNotify(){let j;try{j=await api('/api/jobs')}catch(e){return}if(cur!='config'||!$('#notifycfg'))return;const n=j.notify;
 $('#notifycfg').innerHTML=`<h3>${L('cfg.notify')}</h3>
 <p class="muted">${L('cfg.notify_hint',{link:'<a href="https://ntfy.sh" target="_blank" rel="noopener">ntfy</a>',ex:
  '<code>tvh-'+Math.random().toString(36).slice(2,10)+'</code>'})}</p>
 <form class="ed" onsubmit="event.preventDefault();saveNotify(this)">
  <label class="wide">${L('cfg.ntfy_url')}<input name="url" value="${esc(n.url)}" placeholder="https://ntfy.sh/${L('cfg.ntfy_ph')}"></label>
  <label class="wide">${L('cfg.n_link')}<input name="link" value="${esc(n.link||'')}" placeholder="${esc(
   location.origin)}"><span class="muted small">${L('cfg.n_link_hint')}</span></label>
  <label class="chk"><input type="checkbox" name="done" ${n.done?'checked':''}> ${L('cfg.n_done')}</label>
  <label class="chk"><input type="checkbox" name="failed" ${n.failed?'checked':''}> ${L('cfg.n_failed')}</label>
  <label class="chk"><input type="checkbox" name="disk" ${n.disk?'checked':''}> ${L('cfg.n_disk')}</label>
  <div class="wide bar" style="margin:0"><button class="b">${L(
   'common.save')}</button><button type="button" class="b sec" onclick="testNotify(this.form)">${L('cfg.n_test')}</button></div></form>`}
async function saveNotify(f){const j=await api('/api/jobs').catch(()=>null);
 try{await api('/api/jobs',{autobackup:j?j.autobackup:{},notify:{url:f.url.value,link:f.link.value,done:f.done.checked,
  failed:f.failed.checked,disk:f.disk.checked}});
  msg(L('cfg.n_saved'),true)}catch(e){msg(e.message)}}
async function testNotify(f){if(!f.url.value.trim())return msg(L('cfg.n_need_url'));
 try{const r=await api('/api/notify-test',{url:f.url.value});msg(r.sent?L('cfg.n_sent'):L('cfg.n_not_sent'),r.sent)}catch(e){msg(e.message)}}
// Bilder von Trakt: Filme und Serien, die Wikipedia und TVmaze nicht kennen
function renderTrakt(c){if(!$('#traktcfg'))return;$('#traktcfg').innerHTML=`<h3>${L('cfg.trakt')}</h3>
 <p class="muted">${L('cfg.trakt_hint',{site:'<a href="https://trakt.tv" target="_blank" rel="noopener">trakt.tv</a>',
  apps:'<a href="https://trakt.tv/oauth/applications/new" target="_blank" rel="noopener">Applications → New Application</a>',
   name:'<code>tvh-aufnahmen</code>',uri:'<code>urn:ietf:wg:oauth:2.0:oob</code>'})}</p>
 <form class="ed" onsubmit="event.preventDefault();saveTrakt(this)">
  <label class="wide">Client ID<input name="id" autocomplete="off" spellcheck="false" placeholder="${c.has_trakt?L('cfg.stored'):''}"></label>
  <div class="wide bar" style="margin:0"><button class="b">${L('cfg.check_save')}</button>${c.has_trakt?
   `<button type="button" class="b sec" onclick="saveTrakt(null)">${L('cfg.remove')}</button>`:''}</div></form>`}
async function saveTrakt(f){if(f&&!f.id.value.trim())return msg(L('cfg.trakt_need'));
 try{const c=await api('/api/trakt',f?{id:f.id.value}:{clear:true});CFGC=Object.assign(CFGC||{},c);renderTrakt(c);
  msg(f?L('cfg.trakt_saved'):L('cfg.trakt_removed'),true)}catch(e){msg(e.message)}}
async function saveConfig(form){const f=Object.fromEntries(new FormData(form));f.clear_password=!!f.clear_password;
 try{await api('/api/config',f);msg(L('cfg.saved'),true);await load();if(S)tab('live')}catch(e){msg(e.message)}}
// Favoriten-Abgleich: stündlich oder alle 6/12/24 h ab einer Uhrzeit (z. B. kurz nach dem EPG-Abruf)
// Uhrzeit in der Schreibweise der Oberflächensprache – Englisch mit am/pm (das Zeitfeld des Browsers folgt dessen Sprache)
const tfmt=m=>new Date(2000,0,1,Math.floor(m/60),m%60).toLocaleTimeString(LOCALE,{hour:'numeric',minute:'2-digit',hour12:LOCALE.startsWith('en')});
const tsfmt=t=>{const d=new Date(t*1000);return d.toLocaleDateString(LOCALE,{weekday:'short',day:'numeric',month:'short'})+' '+tfmt(d.getHours()*60+d.getMinutes())};
async function renderFavCfg(){let f;try{f=await api('/api/fav-config')}catch(e){return}if(!$('#favcfg'))return;
 const at=Math.round(f.at/30)*30%1440;
 $('#favcfg').innerHTML=`<h3>${L('cfg.fav')}</h3><p class="muted">${L('cfg.fav_hint')}</p>
 <p class="${f.live?'muted':'warn-t'}" style="margin:0 0 8px">${f.live?'● '+L('cfg.fav_live')+(f.last_change?' · '+L(
  'cfg.fav_changed',{t:tsfmt(f.last_change),n:nfmt(f.changed_n)}):''):'○ '+L('cfg.fav_nolive')}</p>
 <form class="ed" onsubmit="event.preventDefault();saveFavCfg(this)">
  <label>${L('cfg.fav_every')}<select name="hours" onchange="this.form.querySelector('.favat').hidden=this.value=='1'">${f.choices.map(h=>
   `<option value="${h}" ${f.hours==h?'selected':''}>${L('cfg.fav_'+h)}</option>`).join('')}</select></label>
  <label class="favat" ${f.hours>1?'':'hidden'}>${L('cfg.fav_at')}<select name="at">${Array.from({length:48},(_,i)=>i*30).map(m=>
   `<option value="${m}" ${m==at?'selected':''}>${tfmt(m)}</option>`).join('')}</select></label>
  <div class="wide bar" style="margin:0"><button class="b">${L('common.save')}</button><span class="muted small">${[f.last?L(
   f.live?'cfg.fav_full':'cfg.fav_last',{t:tsfmt(f.last)}):'',f.next?L('cfg.fav_next',{t:tsfmt(f.next)}):''].filter(Boolean).join(' · ')}</span></div></form>`}
// Stromverbrauch (power.py): Leerlauf/Volllast des Rechners für die Schätzung aus der CPU-Last – leer = Vorbelegung
async function renderPowerCfg(){let p;try{p=await api('/api/power-config')}catch(e){return}if(!$('#powercfg'))return;
 const v=x=>x==null?'':x,num=(n,val,ph)=>`<input type="number" name="${n}" min="0" step="0.5" value="${v(val)}" placeholder="${ph}">`;
 $('#powercfg').innerHTML=`<h3>${L('cfg.power')}</h3><p class="muted">${L('cfg.power_intro')}</p>
 <form class="ed" onsubmit="event.preventDefault();savePowerCfg(this)">
  <h4 class="wide" style="margin:4px 0 0">${L('cfg.power_host')}</h4>
  <p class="muted small wide" style="margin:0">${L(p.pmic?'cfg.power_hint_pmic':'cfg.power_hint',{m:esc(p.model||'?')})}</p>
  <label>${L('cfg.power_idle')}${num('idle',p.own?p.idle:null,p.auto[0])}</label>
  <label>${L('cfg.power_full')}${num('full',p.own?p.full:null,p.auto[1])}</label>
  <h4 class="wide" style="margin:8px 0 0">${L('cfg.power_disk',{n:p.disks})}</h4>
  <p class="muted small wide" style="margin:0">${L('cfg.power_disk_hint',{m:Math.round(p.standby_after/60)})}</p>
  <label>${L('cfg.power_busy')}${num('disk_on',p.disk&&p.disk[0],p.disk_auto[0])}</label>
  <label>${L('cfg.power_idle')}${num('disk_off',p.disk&&p.disk[1],p.disk_auto[1])}</label>
  <label>${L('cfg.power_sleep')}${num('disk_sleep',p.disk&&p.disk[2],p.disk_auto[2])}</label>
  <h4 class="wide" style="margin:8px 0 0">${L('cfg.power_tuner',{n:p.tuners})}</h4>
  <p class="muted small wide" style="margin:0">${L('cfg.power_tuner_hint')}</p>
  <label>${L('cfg.power_rx')}${num('tuner_on',p.tuner&&p.tuner[0],p.tuner_auto[0])}</label>
  <label>${L('cfg.power_off')}${num('tuner_off',p.tuner&&p.tuner[1],p.tuner_auto[1])}</label>
  <div class="wide bar" style="margin:0"><button class="b">${L('common.save')}</button><span class="muted small">${L('cfg.power_empty')}</span></div></form>`}
async function savePowerCfg(f){const r={};['idle','full','disk_on','disk_off','disk_sleep','tuner_on','tuner_off'].forEach(k=>r[k]=f[k].value);
 try{await api('/api/power-config',r);msg(L('cfg.saved'),true);renderPowerCfg()}catch(e){msg(e.message)}}
// RSS-Feeds (rss.py): Favoriten-Treffer und „jetzt und danach“ je Sender einer Senderliste – Links mit Schlüssel
async function renderRssCfg(){let r,t;try{[r,t]=await Promise.all([api('/api/rss-config'),api('/api/tags')])}catch(e){return}
 if(!$('#rsscfg'))return;const url=n=>location.origin+'/rss/'+n+'.xml?key='+encodeURIComponent(r.key);
 const box=(label,u)=>`<label class="wide">${label}<span class="bar" style="margin:0;flex-wrap:nowrap"><input readonly value="${esc(u)}"
  onclick="this.select()" style="flex:1"><button type="button" class="b sec" onclick="rssCopy(this)">${L(
  'cfg.rss_copy')}</button></span></label>`;
 $('#rsscfg').innerHTML=`<h3>${L('cfg.rss')}</h3><p class="muted">${L('cfg.rss_hint')}</p>
 <form class="ed" onsubmit="event.preventDefault();saveRssCfg(this)">
  ${box(L('cfg.rss_fav'),url('favoriten'))}${box(L('cfg.rss_ch'),url('sender'))}
  <label>${L('cfg.rss_tag')}<select name="tag" onchange="saveRssCfg(this.form)"><option value="">${L('cfg.rss_all')}</option>${t.tags.map(x=>`<option value="${
   x.uuid}" ${x.uuid==r.tag?'selected':''}>${esc(x.name)}</option>`).join('')}</select></label>
  <label>${L('cfg.rss_count')}<select name="count" onchange="saveRssCfg(this.form)">${r.counts.map(n=>`<option ${n==r.count?'selected':''}>${n}</option>`).join('')}</select></label>
  <p class="muted small wide" style="margin:0">${L('cfg.rss_params')}</p>
  <div class="wide bar" style="margin:0"><button type="button" class="b sec" onclick="newRssKey()">${L('cfg.rss_newkey')}</button></div></form>`}
// Ohne HTTPS gibt es navigator.clipboard nicht – dann über die Auswahl im Feld
function rssCopy(b){const i=b.parentNode.querySelector('input');i.select();
 (navigator.clipboard?navigator.clipboard.writeText(i.value):Promise.resolve(document.execCommand('copy'))).then(()=>msg(L(
  'cfg.rss_copied'),true),()=>{})}
async function saveRssCfg(f){try{await api('/api/rss-config',{tag:f.tag.value,count:+f.count.value});msg(L('cfg.saved'),true)}catch(e){msg(e.message)}}
async function newRssKey(){if(!confirm(L('cfg.rss_newkey_q')))return;try{await api('/api/rss-key',{});renderRssCfg()}catch(e){msg(e.message)}}
async function saveFavCfg(f){try{await api('/api/fav-config',{hours:+f.hours.value,at:+f.at.value});msg(L('cfg.saved'),true);renderFavCfg()}
 catch(e){msg(e.message)}}
