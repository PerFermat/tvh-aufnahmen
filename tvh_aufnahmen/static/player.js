// Interner Player: Live-TV und Aufnahmen direkt im Browser (mpegts.js). Der Server liefert dafür
// MPEG-TS mit H.264 und AAC (siehe player.py). Aufnahmen spulen über eine eigene Zeitleiste:
// beim Springen startet der Server ab der neuen Stelle, die Anzeige rechnet den Versatz dazu.
let PLAYER=null,POFF=0,PTIMER=null,PSUBT=null,PCUR=null;  // PCUR: {live:Sender} oder {rec:Aufnahme}
// Untertitel (Videotext): der Server schreibt sie je Wiedergabe mit (Kennung sid), hier werden sie als Spur angezeigt
const subsOn=()=>store('subs')=='on';
const subsBtn=()=>`<button class="b sec" id="psubbtn" onclick="toggleSubs()" title="${L('pl.subs_tip')}">${subsOn()?L(
 'pl.subs_on'):L('pl.subs_off')}</button>`;
function subsTrack(){const v=$('#pv');if(!v._tt){v._tt=v.addTextTrack('subtitles','Untertitel','de')}
 const t=v._tt;while(t.cues&&t.cues.length)t.removeCue(t.cues[0]);t.mode=subsOn()?'showing':'hidden';return t}
async function pollSubs(sid){const v=$('#pv');if(!v||!v._tt||!PLAYER)return;
 try{const r=await api('/api/subs?sid='+sid),t=v._tt;
  while(t.cues&&t.cues.length)t.removeCue(t.cues[0]);
  r.cues.forEach(c=>{const q=new VTTCue(c.start,c.end,c.text);q.line=-2;t.addCue(q)});
  if($('#pmsg')&&!r.cues.length&&r.active&&v.currentTime>20)$('#pmsg').textContent=L('pl.no_subs')}catch(e){warn('subs',e)}
 PSUBT=setTimeout(()=>pollSubs(sid),1500)}
function toggleSubs(){store('subs',subsOn()?'off':'on');const b=$('#psubbtn');if(b)b.textContent=subsOn()?L('pl.subs_on'):L('pl.subs_off');
 if(PLAYER&&PLAYER._restart)PLAYER._restart()}
const playerMode=()=>store('player')||'intern';
const canPlayInline=()=>!!(window.mpegts&&mpegts.getFeatureList().mseLivePlayback);
const hms=s=>{s=Math.max(0,Math.floor(s));const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return (h?h+':'+pad(m):m)+':'+pad(s%60)};

// „In VLC öffnen“ aus dem Player: mit der gerade gewählten Qualität (live), danach den internen Player schließen
function pToVlc(e,a,uuid){e.stopPropagation();if(uuid)a.href=playHref(uuid,pq());setTimeout(()=>{if($('#dlg').open)$('#dlg').close()},300)}
// Klick auf „Abspielen“: im internen Player öffnen statt die m3u-Datei herunterzuladen
document.addEventListener('click',e=>{const a=e.target.closest('a[data-play],a[data-playrec]');
 if(!a)return;const u=a.dataset.playrec;
 if(playerMode()!='intern'||!canPlayInline()){if(!u||!TSJ.some(j=>j.uuid==u))return;
  e.preventDefault();return tsFirst(u).then(n=>{if(n)location.href='/api/playlist?uuid='+n})}
 e.preventDefault();u?tsFirst(u).then(n=>n&&playRec(n)):playLive(a.dataset.play)});

let PWAIT=null;
function stopPlayer(){clearInterval(PTIMER);clearTimeout(PSUBT);clearTimeout(PWAIT);if(PLAYER){try{PLAYER.pause();PLAYER.unload();
 PLAYER.detachMediaElement();PLAYER.destroy()}catch(e){}PLAYER=null}}
function startPlayer(url,restart){stopPlayer();const v=$('#pv');let sid=null;
 if(subsOn()){sid=Math.random().toString(36).slice(2,12);url+='&sid='+sid}
 subsTrack();url=new URL(url,location.href).href;  // der Worker braucht eine volle Adresse
 PLAYER=mpegts.createPlayer({type:'mpegts',isLive:true,url},{enableWorker:true,lazyLoad:false,liveBufferLatencyChasing:false});
 v.autoplay=false;PLAYER.attachMediaElement(v);PLAYER.load();
 PLAYER.on(mpegts.Events.ERROR,(t,d)=>{$('#pmsg').textContent=L('pl.aborted',{err:t+(d?': '+d:'')})});
 // erst abspielen, wenn pbuf() Sekunden im Puffer sind (höchstens 10 s warten) – fängt kurze Aussetzer ab
 const go=()=>v.play().catch(err=>{if(POPUP&&err&&err.name=='NotAllowedError'&&!v.muted)return popupMutedStart(v);
  $('#pmsg').textContent=L('pl.tap')}),t0=Date.now();
 const want=url.includes('/api/play-rec')?Math.min(pbuf(),1):pbuf();  // Aufnahmen: Datei stockt nicht, Spulen soll flott bleiben
 const wait=()=>{if(PLAYER===null||$('#pv')!==v)return;const b=v.buffered,ahead=b.length?b.end(b.length-1)-v.currentTime:0;
  if(ahead>=want||Date.now()-t0>10000)go();else PWAIT=setTimeout(wait,150)};
 if(want>0)wait();else go();
 PLAYER._restart=restart;if(sid)PSUBT=setTimeout(()=>pollSubs(sid),3000)}
// Qualität nur für diese Wiedergabe (PQ); beim Schließen gilt wieder die gemerkte aus den Einstellungen
let PQ=null;
const pq=()=>PQ||quality();
const qualSel=()=>(QUALS||[]).length<2?'':`<select id="pqsel" title="${L(
 'pl.q_tip')}" onchange="PQ=this.value;if(PLAYER&&PLAYER._restart)PLAYER._restart()">
 ${QUALS.map(x=>`<option value="${esc(x.profile)}" ${x.profile==pq()?'selected':''}>${esc(x.name)}</option>`).join('')}</select>`;
// Vollbild und Zoom: Vollbild bekommt der ganze Bildbereich (.pwrap), nicht nur das Video – so bleiben die
// eigenen Knöpfe sichtbar. „Füllen“ (object-fit: cover) schneidet das Bild auf die Bildschirmform zu: auf
// breiten Bildschirmen fallen dann die mitgesendeten Balken oben/unten weg und die Seiten sind nicht mehr schwarz.
// Zoom: 'fit' (einpassen), 'fill' (füllen) oder eine Zahl – stufenlos über den Regler, Faktor bezogen auf
// das eingepasste Bild (1 = einpassen). Ein Klick auf den Zoom-Knopf: einpassen → füllen → Regler → einpassen.
// Bei einer Zahl wird das Video-Element selbst größer als der Bildbereich und mittig ausgerichtet (der Rest ist
// abgeschnitten). Die Steuerleiste des Browsers würde dabei aus dem Bild rutschen – deshalb ist sie dann aus,
// Pause und Ton gibt es oben rechts.
let PZ='fit',PZS=false,PZT=null;  // PZS: Regler sichtbar
// Drehen (0/90/180/270°), falls die automatische Drehung des Handys nicht greift – je Gerät gemerkt. Gedreht wird das
// Video-Element selbst (Breite und Höhe vertauscht); die Steuerleiste des Browsers ist dann aus wie beim Zoom.
let PROT=+(localStorage.getItem('prot')||0)||0;
// Wischen im Bild (Touch): rechte Hälfte hoch/runter = Lautstärke, linke = Helligkeit (Filter auf dem Video, nur für
// diese Wiedergabe). Richtung und Hälfte gelten im gedrehten Bild (PROT). Erst ab 10 px in Längsrichtung wird es eine
// Geste – sonst bleibt alles beim Alten (Tippen, Seite scrollen).
let PBR=1;
function pGestures(w){let g=null;
 const vec=(dx,dy)=>{const r=PROT*Math.PI/180,c=Math.cos(r),s=Math.sin(r);return [dx*c+dy*s,-dx*s+dy*c]};  // Bildschirm → Bild
 w.addEventListener('touchstart',e=>{const t=e.touches[0];g=null;
  if(e.touches.length!=1||e.target.closest('.pctl,.pchl,.pchp,button,input'))return;
  const b=w.getBoundingClientRect(),[cx]=vec(t.clientX-b.left-b.width/2,t.clientY-b.top-b.height/2),v=$('#pv');
  g={x:t.clientX,y:t.clientY,vol:cx>0,start:cx>0?(v.muted?0:v.volume):PBR,on:false,len:PROT%180?b.width:b.height}},{passive:true});
 w.addEventListener('touchmove',e=>{if(!g)return;const t=e.touches[0],[dx,dy]=vec(t.clientX-g.x,t.clientY-g.y);
  if(!g.on){if(Math.abs(dy)<10)return;if(Math.abs(dx)>Math.abs(dy)){g=null;return}g.on=true}
  if(e.cancelable)e.preventDefault();const d=-dy/(g.len*.8),v=$('#pv');
  if(g.vol){const x=Math.max(0,Math.min(1,g.start+d));v.volume=x;v.muted=x==0;pGest('🔊',x)}
  else{PBR=Math.max(.2,Math.min(2,g.start+d*1.5));v.style.filter=PBR==1?'':`brightness(${PBR})`;pGest('☀',PBR/2)}},{passive:false});
 w.addEventListener('touchend',e=>{if(g&&g.on){if(e.cancelable)e.preventDefault();  // kein Klick danach (sonst Pause)
  setTimeout(()=>{const o=$('#pgest');if(o)o.classList.remove('on')},700)}g=null},{passive:false});
 // Pause nur bei einem Tipp/Klick in die Bildmitte; sonst nur die Knöpfe zeigen. Die Leiste des Browsers unten
 // (Abspielen, Zeitleiste) bleibt bedienbar. Doppelklick (Vollbild) löst keine Pause aus.
 let tap=null;
 w.addEventListener('click',e=>{const v=$('#pv');if(e.target!==v)return;const b=w.getBoundingClientRect();
  if(v.controls&&e.clientY>b.bottom-56)return;
  e.preventDefault();e.stopPropagation();clearTimeout(tap);pControls();
  const cx=(e.clientX-b.left)/b.width,cy=(e.clientY-b.top)/b.height;
  if(Math.abs(cx-.5)<.2&&Math.abs(cy-.5)<.2)tap=setTimeout(pPlay,250)},true);
 w.addEventListener('dblclick',()=>clearTimeout(tap),true)}
function pGest(icon,frac){const w=$('#pwrap');if(!w)return;let o=$('#pgest');
 if(!o){o=document.createElement('div');o.id='pgest';o.className='pgest';w.append(o)}
 const pct=icon=='☀'?Math.round(PBR*100):Math.round(frac*100);
 o.innerHTML=`<b>${icon} ${pct} %</b><span><span style="width:${Math.min(100,frac*100).toFixed(0)}%"></span></span>`;o.classList.add('on')}
function pRotate(){PROT=(PROT+90)%360;localStorage.setItem('prot',PROT);pZoomState();pControls()}
// Faktor, um den das eingepasste Bild wachsen muss, bis es die ganze Fläche füllt
function zFill(){const w=$('#pwrap'),v=$('#pv');if(!w||!v||!v.videoWidth)return 1.33;
 const W=w.clientWidth,H=w.clientHeight,a=PROT%180?v.videoHeight/v.videoWidth:v.videoWidth/v.videoHeight,fw=Math.min(W,H*a),fh=fw/a;return Math.max(W/fw,H/fh)}
function pZoom(){if(PZ=='fit'&&!PZS)PZ='fill';else if(!PZS){PZS=true;PZ=zFill()}else{PZ='fit';PZS=false}pZoomState();pControls()}
function pZoomSet(z){z=Math.round(Math.max(1,Math.min(4,z))*100)/100;PZ=z<=1?'fit':z;pZoomState();pControls()}
function pZoomState(){const w=$('#pwrap'),b=$('#pzb'),v=$('#pv');if(!w)return;const num=typeof PZ=='number';
 w.classList.toggle('zfill',PZ=='fill');w.classList.toggle('zcustom',num||!!PROT);
 if(v)v.controls=!num&&!PROT;pZoomApply();
 const rb=$('#prot');if(rb)rb.textContent='⟳'+(PROT?' '+PROT+'°':'');
 const box=$('#pzs');if(box){box.hidden=!PZS;const z=num?PZ:PZ=='fill'?zFill():1;$('#pzr').value=z;$('#pzv').textContent=Math.round(z*100)+' %'}
 if(b){b.textContent=PZS?'⤡ '+L('pl.z_fit'):PZ=='fill'?'🔍 '+L('pl.z_more'):'⤢ '+L('pl.z_fill');b.title=L('pl.z_tip')}
 const pp=$('#ppp'),mu=$('#pmu');if(v&&pp){pp.textContent=v.paused?'▶':'⏸';mu.textContent=v.muted?'🔇':'🔊'}}
function pZoomApply(){const w=$('#pwrap'),v=$('#pv');if(!w||!v)return;const fs=fsEl()===w,num=typeof PZ=='number';
 if(!num&&!PROT){w.style.height='';Object.assign(v.style,{position:'',width:'',height:'',left:'',top:'',maxHeight:'',transform:''});return}
 const rot=PROT%180!=0,a0=v.videoWidth?v.videoWidth/v.videoHeight:16/9,a=rot?1/a0:a0,z=num?PZ:1;
 const W=w.clientWidth,H=fs?w.clientHeight:Math.min(W/a,POPUP?innerHeight-190:innerHeight*.7);
 w.style.height=fs?'':H+'px';  // Bildbereich behält seine Größe, auch wenn das Video größer wird
 const bw=(rot?H:W)*z,bh=(rot?W:H)*z;  // vor dem Drehen: Breite und Höhe vertauscht
 Object.assign(v.style,{position:'absolute',maxHeight:'none',width:bw+'px',height:bh+'px',left:(W-bw)/2+'px',top:(H-bh)/2+'px',
  transform:PROT?`rotate(${PROT}deg)`:''})}
addEventListener('resize',()=>{if($('#pwrap'))pZoomApply()});
function pPlay(){const v=$('#pv');if(v){v.paused?v.play():v.pause();setTimeout(pZoomState,50)}}
function pMute(){const v=$('#pv');if(v){v.muted=!v.muted;pZoomState()}}
function pFull(){const w=$('#pwrap');if(!w)return;if(fsEl())(document.exitFullscreen||document.webkitExitFullscreen).call(document);
 else{const r=(w.requestFullscreen||w.webkitRequestFullscreen).call(w);if(r&&r.catch)r.catch(err=>msg(L('fs.failed',{err:err.message})))}}
// Knöpfe im Vollbild nach kurzer Zeit ausblenden, bei Bewegung wieder zeigen
function pControls(){const w=$('#pwrap');if(!w)return;w.classList.add('show');clearTimeout(PZT);PZT=setTimeout(()=>w.classList.remove('show'),2500)}
document.addEventListener('keydown',e=>{if(!$('#pwrap')||!$('#dlg').open||/INPUT|SELECT|TEXTAREA/.test(e.target.tagName))return;
 if(e.key=='Escape'&&$('#pchp')){$('#pchp').remove();e.preventDefault();return}
 if(zapKey(e)){e.preventDefault();return}
 if(e.key=='z'||e.key=='Z'){pZoom();e.preventDefault()}else if(e.key=='f'||e.key=='F'){pFull();e.preventDefault()}
 else if((e.key=='+'||e.key=='-')&&!(PCUR&&PCUR.live)){const z=typeof PZ=='number'?PZ:PZ=='fill'?zFill():1;PZS=true;pZoomSet(z+(e.key=='+'?.05:-.05));e.preventDefault()}});
document.addEventListener('fullscreenchange',()=>{const w=$('#pwrap');if(w){w.classList.toggle('isfs',fsEl()===w);pZoomApply()}});
function playerDialog(title,sub,extra){dialog(`<h2 style="margin:0 90px 2px 0">${esc(title)}</h2><div class="muted">${esc(sub)}</div>
 <div class="pwrap" id="pwrap" onmousemove="pControls()" ontouchstart="pControls()"><video id="pv" controls controlslist="nofullscreen" playsinline autoplay ondblclick="event.preventDefault();pFull()"></video>
  <button class="b sec pchl" id="pchl" onclick="event.stopPropagation();chPanel()" title="${L('pl.chlist_tip')}" hidden>☰</button>
  <div class="pctl"><div class="pbtns"><button class="b sec prec" onclick="pRec()" hidden></button><button class="b sec zc" id="ppp" onclick="pPlay()">⏸</button><button class="b sec zc" id="pmu" onclick="pMute()">🔊</button>
   <button class="b sec" id="pzb" onclick="pZoom()"></button><button class="b sec" id="prot" onclick="pRotate()" title="${L(
    'pl.rot_tip')}">⟳</button><button class="b sec" onclick="pFull()" title="${L(
    'pl.fs_tip')}">⛶</button>${POPUP?'':`<button class="b sec" onclick="pPopout()" title="${L('pl.popout_tip')}">⧉</button>`}</div>
   <div class="pzs" id="pzs" hidden><input type="range" id="pzr" min="1" max="4" step="0.01" oninput="pZoomSet(+this.value)" title="${L(
    'pl.z_slider')}"><span id="pzv"></span></div></div></div>${extra||''}
 <p class="muted small" id="pmsg">${L('pl.loading')}</p>`);pZoomState();
 ['play','pause','volumechange','loadedmetadata'].forEach(ev=>$('#pv').addEventListener(ev,pZoomState));
 PBR=1;pGestures($('#pwrap'));
 $('#dlg').addEventListener('close',()=>{stopPlayer();shEnd(PKEEP);PKEEP=false;PQ=null;PZ='fit';PZS=false;if(POPUP)window.close();else PCUR=null},{once:true});
 if(POPUP)document.title=title}
// In eigenem Browserfenster weiterschauen: das Hauptfenster bleibt bedienbar. Aufnahmen laufen an derselben
// Stelle weiter. Ein neuer Aufruf ersetzt das vorige Player-Fenster (gleicher Name); der Zeitstempel in der
// Adresse sorgt dafür, dass es neu lädt und nicht nur den Hash wechselt.
// Der Zustand geht mit: Qualität, Zoom, Ton, Lautstärke und – nur bei Aufnahmen – Stelle und Pause. Live bleibt live.
let PKEEP=false;
function pPopout(){if(!PCUR)return;const v=$('#pv'),o=new URLSearchParams({w:Date.now()});let h;
 if(PCUR.live){h='play/'+PCUR.live;if(PSH){o.set('c',PSH.c);if(!PSH.live)o.set('sh',Math.floor(shPos()))}}else{const t=Math.floor(POFF+(v?v.currentTime:0));PLAST.t=t;h='playrec/'+PCUR.rec+'/'+t;if(v&&v.paused)o.set('p',1)}
 if(PQ)o.set('q',PQ);if(PZ!='fit')o.set('z',PZ);
 if(v){if(v.muted)o.set('m',1);if(v.volume<1)o.set('v',v.volume.toFixed(2))}
 const w=window.open('/?'+o+'#'+h+'/popup','tvh-player','popup,width=1024,height=680');
 if(!w)return msg(L('pl.popout_blocked'));PKEEP=true;$('#dlg').close()}

// zap: im offenen Player umschalten, ohne ihn neu aufzubauen – Vollbild, Zoom, Qualität und Ton bleiben
async function playLive(uuid,zap){await qualities();
 const c=(LIVE&&LIVE.channels.find(x=>x.uuid==uuid))||(EPG&&EPG.channels.find(x=>x.uuid==uuid))||(S&&S.channels.find(x=>
  x.uuid==uuid))||{name:L('common.channel')};
 const bar=`<button class="b sec prec" onclick="pRec()" hidden></button>${qualSel()}<button class="b sec" onclick="playLive('${uuid}',true)">${L('pl.reload')}</button>
  <a class="b sec" style="text-decoration:none" href="${playHref(uuid,pq())}" onclick="pToVlc(event,this,'${uuid}')">${L('pl.vlc')}</a>
  <button class="b sec" onclick="ttFromPlayer('${uuid}','${esc(c.name).replace(/'/g,'')}')">${L('common.teletext')}</button>${subsBtn(
  )}<span class="muted small zaphint">${L('pl.zap_tip')}</span>`;
 if(zap&&$('#pwrap')&&$('#plbar')&&PCUR&&PCUR.live){$('#dlg h2').textContent=c.name;$('#plbar').innerHTML=bar;
  if(POPUP)document.title=c.name;$('#pmsg').className='muted small';$('#pmsg').textContent=L('pl.loading')}
 else playerDialog(c.name,'Live',`${shBar()}<div class="bar" id="plbar" style="margin:8px 0 0">${bar}</div><div class="plepg" id="plepg"></div>`);
 plEpg(uuid);
 PCUR={live:uuid};pRecState();if($('#pchl'))$('#pchl').hidden=false;
 // erst fragen, ob es geht – den Fehlertext des Streams selbst kann der Player nicht lesen
 try{await api('/api/live-check?uuid='+uuid+(PSH?'&c='+PSH.c:''))}catch(e){if($('#pmsg')&&PCUR&&PCUR.live==uuid){stopPlayer();
  $('#pmsg').className='alert';$('#pmsg').textContent=e.message}return}
 if(!PCUR||PCUR.live!=uuid)return;  // inzwischen weitergeschaltet
 startPlayer(`/api/play-live?uuid=${uuid}&q=${encodeURIComponent(pq())}`,()=>playLive(uuid,true));shBegin(uuid);
 $('#pv').addEventListener('playing',()=>$('#pmsg').textContent='',{once:true})}

// Zurückspulen im Live-Player (shift.py): Sobald ein Sender läuft, lässt das Tool TVHeadend den Timeshift-Puffer dafür
// anlegen. Live kommt das Bild wie immer; erst beim Zurückspulen – oder nach einer Pause über SHPAUSE Sekunden, die der
// Browser nicht mehr zuverlässig aufhebt – wird aus dem Puffer gespielt. Alle Zeiten sind Uhrzeiten (Sekunden).
const SHPAUSE=45,SHLIVE=5;
let PSH=null;  // {c, uuid, active, from, off: Uhr des Servers − unsere, base: Uhrzeit bei currentTime 0, live, paused}
const shNow=()=>Date.now()/1000+(PSH?PSH.off:0);
const shPos=()=>{const v=$('#pv');return PSH&&PSH.base&&v?PSH.base+v.currentTime:shNow()};
const shBar=()=>`<div class="pbar shbar" id="shbar" hidden><button class="b sec sm" onclick="shJump(-300)">−5 min</button><button class="b sec sm" onclick="shJump(-30)">−30 s</button>
 <span id="shtime"></span><span class="pseekw"><input type="range" id="shseek" step="1" min="0" max="1" value="1" title="${L('sh.tip')}"></span>
 <button class="b sec sm" onclick="shJump(30)">+30 s</button><button class="b sec sm" id="shlive" onclick="shSeek(Infinity)" title="${L('sh.live_tip')}">● Live</button></div>`;
function shBegin(uuid){clearInterval(PSH&&PSH.timer);
 const c=PSH?PSH.c:POPQ.get('c')||Math.random().toString(36).slice(2,12).padEnd(10,'0');
 const P=PSH={c,uuid,active:false,from:null,off:0,base:null,live:true,paused:null};if($('#shbar'))$('#shbar').hidden=true;
 const s=$('#shseek');if(s&&!s.dataset.on){s.dataset.on=1;
  s.addEventListener('input',()=>{s.dataset.drag='1';$('#shtime').textContent=shClock(PSH.from+ +s.value)});
  s.addEventListener('change',()=>{s.dataset.drag='';shSeek(PSH.from+ +s.value)})}
 const v=$('#pv');if(!v._sh){v._sh=1;v.addEventListener('pause',()=>{if(PSH&&PLAYER)PSH.paused=Date.now()});
  v.addEventListener('play',()=>{const p=PSH&&PSH.paused;if(PSH)PSH.paused=null;
   if(p&&PSH.active&&PSH.from&&Date.now()-p>SHPAUSE*1000)shSeek(shPos())})}
 v.addEventListener('playing',async()=>{if(PSH!==P)return;P.base=shNow()-1-v.currentTime;
  let r;try{r=await api('/api/shift-start',{c,uuid})}catch(e){return}
  if(PSH!==P||!PCUR||PCUR.live!=uuid){return}shTake(r);
  if(r.active)P.timer=setInterval(async()=>{shDraw();if(++P.n%5)return;try{const x=await api('/api/shift?c='+c);if(PSH===P)shTake(x)}catch(e){}},1000);
  if(POPQ.get('sh')&&P.from){const t=+POPQ.get('sh');POPQ.delete('sh');shSeek(t)}},{once:true});P.n=0}
function shTake(r){PSH.active=r.active&&r.uuid==PSH.uuid;if(r.now)PSH.off=r.now-Date.now()/1000;PSH.from=r.from||null;
 if(!PSH.active){clearInterval(PSH.timer)}shDraw()}
const shClock=t=>new Date(t*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'});
function shDraw(){const b=$('#shbar'),s=$('#shseek');if(!b||!PSH)return;b.hidden=!(PSH.active&&PSH.from&&shNow()-PSH.from>10);if(b.hidden)return;
 const len=Math.floor(shNow()-PSH.from),t=shPos();s.max=len;$('#shlive').classList.toggle('on',PSH.live&&!$('#pv').paused);
 if(!s.dataset.drag){s.value=PSH.live&&!$('#pv').paused?len:t-PSH.from;$('#shtime').textContent=shClock(t)}}
function shJump(d){shSeek(shPos()+d)}
// t: Uhrzeit, ab der es weitergeht; am Ende des Puffers wieder live
function shSeek(t){if(!PSH||!PCUR||!PCUR.live)return;const P=PSH,v=$('#pv'),q=encodeURIComponent(pq());P.paused=null;
 P.live=!P.active||!P.from||t>=shNow()-SHLIVE;$('#pmsg').className='muted small';$('#pmsg').textContent=P.live?L('pl.loading'):L('sh.loading',{t:shClock(Math.max(P.from,t))});
 if(P.live){P.base=null;startPlayer(`/api/play-live?uuid=${P.uuid}&q=${q}`,()=>shSeek(Infinity))}
 else{P.base=t=Math.max(P.from+1,t);startPlayer(`/api/play-shift?c=${P.c}&t=${t.toFixed(1)}&q=${q}`,()=>shSeek(shPos()))}
 v.addEventListener('playing',()=>{if(PSH!==P)return;$('#pmsg').textContent='';if(P.live)P.base=shNow()-1-v.currentTime;shDraw()},{once:true});shDraw();pRecState()}
// keep: das Player-Fenster übernimmt den Puffer
function shEnd(keep){const P=PSH;PSH=null;if(!P)return;clearInterval(P.timer);
 if(!keep)fetch('/api/shift-stop',{method:'POST',keepalive:true,body:JSON.stringify({c:P.c})}).catch(()=>{})}
addEventListener('pagehide',()=>{if(PSH)shEnd()});

// Aufnahmeknopf im Live-Player (unter dem Bild; im Vollbild oben im Bild): gilt für die Sendung, die gerade zu sehen ist.
// Laufende: mit Nachfrage wie überall; zurückgespult in eine schon beendete: ganz aus dem Timeshift speichern.
let PREC=null,PRECT=null;
const pRecEvent=()=>api(`/api/live-event?ch=${PCUR.live}&t=${PSH&&PSH.uuid==PCUR.live&&!PSH.live?Math.floor(shPos()):''}`);
const pSay=(t,ok)=>fsEl()&&$('#pwrap')?posdShow(null,t):msg(t,ok);
function pRecDraw(){const on=PREC&&PREC.rec;document.querySelectorAll('.prec').forEach(b=>{b.hidden=!PREC||!PREC.eventId;
 b.disabled=!!on;b.classList.toggle('on',!!on);b.innerHTML='<span class="rdot">●</span> '+esc(L(!on?'ev.record':PREC.ended?'pl.rec_saved':'pl.rec_on'));b.title=PREC&&PREC.title||''})}
async function pRecState(){clearTimeout(PRECT);if(!PCUR||!PCUR.live||!$('#pwrap')){PREC=null;return}
 const u=PCUR.live;if(PREC&&PREC.channelUuid!=u)PREC=null;pRecDraw();
 let r=null;try{r=await pRecEvent()}catch(e){}
 if(!PCUR||PCUR.live!=u)return;if(r)PREC=r;pRecDraw();clearTimeout(PRECT);PRECT=setTimeout(pRecState,20000)}
async function pRec(){const u=PCUR&&PCUR.live;if(!u)return;const lock=x=>document.querySelectorAll('.prec').forEach(b=>b.disabled=x);lock(true);
 try{const e=await pRecEvent();  // frisch: seit dem letzten Nachsehen kann die nächste Sendung begonnen haben
  if(!e.eventId||e.rec)return pRecState();
  if(e.ended){await api('/api/timeshift-save',{event:e.eventId,ch:u,start:e.start});pSay(L('ts.saved',{t:e.title}),true)}
  else{const front=await recAsk(u,e.start,e.stop);if(front===null)return lock(false);
   const r=await api('/api/record',{event:e.eventId,config:'',front});liveRec(e);
   if(r.conflict)pSay(L('up.planned',{t:e.title})+'\n\n⚠ '+conflictText(r)+'\n'+r.conflict.titles.join(', '));
   else if(front)pSay(L(r.front?'ts.rec_ok':'ts.rec_gone',{t:e.title}),!!r.front);else pSay(L('pl.rec_started',{t:e.title}),true)}
  if(PCUR&&PCUR.live==u){PREC={...e,rec:true};pRecDraw();clearTimeout(PRECT);PRECT=setTimeout(pRecState,5000)}
 }catch(err){lock(false);pSay(err.message)}}

// Auf dem Handy (schmal, nicht im Vollbild ist unter dem Bild Platz): die kommenden Sendungen des Senders mit
// Aufnehmen/Erinnern; beim Umschalten neu. Ältere Antworten nach schnellem Umschalten werden verworfen.
let PLEPGSEQ=0,PLEPGR=[];
async function plEpg(uuid){const box=$('#plepg');if(!box)return;const seq=++PLEPGSEQ;
 if(!matchMedia('(max-width: 760px)').matches){box.innerHTML='';return}
 box.innerHTML=`<p class="muted small">${L('live.loading')}</p>`;let r;
 try{r=await api('/api/epg-channel?uuid='+uuid)}catch(e){if(seq===PLEPGSEQ&&$('#plepg'))$('#plepg').innerHTML='';return}
 if(seq!==PLEPGSEQ||!$('#plepg'))return;PLEPGR=r.events;
 $('#plepg').innerHTML=PLEPGR.length?plRows(PLEPGR.slice(0,30))+(PLEPGR.length>30?
  `<button class="b sec" onclick="this.outerHTML=plRows(PLEPGR.slice(30))">${L('pl.more_events')}</button>`:''):
  `<p class="muted">${L('live.ch_none')}</p>`;
 const evs=PLEPGR;evPosters(evs,()=>seq===PLEPGSEQ&&!!$('#plepg')&&PLEPGR===evs)}
// Kompakt (höchstens zwei Zeilen): Bild, Zeit und Titel, darunter klein der Untertitel; Aufnehmen und Erinnern nur als
// Symbol. Kein Detailfenster (es würde den Player ersetzen).
const remIco=id=>REM.some(r=>r.eventId==id)?'🔕':'🔔';
// details: Klick auf die Sendung öffnet die Details (Senderansicht in Live-TV – nicht im Player)
function plRows(evs,details){const days={},now=Date.now()/1000;evs.forEach(e=>(days[dkey(e.start)]??=[]).push(e));
 return Object.values(days).map(d=>`<section class="evday"><h3>${esc(wday(d[0].start))}</h3><table class="plc">${d.map(e=>`<tr data-s="${e.start}"${e.fav?' class="fav"':''}${favTip(
  e)}${details?` onclick="if(!event.target.closest('.acts'))showEvent(${evArgs(e)})" style="cursor:pointer"`:''}><td class="evt th"${e.poster_key?` data-pk="${esc(e.poster_key)}"`:''}>${e.poster?evThumb(e.poster):''}<div class="l1"><b>${hm(
  e.start)}</b> ${e.planned?'<span class="dot"></span>':''}${e.fav?'<span class="favstar">★</span> ':''}${esc(e.title)}${seTag(e)}</div>${
  e.subtitle&&e.subtitle!=e.title?`<div class="l2">${esc(e.subtitle.split('\n')[0])}</div>`:''}</td><td class="acts">${e.planned?
  `<span class="tag ok" title="${L('ar.preview_planned')}">●</span>`:`<button class="b sm ico" data-ico="1" title="${L(
  'ev.record')}" ${recData(e)} onclick="quickRecord(${e.eventId},this)">⏺</button>`}${e.start>now?`<button class="b sec sm ico" data-ico="1" title="${esc(
  remLabel(e.eventId))}" onclick="quickRemind(${e.eventId},this)">${remIco(e.eventId)}</button>`:''}</td></tr>`).join('')}</table></section>`).join('')}
// Umschalten im Live-Player wie am Fernseher: Kanalnummer eintippen (nach 2 s oder mit Enter, Backspace löscht,
// Escape bricht ab) oder + / − für den nächsten / vorherigen Sender der gewählten Senderliste. Danach 5 s unten im
// Bild: Sender, laufende Sendung und wie weit sie ist.
const ZAP={digits:'',t:null,step:null,target:null,osd:null,at:0};
async function zapList(){if(!LIVE||Date.now()-ZAP.at>60000){try{LIVE=await api('/api/live');ZAP.at=Date.now()}catch(e){}}
 return LIVE?LIVE.channels:[]}
function zapKey(e){if(!PCUR||!PCUR.live||e.ctrlKey||e.altKey||e.metaKey)return false;const k=e.key;
 if(/^[0-9]$/.test(k)){if(ZAP.digits.length<4)ZAP.digits+=k;zapNum();clearTimeout(ZAP.t);ZAP.t=setTimeout(zapGo,2000);return true}
 if(ZAP.digits){if(k=='Enter'){clearTimeout(ZAP.t);zapGo();return true}
  if(k=='Backspace'){ZAP.digits=ZAP.digits.slice(0,-1);zapNum();clearTimeout(ZAP.t);if(ZAP.digits)ZAP.t=setTimeout(zapGo,2000);return true}
  if(k=='Escape'){clearTimeout(ZAP.t);ZAP.digits='';zapNum();return true}}
 if(k=='+'||k=='-'){zapStep(k=='+'?1:-1);return true}
 return false}
function zapEl(id,cls){const w=$('#pwrap');if(!w)return null;let o=$('#'+id);
 if(!o){o=document.createElement('div');o.id=id;o.className=cls;w.append(o)}return o}
function zapNum(){const o=zapEl('pnum','pnum');if(o){o.textContent=ZAP.digits?ZAP.digits+'_':'';o.hidden=!ZAP.digits}}
async function zapGo(){const n=+ZAP.digits;ZAP.digits='';zapNum();if(!n)return;
 const c=(await zapList()).find(x=>+x.number===n);
 if(!c)return posdShow(null,L('pl.no_channel',{n}));
 posdShow(c);if(PCUR&&c.uuid!=PCUR.live)playLive(c.uuid,true)}
async function zapStep(d){const fl=chFilter(await zapList()).filter(x=>x.number);if(!fl.length||!PCUR)return;
 const i=fl.findIndex(x=>x.uuid==(ZAP.target||PCUR.live)),c=fl[((i<0?(d>0?-1:0):i)+d+fl.length)%fl.length];
 ZAP.target=c.uuid;posdShow(c);clearTimeout(ZAP.step);  // mehrmals drücken: erst nach dem letzten umschalten
 ZAP.step=setTimeout(()=>{ZAP.target=null;if(PCUR&&c.uuid!=PCUR.live)playLive(c.uuid,true)},600)}
// Verborgenes Menü oben links im Live-Player: die Sender der gewählten Senderliste mit Logo und laufender Sendung
// (samt Fortschritt); ein Klick schaltet um. Schließen: nochmal ☰, Klick daneben oder Escape.
async function chPanel(){const w=$('#pwrap');if(!w)return;if($('#pchp'))return $('#pchp').remove();
 const p=document.createElement('div');p.id='pchp';p.className='pchp';p.onclick=e=>e.stopPropagation();
 p.innerHTML=`<div class="pchi muted">${L('common.loading')}</div>`;w.append(p);
 const close=e=>{if(!p.isConnected)return;if(e.target.closest&&e.target.closest('#pchl'))return;p.remove()};
 setTimeout(()=>document.addEventListener('click',close,{once:true}),0);
 const list=chFilter(await zapList()),now=Date.now()/1000;if(!p.isConnected)return;
 p.innerHTML=list.map(c=>{const n=c.now,pc=n?Math.min(100,Math.max(0,(now-n.start)/(n.stop-n.start)*100)):0;
  return `<a class="pchi${PCUR&&c.uuid==PCUR.live?' on':''}" onclick="chPick('${c.uuid}')"><span class="n">${c.number||''}</span>${c.icon?
   `<img src="${c.icon}" alt="" loading="lazy">`:'<i></i>'}<span class="t"><b>${esc(c.name)}</b>${n?`<small>${esc(n.title)}</small>
   <span class="pb"><span style="width:${pc.toFixed(1)}%"></span></span>`:''}</span></a>`}).join('')||
  `<div class="pchi muted">${L('pl.chlist_empty')}</div>`;
 const on=p.querySelector('.on');if(on)on.scrollIntoView({block:'center'})}
function chPick(u){if($('#pchp'))$('#pchp').remove();const c=LIVE&&LIVE.channels.find(x=>x.uuid==u);
 if(c)posdShow(c);if(PCUR&&u!=PCUR.live)playLive(u,true)}
function posdShow(c,text){const o=zapEl('posd','posd');if(!o)return;const n=c&&c.now,now=Date.now()/1000;
 o.innerHTML=c?`<div class="posdt"><b>${c.number?c.number+' ':''}${esc(c.name)}</b>${n?' · '+esc(n.title):''}</div>${n?
  `<div class="prog"><div style="width:${Math.min(100,Math.max(0,(now-n.start)/(n.stop-n.start)*100)).toFixed(1)}%"></div></div>
  <div class="posdz"><span>${hm(n.start)}</span><span>${hm(n.stop)} · ${L('pl.osd_left',{n:Math.max(0,Math.round(
   (n.stop-now)/60))})}</span></div>`:''}`:`<div class="posdt"><b>${esc(text)}</b></div>`;
 o.classList.add('on');clearTimeout(ZAP.osd);ZAP.osd=setTimeout(()=>o.classList.remove('on'),5000)}

// Weiterschauen: Der Stand wird in TVHeadend gespeichert (playposition/playcount – wie bei Kodi), alle 30 s,
// beim Schließen und am Ende (ab 95 % gilt die Aufnahme als angesehen). Ohne Startzeit geht es dort weiter.
let PLAST={uuid:null,t:0,saved:0};
// Werbeblöcke (comskip, siehe recordings.js) als rote Abschnitte über der Zeitleiste. Hat die Aufnahme
// Schnittmarken (marks.js), gelten nur diese: übersprungen wird dann auch alles vor dem Beginn und nach dem Ende.
// Marken für die Wiedergabe: so, wie geschnitten wird (auf den I-Bildern, vom Server als snap berechnet)
const recMarks=u=>typeof MARKS=='object'&&MARKS[u]&&(MARKS[u].snap||MARKS[u]);
// Länge der Datei: aus der Werbesuche, sonst geschätzt – Aufnahmezeit samt Vor-/Nachlauf minus ~30 s Aufwärmzeit
const recDur=r=>{const a=typeof adOf=='function'&&adOf(r.uuid),span=(r.stop_real||r.stop)-(r.start_real||r.start);
 return Math.max(60,a&&a.duration?a.duration:span>r.stop-r.start+60?span-30:r.stop-r.start)};
// Beginn und Ende der Sendung in der Datei aus Sendersignal (r.signal), sonst aus Vor- und Nachlauf – wie
// programme_marks in marks.py
function recPad(r){const p=recPadRaw(r),a=typeof adOf=='function'&&adOf(r.uuid),ads=(a&&a.ads)||[],start=startAfterAd(p.start,ads,p.plan);return {start,end:endBeforeAd(start,p.end,ads)}}
// Werbung gleich nach dem erkannten Beginn gehört noch zur Pause davor, kurz vor dem Ende zur Pause danach – wie
// start_after_ad und end_before_ad in marks.py
const endBeforeAd=(s,e,ads)=>e==null?e:Math.min(e,...ads.filter(([a,b])=>a>(s||0)&&a<e&&b>=e-60&&b-a>e-b).map(x=>x[0]));
const startAfterAd=(s,ads,plan)=>{if(s==null)return s;const late=ads.filter(([a,b])=>a<=s+60&&b>s&&b-a>a-s),
 early=plan?ads.filter(([a,b])=>b>=s-60&&b<=s&&b-a>=60):[],x=late.length?late:early;  // plan: Signal nur nach Plan
 return x.length?Math.max(...x.map(y=>y[1])):s};
function recPadRaw(r){const dur=recDur(r),span=(r.stop_real||r.stop)-(r.start_real||r.start);let warm=span-dur;
 if(!(warm>=0&&warm<=120))warm=30;const a=(r.start-(r.start_real||r.start))-warm,b=a+(r.stop-r.start);
 const p={start:a>45?a:null,end:a+60<b&&b<dur-45?b:null,plan:a>45},s=r.signal;if(!s)return p;
 const start=s.start??p.start,plan=start!=null&&p.start!=null&&Math.abs(start-p.start)<=6&&!s.exact;if(s.end==null)return {start,end:null,plan};
 const end=Math.max(s.end,s.start!=null?s.start+r.stop-r.start:p.end||0);return {start,end:end<dur-5?end:null,plan}}
// Angesehen: 95 % der Sendung – mit Nachlauf gemessen bis zu dessen Beginn, nicht bis zum Dateiende
const recSeen=(r,t)=>{const p=recPad(r);return t>=(p.end!=null?p.end-(r.stop-r.start)*.05:recDur(r)*.95)};
// Ohne Schnittmarken: Vor- und Nachlauf sowie die erkannte Werbung überspringen (wie Marken behandelt)
const adBlocks=u=>{const m=recMarks(u),r=R(u);if(!r)return [];if(m)return markSkips(m,recDur(r));
 const p=recPad(r),ads=(typeof adOf=='function'&&adOf(u)&&adOf(u).ads)||[];
 return p.start==null&&p.end==null?ads:markSkips({start:p.start,end:p.end,ads},recDur(r))};
const adMarks=(u,dur)=>adBlocks(u).map(([x,y])=>`<i class="admark" style="left:${(x/dur*100).toFixed(
 2)}%;width:${Math.max(.3,(y-x)/dur*100).toFixed(2)}%" title="${L('ads.block',{a:hms(x),b:hms(y)})}"></i>`).join('');
async function recSavePos(uuid,t,done){const r=R(uuid);if(!r)return;t=Math.floor(t);
 if(done===undefined)done=recSeen(r,t);
 if(!done&&Math.abs(t-PLAST.saved)<5&&PLAST.uuid==uuid)return;PLAST.saved=t;
 try{const x=await api('/api/playpos',{uuid,pos:done?0:t,done});r.pos=x.pos;r.played=x.played}catch(e){warn('playpos',e)}}
// Vorschau auf der Zeitleiste: beim Überfahren ein kleines Bild über dem Zeiger, beim Ziehen groß im Player. Es lädt
// immer nur ein Bild; kommt inzwischen eine neue Stelle dazu, zählt nur die letzte.
// Im Schnittmarken-Dialog (ohne box) auch beim Ziehen nur das kleine Bild über dem Regler.
// Zuerst erscheint sofort das kleine gespeicherte Bild (previews.py), beim Verweilen während des Ziehens das scharfe.
let PPV=null;
// Gespeicherte Bilder holen (Aufbau der Datei: siehe previews.py); solange sie erst entstehen, alle 3 s den Rest
async function ppvStrip(P,uuid,s){let pos=0,buf=new Uint8Array(0);
 while(PPV===P&&s.isConnected){let r,d;try{r=await fetch(`/api/previews?uuid=${uuid}&from=${pos}`);if(!r.ok)return;d=new Uint8Array(await r.arrayBuffer())}catch(e){return}
  if(PPV!==P)return;pos+=d.length;const b=new Uint8Array(buf.length+d.length);b.set(buf);b.set(d,buf.length);let o=0;
  if(!P.step){const nl=b.indexOf(10);if(nl>=0){P.step=JSON.parse(new TextDecoder().decode(b.subarray(0,nl))).step;o=nl+1}}
  if(P.step){const v=new DataView(b.buffer);while(o+8<=b.length){const k=v.getUint32(o),n=v.getUint32(o+4);if(o+8+n>b.length)break;
   if(n)P.small.set(k,URL.createObjectURL(new Blob([b.subarray(o+8,o+8+n)],{type:'image/jpeg'})));o+=8+n}}
  buf=b.slice(o);const st=r.headers.get('X-State');if(st!='running'){P.full=st=='done';return}
  await new Promise(z=>setTimeout(z,3000))}}
// Nächstgelegenes gespeichertes Bild, höchstens eine Minute (6 Bilder) entfernt; exact: genau das zuständige
function ppvSmall(P,t){if(!P.step)return null;const k=Math.round(t/P.step);
 for(let i=0;i<=6;i++)for(const j of [k-i,k+i])if(P.small.has(j))return {url:P.small.get(j),exact:!i||P.full};return null}
function ppvInit(s,uuid,dur,box){const w=s.parentElement,tip=document.createElement('div'),big=box&&new Image();
 tip.className='ptip';tip.hidden=true;tip.innerHTML='<img alt=""><b></b>';w.append(tip);
 if(big){big.className='pbig';big.hidden=true;big.alt='';box.append(big)}
 if(PPV)PPV.small.forEach(u=>URL.revokeObjectURL(u));
 const P=PPV={busy:false,want:null,drag:false,big,tip,small:new Map(),step:0,full:false};ppvStrip(P,uuid,s);
 const load=async()=>{if(P.busy||!P.want)return;P.busy=true;const {t,drag}=P.want;P.want=null;
  const im=new Image();im.src=`/api/rec-frame?uuid=${uuid}&near=1&t=${t}`;
  try{await im.decode();if(drag&&P.drag&&!P.want){big.src=im.src;big.hidden=false}else if(!drag&&!P.want&&!tip.hidden){const i=tip.firstChild;i.src=im.src;i.hidden=false}}catch(e){}
  P.busy=false;load()};
 let wait;const ask=(t,drag)=>{const m=ppvSmall(P,t);clearTimeout(wait);P.want=null;
  if(m){const i=drag?big:tip.firstChild;i.src=m.url;i.hidden=false;if(!drag&&m.exact)return}
  P.want={t,drag};wait=setTimeout(load,drag?(m?250:0):60)};
 const hide=()=>{tip.hidden=true;if(P.want&&!P.want.drag)P.want=null};
 const show=(x,t)=>{const b=s.getBoundingClientRect(),half=Math.min(84,b.width/2);
  if(tip.hidden){tip.hidden=false;tip.firstChild.hidden=!tip.firstChild.src}
  tip.style.left=Math.max(half,Math.min(b.width-half,x))+'px';tip.lastChild.textContent=hms(t);
  const st=Math.max(2,dur/400);ask(Math.round(Math.round(t/st)*st),false)};  // gerundet: Bilder wiederverwenden
 w.addEventListener('pointermove',e=>{if(!big&&P.drag)return;if(e.pointerType!='mouse'||e.buttons||P.drag)return hide();
  const b=s.getBoundingClientRect(),x=e.clientX-b.left;show(x,Math.max(0,Math.min(1,(x-8)/(b.width-16)))*dur)});
 w.addEventListener('pointerleave',()=>{if(big||!P.drag)hide()});
 s.addEventListener('input',()=>{P.drag=true;if(!big)return show(8+(s.getBoundingClientRect().width-16)*s.value/s.max,+s.value);hide();ask(Math.min(+s.value,Math.floor(dur)-1),true)});
 // losgelassen, ohne die Stelle zu ändern (dann kommt kein change): zurück zum Film
 ['pointerup','pointercancel'].forEach(n=>s.addEventListener(n,()=>setTimeout(()=>{if(!P.seek)ppvEnd()},200)))}
// Das große Bild bleibt stehen, bis der Film an der neuen Stelle läuft
function ppvEnd(){if(!PPV)return;if(PPV.big)PPV.big.hidden=true;else if(PPV.drag)PPV.tip.hidden=true;PPV.drag=PPV.seek=false;if(PPV.want&&PPV.want.drag)PPV.want=null}
async function playRec(uuid,from){await qualities();
 // Werbeblöcke und Marken frisch holen (sonst nur geladen, wenn die Aufnahmeliste offen war – oder veraltet)
 if(from===undefined||typeof ADS=='undefined'||!ADS)await Promise.all([loadAds(),loadMarks()]);
 const r=R(uuid),dur=recDur(r);
 const resume=from===undefined&&r.pos>30&&!watched(r)?r.pos:0;POFF=from??resume;
 const mk=recMarks(uuid)||recPad(r);if(mk.start&&store('adskip')!='off'&&!resume&&!from)POFF=mk.start;  // ab dem Beginn der Sendung
 if(!($('#dlg').open&&$('#pseek')&&$('#pseek').dataset.uuid==uuid)){playerDialog(r.title,(r.subtitle?r.subtitle.split(
  '\n')[0]+' · ':'')+r.channel+' · '+fmt(r.start),
  `<div class="pbar"><span id="ptime">0:00</span><span class="pseekw">${adMarks(uuid,
   dur)}<input type="range" id="pseek" data-uuid="${uuid}" min="0" max="${dur}" step="1" value="${POFF}"></span><span>${hms(dur)}</span></div>
  <div class="bar" style="margin:6px 0 0">${qualSel(
   )}<button class="b sec" onclick="recJump('${uuid}',-300)">−5 min</button><button class="b sec" onclick="recJump('${uuid}',-30)">−30 s</button>
  <button class="b sec" onclick="recJump('${uuid}',30)">+30 s</button><button class="b sec" onclick="recJump('${uuid}',300)">+5 min</button>
  <a class="b sec" style="text-decoration:none" href="/api/playlist?uuid=${uuid}" onclick="pToVlc(event,this)">${L('pl.vlc')}</a>${subsBtn()}
  ${adBlocks(uuid).length?`<label class="chk" title="${L(recMarks(uuid)?'mk.play_tip':adOf(uuid)&&adOf(uuid).ads.length?'ads.skip_pad_tip':'pad.skip_tip')}"><input type="checkbox" ${store(
   'adskip')!='off'?'checked':''} onchange="store('adskip',this.checked?'on':'off')"> ${L(recMarks(uuid)?'mk.play':
   adOf(uuid)&&adOf(uuid).ads.length?'ads.skip_pad':'pad.skip')}</label>`:''}</div>`);
  // Nur während des Ziehens nicht nachführen – der Fokus bleibt danach am Regler, die Anzeige muss trotzdem weiterlaufen
  $('#pseek').addEventListener('change',e=>{e.target.dataset.drag='';if(PPV)PPV.seek=true;playRec(uuid,+e.target.value)});ppvInit($('#pseek'),uuid,dur,$('#pwrap'));
  PLAST={uuid,t:POFF,saved:r.pos};
   $('#dlg').addEventListener('close',()=>{if(PLAST.uuid==uuid&&PLAST.t>30)recSavePos(uuid,PLAST.t);if(cur=='rec')fillRecordings()},{once:true});
  $('#pseek').addEventListener('input',e=>{e.target.dataset.drag='1';$('#ptime').textContent=hms(+e.target.value)});
  ['pointerup','pointercancel','blur'].forEach(n=>$('#pseek').addEventListener(n,e=>e.target.dataset.drag=''));PCUR={rec:uuid}}
 $('#pmsg').textContent=L('pl.loading_from',{t:hms(POFF)});
 if(resume)$('#pmsg').innerHTML=`${L('pl.resume',{t:hms(
  resume)})} <button class="b sec sm" onclick="playRec('${uuid}',0)">${L('pl.from_start')}</button>`;
 startPlayer(`/api/play-rec?uuid=${uuid}&q=${encodeURIComponent(pq())}&t=${(+POFF).toFixed(2)}`,()=>{const v=$(
  '#pv');playRec(uuid,POFF+(v?v.currentTime:0))});
 $('#pv').addEventListener('playing',()=>{if(!resume)$('#pmsg').textContent='';else setTimeout(()=>{if($('#pmsg'))$(
  '#pmsg').textContent=''},8000)},{once:true});
 $('#pv').addEventListener('loadeddata',ppvEnd,{once:true});
 $('#pv').addEventListener('ended',()=>recSavePos(uuid,dur,true),{once:true});
 PTIMER=setInterval(()=>{const v=$('#pv');if(!v)return clearInterval(PTIMER);const t=POFF+v.currentTime,s=$('#pseek');
  if(v.currentTime>0){PLAST.t=t;if(Math.abs(t-PLAST.saved)>=30)recSavePos(uuid,t)}
  // Werbung überspringen: nur beim Hineinlaufen (nicht, wenn man selbst mitten hinein gesprungen ist)
  if(store('adskip')!='off'&&v.currentTime>2&&!s.dataset.drag){const b=adBlocks(uuid).find(([x,y])=>t>=x&&t<x+3&&y-t>5);if(
   b&&b[1]>=dur-2){clearInterval(PTIMER);v.pause();msg(L('mk.end_reached'),true);return recSavePos(uuid,dur,true)}  // Ende-Marke
   if(b){clearInterval(PTIMER);msg(L('ads.skipped',{m:Math.round((b[1]-b[0])/60)}),true);return playRec(uuid,b[1])}}
  if(!s.dataset.drag){s.value=t;$('#ptime').textContent=hms(t)}},500)}
function recJump(uuid,d){const v=$('#pv'),t=POFF+(v?v.currentTime:0)+d,r=R(uuid);playRec(uuid,Math.max(0,Math.min(t,recDur(r)-5)))}
// Direktlink #play/<Sender> (Erinnerung per ntfy): gleich abspielen
// Ein neues Fenster hatte noch keinen Klick – Browser lassen Video mit Ton dort nicht von selbst starten.
// Stumm ist immer erlaubt: so weiterspielen, und beim ersten Klick oder Tastendruck den Ton wieder einschalten.
function popupMutedStart(v){v.muted=true;v.play().then(()=>{pZoomState();if($('#punmute'))return;
 $('#pwrap').insertAdjacentHTML('beforeend',
  `<button class="b" id="punmute" style="position:absolute;left:8px;top:8px;z-index:3">🔇 ${L('pl.unmute')}</button>`);
 const on=()=>{v.muted=false;pZoomState();const b=$('#punmute');if(b)b.remove();removeEventListener('pointerdown',on,
  true);removeEventListener('keydown',on,true)};
 addEventListener('pointerdown',on,true);addEventListener('keydown',on,true)}).catch(()=>{v.muted=false;$('#pmsg').textContent=L('pl.tap')})}
// Im Player-Fenster: den Zustand aus dem Hauptfenster übernehmen (siehe pPopout)
const POPQ=new URLSearchParams(location.search);
function popupBefore(){if(POPQ.get('q'))PQ=POPQ.get('q');const z=POPQ.get('z');if(z){PZ=z=='fill'?'fill':+z||'fit';PZS=typeof PZ=='number'}}
function popupAfter(rec){const v=$('#pv');if(!v)return;if(POPQ.has('m'))v.muted=true;if(POPQ.has('v'))v.volume=Math.max(0,Math.min(1,+POPQ.get('v')));
 if(rec&&POPQ.has('p'))v.addEventListener('playing',()=>{v.pause();pZoomState()},{once:true});
 v.addEventListener('loadedmetadata',pZoomApply,{once:true});pZoomState()}
if(HASH[0]=='play'&&HASH[1])addEventListener('load',async()=>{if(POPUP){await READY;popupBefore();await playLive(HASH[1]);popupAfter(false)}
 else if(playerMode()=='intern'&&canPlayInline())playLive(HASH[1]);else location.href=playHref(HASH[1])});
// Player-Fenster für eine Aufnahme (#playrec/<Aufnahme>/<Sekunde>/popup)
if(HASH[0]=='playrec'&&HASH[1])addEventListener('load',async()=>{await READY;if(R(HASH[1])){popupBefore();await playRec(
 HASH[1],+HASH[2]||0);popupAfter(true)}else msg(L('srv.rec_not_found'))});
// Player-Fenster wird geschlossen (auch über das X des Browsers): Stand der Aufnahme noch sicher speichern
if(POPUP)addEventListener('pagehide',()=>{if(!PCUR||!PCUR.rec||PLAST.uuid!=PCUR.rec||PLAST.t<=30)return;const r=R(PCUR.rec);if(!r)return;
 const done=recSeen(r,PLAST.t);
 fetch('/api/playpos',{method:'POST',keepalive:true,body:JSON.stringify({uuid:PCUR.rec,pos:done?0:Math.floor(PLAST.t),done})}).catch(()=>{})});
