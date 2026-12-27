const API='/api';
let token=localStorage.getItem('uni_token')||'',me=null,publicNotice=null,knownNotificationIds=new Set(),page='home',rides=[],myrides=[],reqs=[],passengerReqs=[],connections=[],students=[],tt={},requestTab='received',rideFilter='All',partnerData={incoming:[],outgoing:[],partners:[]},notifications=[],recommended=[],historyData=null,findSection='rides',renderedPage='',lastSig='',refreshing=false,pendingMutations=0,mutationVersion=0;

function brandLogoHTML(){
  return `<div class="logo logo-brand" onclick="brandLogoTap(event)"><img class="logo-img" src="/static/favicon.svg?v=1" alt="UniLift"></div>`;
}

function siteBannerHTML(b){
  if(!b||!b.enabled||(!b.title&&!b.message))return '';
  const tone=b.tone==='warn'?'warn':b.tone==='success'?'success':'';
  return `<div class="site-banner ${tone}"><div>${b.title?`<strong>${esc(b.title)}</strong> `:''}<span>${esc(b.message||'')}</span></div></div>`;
}

function freePassBoxHTML(fp){
  if(!fp||!fp.enabled)return '';
  return `<div class="panel" style="margin-top:14px;border-color:rgba(45,212,191,.35);background:rgba(45,212,191,.07);padding:14px">
    <div style="font-size:11px;font-weight:800;letter-spacing:1px;text-transform:uppercase;color:var(--accent)">FREE PASS ACTIVE</div>
    <div class="muted" style="font-size:12px;margin:4px 0 10px">${esc(fp.note||'Temporary no-login access is currently enabled by the owner.')}</div>
    <input id="freePassName" type="text" maxlength="60" placeholder="Your name (optional)" style="margin-bottom:8px">
    <button type="button" class="btn soft" style="width:100%" onclick="enterFreePass()">${esc(fp.label||'Continue with Free Pass (No Login)')} ↗</button>
  </div>`;
}

async function enterFreePass(){
  const nameVal=($('#freePassName')?.value||'').trim()||'Guest';
  try{
    await api('/free-pass/enter',{method:'POST',body:JSON.stringify({name:nameVal})});
    token='';
    localStorage.removeItem('uni_token');
    page='home';
    await boot();
  }catch(err){
    toast(err.message||'Free Pass is unavailable.');
  }
}

const days=['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const encArg=s=>encodeURIComponent(String(s??'')).replace(/'/g,'%27');
const waNum=p=>String(p||'').replace(/[^0-9]/g,'').replace(/^00/,'').replace(/^0/,'92');

async function api(path,opts={}){
  let h=opts.headers||{};
  if(token)h.Authorization='Bearer '+token;
  if(opts.body&&!(opts.body instanceof FormData))h['Content-Type']='application/json';
  // Track writes so a background sync that started before a button press can never repaint old data over it.
  const mutating=String(opts.method||'GET').toUpperCase()!=='GET';
  if(mutating){
    const csrfCookie=document.cookie.split(';').map(v=>v.trim()).find(v=>v.startsWith('unilift_csrf='));
    if(csrfCookie)h['X-CSRF-Token']=decodeURIComponent(csrfCookie.slice('unilift_csrf='.length));
  }
  if(mutating){pendingMutations++;mutationVersion++;}
  try{
    let r=await fetch(API+path,{...opts,headers:h,credentials:'same-origin'});
    let d=await r.json().catch(()=>({detail:'Unexpected server response'}));
    if(!r.ok){
      if(r.status===503 && d.maintenance && !sysMode && !String(path||'').startsWith('/_sys/')){
        if(typeof showMaintenanceOverlay==='function')showMaintenanceOverlay(d.detail);
      }
      const err=new Error(d.detail||'Something went wrong');
      err.status=r.status;
      throw err;
    }
    return d;
  }finally{
    if(mutating){pendingMutations=Math.max(0,pendingMutations-1);mutationVersion++;}
  }
}

function toast(t){
  let n=document.createElement('div');
  n.className='toast';
  n.textContent=t;
  document.body.append(n);
  setTimeout(()=>n.remove(),3000);
}

function initials(n){
  return (n||'U').split(' ').map(x=>x[0]).slice(0,2).join('').toUpperCase();
}

function initialsAvatar(name, style=''){
  return `<div class="avatar" style="${style}">${initials(name)}</div>`;
}

function courseName(c){
  const code=String(c?.code||'').toUpperCase();
  const name=String(c?.course||'').trim();
  const fixes={
    CL2001:'Data Structures - Lab',
    SS1018:'Understanding Holy Quran',
    SS1019:'Understanding Seerah',
    SS1021:'Understanding of Holy Quran I',
    SS1022:'Understanding of Holy Quran II'
  };
  if(fixes[code]) return fixes[code];
  if(name==='Data Structures - La') return 'Data Structures - Lab';
  if(name.startsWith('Understanding of Hol')) return 'Understanding of Holy Quran';
  return name;
}

function today(){
  return new Intl.DateTimeFormat('en-US',{weekday:'long'}).format(new Date());
}

function timePickerMarkup(name,label,optional=false){
  const hours=Array.from({length:12},(_,i)=>i+1);
  return `<div class="time-picker-wrap"><label>${label}</label>
    <small class="muted time-help">Choose hour, minutes, then tap AM (morning) or PM (afternoon/evening)</small>
    <div class="row time-picker" id="${name}_picker" style="gap:7px;flex-wrap:nowrap">
      <select aria-label="Hour" data-part="hour" ${optional?'':'required'} style="min-width:78px"><option value="">Hour</option>${hours.map(h=>`<option value="${h}">${h}</option>`).join('')}</select>
      <span>:</span><select aria-label="Minute" data-part="minute" style="min-width:78px"><option value="00">00</option><option value="15">15</option><option value="30">30</option><option value="45">45</option></select>
      <select aria-label="AM or PM" data-part="period" ${optional?'':'required'} style="min-width:78px"><option value="">Choose</option><option value="AM">AM · Morning</option><option value="PM">PM · Afternoon / Night</option></select>
    </div><input type="hidden" name="${name}" id="${name}_value" ${optional?'':'required'}>
  </div>`;
}
function syncTimePicker(name){
  const box=document.getElementById(name+'_picker');if(!box)return;
  const h=box.querySelector('[data-part="hour"]').value;
  const m=box.querySelector('[data-part="minute"]').value;
  const period=box.querySelector('[data-part="period"]').value;
  let value='';
  if(h&&period){let hour=Number(h)%12;if(period==='PM')hour+=12;value=String(hour).padStart(2,'0')+':'+m;}
  const hidden=document.getElementById(name+'_value');if(hidden)hidden.value=value;
}
function syncTimePickers(form){form.querySelectorAll('.time-picker').forEach(box=>syncTimePicker(box.id.replace('_picker','')));}
function timeSort(a,b){
  return (a.start||'').localeCompare(b.start||'');
}

function forgotPasswordUI(mode='request', email=''){
  const resetMode = mode === 'reset';
  $('#app').innerHTML=`<div class="authwrap">
    <section class="authart">
      <div class="brand">${brandLogoHTML()}<div>UniLift<small>Your campus. Your people. Your ride.</small></div></div>
      <div style="margin-top:70px"><span class="eyebrow">ACCOUNT RECOVERY</span><h1>Get back on<br>your journey.</h1><p>Reset your password securely with a one-time code sent to your email.</p></div>
    </section>
    <section class="authform">
      <form class="authbox" id="forgotform">
        <div class="brand mobile-auth-brand">${brandLogoHTML()}<div>UniLift<small>Your campus. Your people. Your ride.</small></div></div>
        <span class="eyebrow">${resetMode?'RESET PASSWORD':'FORGOT PASSWORD'}</span>
        <h2>${resetMode?'Create a new password':'Reset your password'}</h2>
        <p class="muted">${resetMode?'Enter the 6-digit code from your email and choose a strong new password.':'Enter your registered email address. If an account exists, we will send you a 6-digit reset code.'}</p>
        <label>Email address</label>
        <input name="email" type="email" required value="${esc(email)}" placeholder="you@example.com" ${resetMode?'readonly':''}>
        ${resetMode?`
          <label>Reset code</label>
          <input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" minlength="6" pattern="[0-9]{6}" required placeholder="000000">
          <label>New password</label>
          <input name="password" type="password" minlength="8" maxlength="128" required placeholder="At least 8 characters">
        `:''}
        <button class="btn lime" style="width:100%;margin-top:10px">${resetMode?'Change password':'Send reset code'} ↗</button>
        ${resetMode?'<button type="button" class="btn soft" style="width:100%;margin-top:8px" onclick="forgotPasswordUI(\'request\',this.form.email.value)">Send a new code</button>':''}
        <p class="muted" style="text-align:center;margin-top:18px"><span class="switch" onclick="authUI('login')">Back to log in</span></p>
      </form>
    </section>
  </div>`;

  $('#forgotform').onsubmit=async e=>{
    e.preventDefault();
    const btn=e.target.querySelector('button.btn.lime');
    if(btn)btn.disabled=true;
    const f=Object.fromEntries(new FormData(e.target));
    try{
      if(resetMode){
        const d=await api('/password/reset',{method:'POST',body:JSON.stringify(f)});
        toast(d.message);
        authUI('login');
      }else{
        const d=await api('/password/forgot',{method:'POST',body:JSON.stringify({email:f.email})});
        toast(d.message);
        forgotPasswordUI('reset',f.email);
      }
    }catch(err){
      toast(err.message);
      if(btn)btn.disabled=false;
    }
  };
}

function authUI(mode='login',regType='fast'){
  let reg=mode==='register';
  let guest=reg && regType!=='fast';
  $('#app').innerHTML=`<div class="authwrap">
    <section class="authart">
      <div class="brand">
        ${brandLogoHTML()}
        <div>UniLift<small>Your campus. Your people. Your ride.</small></div>
      </div>
      <div style="margin-top:70px">
        <span class="eyebrow">THE COMMUNITY RIDE NETWORK</span>
        <h1>One community.<br>Better commute.</h1>
        <p>Share everyday rides across universities and local communities. Timetable matching is currently available only to verified FASTians.</p>
        <div class="row" style="margin-top:30px">
          <span class="tag">Verified student community</span>
          <span class="tag">Permanent + instant rides</span>
        </div>
      </div>
    </section>
    <section class="authform">
      <form class="authbox" id="authform">
        <div class="brand mobile-auth-brand">${brandLogoHTML()}<div>UniLift<small>Your campus. Your people. Your ride.</small></div></div>
        <div id="authNoticeSlot">${siteBannerHTML(publicNotice)}</div>
        <span class="eyebrow">WELCOME TO UNILIFT</span>
        <h2 onclick="welcomeTap(event)" style="touch-action:manipulation;user-select:none">${reg?(guest?'Create your UniLift account':'Create a FASTian account'):'Welcome back'}</h2>
        <p class="muted">${reg?(guest?'Create your account with your name, phone number and email.':'FASTians can verify their roll number to unlock timetable-based features.'):'Log in and pick up where your community left off.'}</p>
        ${reg?`
          <label>Are you a FASTian?</label>
          <div class="tabs" style="margin-bottom:12px">
            <button type="button" class="tab ${guest?'':'active'}" onclick="authUI('register','fast')">Yes, I'm a FASTian</button>
            <button type="button" class="tab ${guest?'active':''}" onclick="authUI('register','community')">No, I'm not a FASTian</button>
          </div>
          <label>Full name</label>
          <input name="name" required minlength="2" placeholder="Your name">
          ${guest?'':`<label>FAST roll number</label><input name="student_id" required placeholder="e.g. 25K-0021">
          <label>Program / Department</label><input name="department" required placeholder="e.g. AI Engineering">
          <label>Section</label><input name="section" required maxlength="20" placeholder="e.g. BAI-3A">`}
          <label>Phone number (required)</label>
          <input name="phone" required type="tel" pattern="(03[0-9]{9}|\\+923[0-9]{9})" placeholder="03XXXXXXXXX or +923XXXXXXXXX">
        `:''}
        <label>${reg?'Email':'Email or phone number'}</label><input name="email" ${reg?'type="email"':'type="text"'} required placeholder="${reg?'you@example.com':'Email or 03XXXXXXXXX'}">
        <label>Password</label>
        <input name="password" type="password" required minlength="8" placeholder="At least 8 characters">
        <div class="notice">
          ${reg?(guest?'FASTians have additional features, including timetable matching and permanent carpools.':'Your phone number is required and stays private until a ride is confirmed.'):'Your contact details are shared only after a ride is confirmed.'}
        </div>
        ${reg?'':'<p class="muted" style="text-align:right;margin:8px 0 0"><span class="switch" onclick="forgotPasswordUI()">Forgot password?</span></p>'}
        <button class="btn lime" style="width:100%;margin-top:10px">${reg?'Create account':'Log in'} ↗</button>
        <div id="freePassSlot">${reg?'':freePassBoxHTML(publicNotice?.free_pass)}</div>
        <p class="muted" style="text-align:center;margin-top:18px">
          ${reg?'Already a member?':'New to UniLift?'} <span class="switch" onclick="authUI('${reg?'login':'register'}')">${reg?'Log in':'Create account'}</span>
        </p>
      </form>
    </section>
  </div>`;

  $('#authform').onsubmit=async e=>{
    e.preventDefault();
    const btn=e.target.querySelector('button.btn.lime');
    if(btn)btn.disabled=true;
    let f=Object.fromEntries(new FormData(e.target));
    delete f.user_type;
    delete f.university;
    if(reg && navigator.geolocation){
      const coords=await new Promise(resolve=>{
        navigator.geolocation.getCurrentPosition(
          pos=>resolve({latitude:pos.coords.latitude,longitude:pos.coords.longitude}),
          ()=>resolve(null),
          {enableHighAccuracy:true,timeout:6000,maximumAge:60000}
        );
      });
      if(coords){f.latitude=coords.latitude;f.longitude=coords.longitude;}
    }
    try{
      await api(reg?(guest?'/register/guest':'/register'):'/login',{method:'POST',body:JSON.stringify(f)});
      token='';
      localStorage.removeItem('uni_token');
      if(location.search)history.replaceState(null,'','/');
      window._animateHome=true;
      page='home';
      await boot();
    }catch(err){
      toast(err.message);
      if(btn)btn.disabled=false;
    }
  };
}

async function boot(){
  try{
    if(token){
      const legacyToken=token;
      token='';
      const exchange=await fetch(API+'/session/exchange',{
        method:'POST',
        headers:{Authorization:'Bearer '+legacyToken},
        credentials:'same-origin'
      });
      localStorage.removeItem('uni_token');
      if(!exchange.ok&&exchange.status!==401)throw new Error('Could not securely migrate your session. Please log in again.');
    }
    me=await api('/me');
    publicNotice=me.banner||null;
    if(me.is_guest){
      publicNotice=me.banner||publicNotice;
    }
  }catch(e){
    token='';
    localStorage.removeItem('uni_token');
    publicNotice=await api('/public/notice').catch(()=>null);
    if(publicNotice&&publicNotice.maintenance&&publicNotice.maintenance.enabled&&!sysMode){
      showMaintenanceOverlay(publicNotice.maintenance.message);
      return;
    }
    removeMaintenanceOverlay();
    const authParam=new URLSearchParams(location.search).get('auth');
    if(!authParam){
      location.replace('/welcome');
      return;
    }
    authUI(authParam==='signup'?'register':'login');
    return;
  }
  const full=!me.is_quick;
  try{
    [tt,rides,myrides,reqs,passengerReqs,connections,students,notifications,recommended]=await Promise.all([
      api('/timetable').catch(()=>({})),
      api('/rides').catch(()=>([])),
      api('/my/rides').catch(()=>([])),
      api('/requests').catch(()=>([])),
      api('/passenger-requests').catch(()=>([])),
      api('/connections').catch(()=>([])),
      api('/discover/students').catch(()=>([])),
      api('/notifications').catch(()=>([])),
      full?api('/rides/recommended').catch(()=>([])):Promise.resolve([])
    ]);
    if(full){ partnerData=await api('/permanent-partners/requests').catch(()=>partnerData); }
    knownNotificationIds=new Set(notifications.map(n=>n.id));
  }catch(e){
    console.error('Data loading error:', e);
  }
  renderedPage='';
  lastSig=dataSignature();
  render();
}

function shell(){
  let isGuestUser = !!me.is_quick;
  let pendingIncoming = reqs.filter(q => q.recipient_id === me.id && q.status === 'Pending').length;
  let confirmedCount = connections.length;
  let activeOffersCount = myrides.filter(r => r.active).length;
  let unreadNotifs = notifications.filter(n => !n.read).length;

  const navItems = [
    ['home', '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 11l9-8 9 8M5 10v10h14V10"/></svg>', 'Home', ''],
    ['find', '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M11 4a7 7 0 100 14 7 7 0 000-14zM16 16l5 5"/></svg>', 'Find a ride', ''],
    ['offers', '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 16h14v-4l-2-6H7l-2 6zM5 12h14M7 16v3M17 16v3"/></svg>', 'Your offers', activeOffersCount ? `<span class="nav-badge">${activeOffersCount}</span>` : ''],
    ['requests', '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8h15l-4-4M20 16H5l4 4"/></svg>', 'Requests', pendingIncoming ? `<span class="nav-badge alert">${pendingIncoming}</span>` : ''],
    ['connections', '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 12l5 5L20 6"/></svg>', 'Confirmed rides', confirmedCount ? `<span class="nav-badge accent">${confirmedCount}</span>` : ''],
    ['history', '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a9 9 0 100 18 9 9 0 000-18zM12 7v5l4 2"/></svg>', 'Ride history', ''],
    ['community', '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5a3 3 0 100 6 3 3 0 000-6zM3 20c0-7 12-7 12 0M16 5a3 3 0 010 6M17 14c3 0 4 3 4 6"/></svg>', 'Community', ''],
    ['profile', '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4a4 4 0 100 8 4 4 0 000-8zM4 21c0-8 16-8 16 0"/></svg>', 'Profile', '']
  ];

  const isSecondaryPage = ['connections', 'history', 'community', 'profile'].includes(page);
  const displayName = me.name;

  return `<header class="top">
    <div class="brand" style="cursor:pointer;" onclick="go('home')">
      ${brandLogoHTML()}
      <div>UniLift<small>CAMPUS CARPOOLING</small></div>
    </div>
    <nav class="creator-nav" aria-label="Creator and social profiles">
      <span class="creator-byline">Created by <strong>Tasawar Memon</strong></span>
      <a class="creator-social-link" href="https://github.com/tasawarmemon08-cell" target="_blank" rel="noopener noreferrer" aria-label="Tasawar Memon on GitHub" title="GitHub">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 .297a12 12 0 0 0-3.79 23.385c.6.111.82-.261.82-.577v-2.234c-3.338.726-4.043-1.416-4.043-1.416-.546-1.387-1.333-1.756-1.333-1.756-1.09-.745.083-.729.083-.729 1.205.084 1.84 1.237 1.84 1.237 1.07 1.834 2.807 1.304 3.492.997.108-.775.418-1.305.762-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.312.47-2.384 1.235-3.222-.124-.303-.535-1.523.117-3.176 0 0 1.008-.322 3.3 1.23a11.5 11.5 0 0 1 6.006 0c2.294-1.552 3.297-1.23 3.297-1.23.324.87.12 1.92.06 2.17.72.788 1.155 1.793 1.155 2.892 0 4.61-2.8 5.625-5.475 5.92.43.37.813 1.096.813 2.21v3.282c0 .318.216.694.825.576A12.001 12.001 0 0 0 12 .297"/></svg>
      </a>
      <a class="creator-social-link" href="https://www.linkedin.com/in/tasawarmemon1/" target="_blank" rel="noopener noreferrer" aria-label="Tasawar Memon on LinkedIn" title="LinkedIn">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.447 20.452h-3.554v-5.569c0-1.328-.027-3.037-1.852-3.037-1.853 0-2.136 1.445-2.136 2.939v5.667H9.35V9h3.414v1.561h.049c.476-.9 1.637-1.85 3.37-1.85 3.601 0 4.267 2.37 4.267 5.455v6.286zM5.337 7.433a2.062 2.062 0 1 1 0-4.124 2.062 2.062 0 0 1 0 4.124zM3.56 9h3.56v11.452H3.56zM22.225 0H1.771C.792 0 0 .774 0 1.729v20.542C0 23.227.792 24 1.771 24h20.451C23.2 24 24 23.227 24 22.271V1.729C24 .774 23.2 0 22.225 0z"/></svg>
      </a>
    </nav>
    <div class="topright">
      <div class="user-pill" onclick="go('profile')" title="View profile">
        ${initialsAvatar(displayName)}
        <span class="user-pill-name">${esc(displayName)}</span>
        ${isGuestUser ? `<span class="tag desktop-only" style="font-size:10px;padding:3px 7px;">Community</span>` : ''}
      </div>
      <button class="btn ghost notification-trigger" onclick="openNotifications()" title="Notifications" aria-label="Open notifications">
        <span class="notification-bell"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 17V10a6 6 0 0112 0v7l2 1H4zM10 21h4"/></svg></span>
        <span class="notif-label">Notifications</span>
        ${unreadNotifs ? `<span class="notification-count">${unreadNotifs}</span>` : ''}
      </button>
      <button class="btn ghost sm desktop-only" onclick="refresh(true)" title="Refresh latest data">↻ Sync</button>
      <button class="btn ghost sm desktop-only" onclick="logout()">Log out</button>
    </div>
  </header>
  <main class="shell">
    ${siteBannerHTML(me?.banner || publicNotice)}
    <div class="hero">
      <span class="eyebrow">HEY ${esc(me.name.split(' ')[0].toUpperCase())} · ${today().toUpperCase()}</span>
      <h1>Your everyday commute,<br>connected.</h1>
      <p>${isGuestUser ? 'Offer Instant rides, request seats and manage your trips.' : 'Share empty seats, discover student carpools, or post a ride request for your timetable.'}</p>
      <div class="heroactions">
        <button class="btn lime" onclick="openRideModal()" title="I am driving to campus and want to offer seats">＋ Offer a ride</button>
        <button class="btn ghost" onclick="go('find')" title="Browse available rides going your way">Find a ride</button>
      </div>
    </div>
    <div class="layout">
      <aside class="sidebar" aria-label="Main navigation">
        ${navItems.map(([p,i,t,badge])=>`<button class="navbtn ${page===p?'active':''}" onclick="go('${p}')">${i}<span class="nav-label">${t}</span>${badge}</button>`).join('')}
      </aside>
      <section class="content" id="view"></section>
    </div>
  </main>
  <nav class="mobile-nav" aria-label="Mobile navigation">
    <button class="mnav-btn ${page==='home'?'active':''}" onclick="go('home')">${navItems[0][1]}<span>Home</span></button>
    <button class="mnav-btn ${page==='find'?'active':''}" onclick="go('find')">${navItems[1][1]}<span>Find</span></button>
    <button class="mnav-btn ${page==='offers'?'active':''}" onclick="go('offers')">${navItems[2][1]}<span>Offers</span>${activeOffersCount?`<span class="mnav-badge">${activeOffersCount}</span>`:''}</button>
    <button class="mnav-btn ${page==='requests'?'active':''}" onclick="go('requests')">${navItems[3][1]}<span>Requests</span>${pendingIncoming?`<span class="mnav-badge alert">${pendingIncoming}</span>`:''}</button>
    <button class="mnav-btn ${isSecondaryPage?'active':''}" onclick="openMobileMenu()">
      <svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg>
      <span>More</span>
      ${confirmedCount?`<span class="mnav-badge">${confirmedCount}</span>`:''}
    </button>
  </nav>`;
}

function openMobileMenu(){
  const confirmedCount = connections.length;
  const host = document.createElement('div');
  host.id = 'mobile-menu-sheet';
  host.className = 'mobile-sheet-back';
  host.onclick = (e) => { if (e.target === host) closeMobileMenu(); };
  host.innerHTML = `
    <div class="mobile-sheet" role="dialog" aria-label="More navigation options">
      <div class="mobile-sheet-handle"></div>
      <div class="row between" style="margin-bottom:14px;">
        <div>
          <b style="font-size:16px;">Menu</b>
          <div class="muted" style="font-size:12px;">${esc(me.name)}</div>
        </div>
        <button class="close" onclick="closeMobileMenu()" aria-label="Close menu">✕</button>
      </div>
      <div class="mobile-sheet-grid">
        <button class="mobile-sheet-item ${page==='connections'?'active':''}" onclick="closeMobileMenu();go('connections')">
          <svg class="ic" viewBox="0 0 24 24"><path d="M4 12l5 5L20 6"/></svg>
          <span>Confirmed${confirmedCount?` (${confirmedCount})`:''}</span>
        </button>
        <button class="mobile-sheet-item ${page==='history'?'active':''}" onclick="closeMobileMenu();go('history')">
          <svg class="ic" viewBox="0 0 24 24"><path d="M12 3a9 9 0 100 18 9 9 0 000-18zM12 7v5l4 2"/></svg>
          <span>Ride history</span>
        </button>
        <button class="mobile-sheet-item ${page==='community'?'active':''}" onclick="closeMobileMenu();go('community')">
          <svg class="ic" viewBox="0 0 24 24"><path d="M9 5a3 3 0 100 6 3 3 0 000-6zM3 20c0-7 12-7 12 0M16 5a3 3 0 010 6M17 14c3 0 4 3 4 6"/></svg>
          <span>Community</span>
        </button>
        <button class="mobile-sheet-item ${page==='profile'?'active':''}" onclick="closeMobileMenu();go('profile')">
          <svg class="ic" viewBox="0 0 24 24"><path d="M12 4a4 4 0 100 8 4 4 0 000-8zM4 21c0-8 16-8 16 0"/></svg>
          <span>Profile</span>
        </button>
        <button class="mobile-sheet-item" onclick="closeMobileMenu();refresh(true)">
          <svg class="ic" viewBox="0 0 24 24"><path d="M21 12a9 9 0 11-3-6.7M21 3v6h-6"/></svg>
          <span>Sync data</span>
        </button>
        <button class="mobile-sheet-item danger" onclick="closeMobileMenu();logout()">
          <svg class="ic" viewBox="0 0 24 24"><path d="M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4M16 17l5-5-5-5M21 12H9"/></svg>
          <span>Log out</span>
        </button>
      </div>
    </div>`;
  document.body.appendChild(host);
}

function closeMobileMenu(){
  const el = document.getElementById('mobile-menu-sheet');
  if (el) el.remove();
}

function render(){
  if(sysMode && sysData){
    renderSysConsole();
    return;
  }
  if(!me){
    authUI();
    return;
  }
  if(window._animateHome){
    window._animateHome=false;
    const appEl=$('#app');
    appEl.classList.remove('home-enter-anim');
    void appEl.offsetWidth;
    appEl.classList.add('home-enter-anim');
  }
  const saved=(renderedPage===page)?captureUI():null;
  $('#app').innerHTML=shell();
  ({
    home:homePage,find:findRidePage,discover:discoverPage,offers:offersPage,requests:requestsPage,connections:connectionsPage,history:historyPage,community:communityPage,profile:profilePage
  }[page]||homePage)();
  document.body.dataset.page=page;
  const nav=$('.sidebar'),act=$('.navbtn.active');
  if(nav&&act)nav.scrollLeft=act.offsetLeft-(nav.clientWidth-act.clientWidth)/2;
  if(renderedPage!==page){const v=$('#view');v.classList.add('enter');setTimeout(()=>v.classList.remove('enter'),700);window.scrollTo(0,0);}
  renderedPage=page;
  if(saved)restoreUI(saved);
}

function go(p){
  page=p;
  render();
  // Show cached data instantly, then quietly fetch the newest data for this page.
  if(p==='history')refresh();
  else refresh(false,true);
}

function openFind(section){
  findSection=section||'rides';
  go('find');
}

// ---- Keep the user's place when the screen repaints (background sync, button actions) ----
function fieldKey(el,i){return el.id||(el.name?el.name+':'+i:'idx:'+i);}
function captureUI(){
  const v=$('#view');
  if(!v)return null;
  const st={scroll:window.scrollY,fields:{},hidden:{},hub:null,focus:null};
  v.querySelectorAll('input,select,textarea').forEach((el,i)=>{
    st.fields[fieldKey(el,i)]=(el.type==='checkbox'||el.type==='radio')?el.checked:el.value;
  });
  ['weekview','profileweek'].forEach(id=>{const el=document.getElementById(id);if(el)st.hidden[id]=el.classList.contains('hidden');});
  const hub=document.getElementById('partnerHub');
  if(hub&&hub.innerHTML.trim())st.hub=hub.innerHTML;
  const a=document.activeElement;
  if(a&&v.contains(a)&&/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)){
    const all=[...v.querySelectorAll('input,select,textarea')];
    st.focus={key:fieldKey(a,all.indexOf(a)),s:a.selectionStart,e:a.selectionEnd};
  }
  return st;
}
function restoreUI(st){
  const v=$('#view');
  if(!v||!st)return;
  const all=[...v.querySelectorAll('input,select,textarea')];
  all.forEach((el,i)=>{
    const k=fieldKey(el,i);
    if(!(k in st.fields))return;
    if(el.type==='checkbox'||el.type==='radio')el.checked=st.fields[k];
    else el.value=st.fields[k];
  });
  Object.entries(st.hidden).forEach(([id,wasHidden])=>{
    const el=document.getElementById(id);
    if(el)el.classList.toggle('hidden',wasHidden);
  });
  const wb=document.getElementById('weekbtn');
  if(wb&&st.hidden.weekview===false)wb.textContent='Hide complete timetable⌃';
  const hub=document.getElementById('partnerHub');
  if(hub&&st.hub)hub.innerHTML=st.hub;
  if($('#searchresults'))runRideSearch();
  if($('#studentsearch')&&$('#studentsearch').value)filterStudents();
  if($('#communitysearch')&&$('#communitysearch').value)filterCommunity();
  if(st.focus){
    const el=all.find((x,i)=>fieldKey(x,i)===st.focus.key);
    if(el){try{el.focus({preventScroll:true});if(st.focus.s!=null)el.setSelectionRange(st.focus.s,st.focus.e);}catch{}}
  }
  window.scrollTo(0,st.scroll);
}
function typingInView(){
  const a=document.activeElement,v=$('#view');
  if(!a||!v||!v.contains(a))return false;
  if(a.tagName==='TEXTAREA'||a.tagName==='SELECT')return true;
  return a.tagName==='INPUT'&&!['checkbox','radio','button','submit'].includes(a.type);
}
function dataSignature(){
  return JSON.stringify([rides,myrides,reqs,passengerReqs,connections,students,notifications,recommended,partnerData,historyData,me?.banner||null]);
}

function timeRange(list){
  if(!list?.length)return 'No classes listed';
  let a=[...list].sort(timeSort);
  return `${a[0].start} – ${a[a.length-1].end}`;
}

function homePage(){
  const matches=recommended||[];

  let d=today(), classes=(tt.schedule||{})[d]||[];
  classes=[...classes].sort(timeSort);
  let count=me.is_quick ? '—' : classes.length;
  let pendingIncoming = reqs.filter(q => q.recipient_id === me.id && q.status === 'Pending').length;

  $('#view').innerHTML=`<div class="sectionhead">
    <div>
      <h2>Today at a glance</h2>
      <div class="sub">${me.is_quick ? 'Your rides, requests and confirmed trips in one place.' : 'Your timetable and rides, all in one place.'}</div>
    </div>
    <span class="tag">${d}</span>
  </div>
  <div class="stats">
    <div class="stat"><strong>${count}</strong><small>${me.is_quick ? 'Community account' : 'Classes today'}</small></div>
    <div class="stat"><strong>${myrides.filter(x=>x.active).length}</strong><small>Rides offered</small></div>
    <div class="stat"><strong>${connections.length}</strong><small>Confirmed trips</small></div>
  </div>

  ${pendingIncoming ? `
    <div class="panel alert-panel" style="margin-top:16px;">
      <div class="row between" style="align-items:center;">
        <div>
          <span class="tag clash">ACTION REQUIRED</span>
          <h3 style="margin:8px 0 4px 0;color:#fecaca;display:flex;align-items:center;gap:8px;"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 17V10a6 6 0 0112 0v7l2 1H4zM10 21h4"/></svg> You have ${pendingIncoming} pending request(s) waiting!</h3>
          <div class="sub">Students are waiting for your approval to confirm their commute.</div>
        </div>
        <button class="btn lime" onclick="requestTab='received';go('requests');">Review Requests →</button>
      </div>
    </div>
  ` : ''}

  ${connections.length ? `
    <div class="sectionhead" style="margin-top:20px">
      <div><h2>Your Confirmed Trips</h2><div class="sub">Upcoming rides and verified contact details.</div></div>
      <button class="btn soft sm" onclick="go('connections')">View all →</button>
    </div>
    ${connections.slice(0,2).map(c=>`
      <div class="panel confirmed-highlight">
        <div class="row between">
          <div class="row" style="gap:8px;">
            <span class="tag ${c.kind==='Instant'?'orange':''}">${c.kind==='Instant'?'⚡ Instant':'↻ Permanent'}</span>
            <span class="tag dark">${esc(c.my_role||'Connected')}</span>
            <b>${esc(c.origin)} → ${esc(c.destination)}</b>
          </div>
          <div class="muted">${esc(c.kind==='Instant'?c.travel_date:(c.days||[]).join(', '))} · ${esc(c.departure_time)}</div>
        </div>
        <div class="row between" style="margin-top:12px">
          <div>With: <b style="cursor:pointer;" onclick="viewStudent(${c.other_id})" title="Click to view profile">${esc(c.name)} ↗</b> <span class="muted">(${esc(c.student_id)})</span> · ${c.seats} seat(s) · <b>Rs ${Number(c.fare||c.price||0).toLocaleString()}</b></div>
          <div class="row" style="gap:8px">
            ${c.phone?`
              <a class="btn soft sm" href="tel:${esc(c.phone)}">Call</a>
              <a class="btn lime sm" href="https://wa.me/${waNum(c.phone)}" target="_blank">WhatsApp</a>
            `:'<small class="muted">No phone saved</small>'}
          </div>
        </div>
      </div>
    `).join('')}
  ` : ''}

  ${me.is_quick ? '' : `
    <div class="panel">
      <div class="row between">
        <div>
          <h3 style="margin:0">Your class schedule</h3>
          <div class="sub">${esc(tt.roll_number||me.student_id)} · ${esc(me.department||'University / community member')}${me.section?' · '+esc(me.section):''} · ${timeRange(classes)}</div>
        </div>
        <button class="btn soft" onclick="toggleWeek()" id="weekbtn">View complete timetable⌄</button>
      </div>
      <div class="timetable" style="margin-top:15px">
        ${classes.length?classes.map(c=>`
          <div class="classrow">
            <div class="time">${esc(c.start)} – ${esc(c.end)}</div>
            <div><b>${esc(courseName(c))}</b><small>${esc(c.teacher||'')} · ${esc(c.location||'')}</small></div>
            <span class="tag ${c.conflict?'clash':''}">${c.conflict?'CLASH':'CLASS'}</span>
          </div>
        `).join(''):'<div class="empty">No classes listed for today. Enjoy the gap in your schedule ✨</div>'}
      </div>
      <div id="weekview" class="hidden">${weekHTML()}</div>
    </div>
  `}

  <div class="panel" style="margin-top:18px;">
    <div class="sectionhead" style="margin-bottom:8px;">
      <div><h3 style="margin:0;">Where would you like to go?</h3><div class="sub">Find a ride, post a passenger request, or explore recurring timetable matches.</div></div>
    </div>
    <div class="row" style="gap:10px;flex-wrap:wrap;">
      <button class="btn lime" onclick="go('find')">Explore rides ↗</button>
      <button class="btn soft" onclick="openPassengerRequestModal()">Request a ride</button>
      ${!me.is_quick?'<button class="btn soft" onclick="go(\'find\');setTimeout(()=>showFindRideSection(\'permanent\'),0)">Timetable matches</button>':''}
    </div>
  </div>

`;
}

function renderWeekSchedule(s){
  s = s || {};
  return `<div class="week">${days.map(d=>`
    <div class="daybox">
      <h4>${d} <span class="muted">· ${timeRange(s[d]||[])}</span></h4>
      ${(s[d]||[]).length?(s[d]||[]).map(c=>`<p><b>${esc(c.start)}–${esc(c.end)}</b> ${esc(courseName(c))} ${c.conflict?'⚠ CLASH':''}</p>`).join(''):'<p class="muted">No classes listed</p>'}
    </div>
  `).join('')}</div>`;
}

function weekHTML(){
  return renderWeekSchedule(tt.schedule) + `<div class="notice">This is the timetable associated with your verified student registration. Simultaneous classes marked CLASH are both retained.</div>`;
}

function toggleWeek(){
  let el=$('#weekview');
  el.classList.toggle('hidden');
  $('#weekbtn').textContent=el.classList.contains('hidden')?'View complete timetable⌄':'Hide complete timetable⌃';
}

function rideCards(arr){
  if(!arr.length) return '<div class="empty">No rides to show right now. Check back soon or offer a ride to get things moving.</div>';
  return arr.map(r=>{
    let ownerName = r.owner?.name || r.owner_name || 'UniLift member';
    let ownerId = r.owner?.id || r.owner_id;
    let isGuestOwner = !!(r.owner?.is_guest || ownerName === 'Guest');
    let isQuickOwner = !!r.owner?.is_quick;
    let freeSeats = r.kind==='Permanent' ? (r.max_day_seats ?? r.available_seats) : r.available_seats;
    let isFull = freeSeats < 1;
    let hasPending = me && reqs.some(q => q.ride_id === r.id && q.sender_id === me.id && q.status === 'Pending');
    let isConnected = !!r.is_connected;

    let btnHTML;
    if(isConnected){
      btnHTML = `<button class="btn soft" onclick="go('connections')">✅ Confirmed</button>`;
    } else if(hasPending){
      btnHTML = `<button class="btn soft" onclick="requestTab='sent';go('requests')">⏳ Request Pending</button>`;
    } else if(isFull){
      btnHTML = `<button class="btn soft" disabled>Fully Booked</button>`;
    } else if(r.kind==='Permanent' && me.is_quick){
      btnHTML = `<button class="btn soft" disabled>FASTians only</button>`;
    } else if(r.kind==='Permanent'){
      btnHTML = `<button class="btn soft" onclick="viewStudent(${ownerId})">View timetable</button><button class="btn" onclick="askJoin(${r.id},'Permanent','${encArg((r.days||[]).join(','))}','${encArg(JSON.stringify({route:r.route?.length?r.route:[r.origin,...(r.route_stops||[]),r.destination],stop_prices:r.stop_prices||{}}))}')">Request seat</button>`;
    } else {
      btnHTML = `<button class="btn" onclick="askJoin(${r.id},'Instant','','${encArg(JSON.stringify({route:r.route?.length?r.route:[r.origin,...(r.route_stops||[]),r.destination],stop_prices:r.stop_prices||{}}))}')">Request seat</button>`;
    }

    return `<article class="ride">
      <div class="row between">
        <div class="profile" style="cursor:pointer;" onclick="viewStudent(${ownerId})" title="Click to view profile">
          ${initialsAvatar(ownerName)}
          <div>
            <b>${esc(ownerName)} ↗</b>
            <div class="muted">${isQuickOwner ? 'Ride Host · Community account' : 'Ride Host · UniLift member'}</div>
          </div>
        </div>
        <div class="offer-tags">
          <span class="tag ${r.kind==='Permanent'?'':'orange'}">${r.kind==='Permanent'?'↻ Permanent':'⚡ Instant'}</span>
          ${r.match_score ? `<span class="tag">${r.match_score}% schedule fit</span>` : ''}
        </div>
      </div>
      <div class="route route-journey">${(r.route?.length?r.route:[r.origin,r.destination]).map((stop,index,all)=>{
        const stopFare = r.stop_prices && Number(r.stop_prices[stop]) > 0 ? ` · Rs ${Number(r.stop_prices[stop]).toLocaleString()}` : '';
        return `<div class="route-point"><span class="route-dot">${index===0?'A':index===all.length-1?'B':index}</span><span>${esc(stop)}${stopFare?`<small style="color:var(--accent);font-weight:800;">${stopFare}</small>`:''}</span></div>${index<all.length-1?'<span class="route-arrow">→</span>':''}`;
      }).join('')}</div>
      <div class="row between">
        <div class="muted">${esc(r.departure_time)} ${r.kind==='Instant' ? '· ' + esc(r.travel_date||'Today') : '· ' + esc((r.match_days||r.days||[]).join(', '))}</div>
        <div class="price">Rs ${Number(r.price||0).toLocaleString()} <small class="muted" style="font-size:12px;font-weight:600;">/ seat</small></div>
      </div>
      <div class="ride-footer">
        <span class="muted">${r.kind==='Permanent' ? `Up to ${r.max_day_seats??r.available_seats} seat(s) on selected days` : `${r.available_seats} of ${r.seats_total} seat(s) available`}</span>
        <div class="offer-actions">${btnHTML}</div>
      </div>
    </article>`;
  }).join('');
}

function discoverPage(){
  let shown=rides.filter(r=>rideFilter==='All'||r.kind===rideFilter);
  $('#view').innerHTML=`<div class="sectionhead">
    <div><h2>Discover your next ride</h2><div class="sub">Browse open seats and students across the UniLift community.</div></div>
  </div>
  <div class="panel">
    <div class="row between">
      <div><b>Available rides</b><div class="sub">Choose a ride type to narrow the feed.</div></div>
      <button class="btn lime" onclick="openRideModal()">＋ Offer ride</button>
    </div>
    <div class="tabs" style="margin-top:15px">
      ${['All','Permanent','Instant'].map(k=>`<button class="tab ${rideFilter===k?'active':''}" onclick="rideFilter='${k}';discoverPage()">${k}</button>`).join('')}
    </div>
    ${rideCards(shown)}
  </div>
  <div class="sectionhead">
    <div><h2>Meet the community</h2><div class="sub">Find students and invite them to one of your open rides.</div></div>
  </div>
  <div class="panel">
    <input id="studentsearch" placeholder="Search name or roll number…" oninput="filterStudents()">
    <div id="studentlist" class="grid" style="margin-top:14px">${studentCards(students)}</div>
  </div>`;
}

function studentCards(arr){
  return arr.map(s=>{
    const compatibility=(s.compatibility!==undefined&&s.compatibility!==null)?s.compatibility:null;
    const accountLabel=s.is_quick?'Community account':'Verified student';
    return `<div class="card">
      <div class="profile" style="cursor:pointer;" onclick="viewStudent(${s.id})">
        ${initialsAvatar(s.name)}
        <div><b>${esc(s.name)}</b><div class="muted">${esc(s.student_id)} · ${esc(s.department||'University / community member')}</div>
            ${compatibility!==null?`<div class="tag" style="margin-top:5px">${compatibility}% timetable compatibility</div>`:''}</div>
      </div>
      <div class="row" style="margin-top:13px">
        <span class="tag">${accountLabel}</span>
        <button class="btn soft" onclick="viewStudent(${s.id})">View profile</button>
        <button class="btn soft" onclick="inviteStudent(${s.id},decodeURIComponent('${encArg(s.name)}'))">Invite</button>
      </div>
    </div>`;
  }).join('')||'<div class="empty">No students found.</div>';
}

function filterStudents(){
  let q=$('#studentsearch').value.toLowerCase();
  $('#studentlist').innerHTML=studentCards(students.filter(s=>(s.name+s.student_id+s.department).toLowerCase().includes(q)));
}

function renderPassengerCard(q){
  let requesterName = q.requester_name || 'UniLift member';
  let requesterRoll = q.requester_roll || '';
  return `<article class="ride">
    <div class="row between">
      <div class="profile" style="cursor:pointer;" onclick="viewStudent(${q.requester_id})" title="Click to view profile">
        ${initialsAvatar(requesterName)}
        <div>
          <b>${esc(requesterName)} ↗ ${q.is_mine?'<span class="tag">Your request</span>':''}</b>
          <div class="muted">${esc(requesterRoll)} · Passenger request</div>
        </div>
      </div>
      <span class="tag ${q.status==='Open'?'orange':'dark'}">${esc(q.status)}</span>
    </div>
    <div class="route"><i></i>${esc(q.origin)} → ${esc(q.destination)}</div>
    <div class="muted">${esc(q.travel_date)} · ${esc(q.departure_time)} · ${q.seats} seat(s) · Budget: ${q.budget?`Rs ${Number(q.budget).toLocaleString()}`:'Flexible'}</div>
    ${q.message?`<p class="muted">“${esc(q.message)}”</p>`:''}
    ${q.is_mine&&q.status==='Open'?`<button class="btn soft" style="margin-top:12px" onclick="cancelPassengerRequest(${q.id})">Cancel passenger request</button>`:''}
    ${!q.is_mine&&q.status==='Open'?`
      <div class="row" style="margin-top:12px;gap:8px;">
        <button class="btn lime" onclick="offerRideToPassengerById(${q.id})">Offer them a seat</button>
        <button class="btn soft" onclick="viewStudent(${q.requester_id})">View Profile</button>
      </div>
    `:''}
  </article>`;
}

async function reviewPermanentRideRequest(requestId, passengerId){
  try{
    const profile=await api(`/students/${passengerId}`);
    const match=profile.compatibility!==null&&profile.compatibility!==undefined?{compatibility:profile.compatibility,shared_days:profile.shared_days||[]}:null;
    if(profile.is_quick||profile.is_guest||!profile.schedule||!Object.keys(profile.schedule).length){
      openModal(`<span class="eyebrow">PERMANENT RIDE REVIEW</span><h2>Passenger timetable unavailable</h2><p class="muted">A permanent ride needs a verified timetable. Review the passenger's profile before making a decision.</p><button class="btn soft" onclick="closeModal()">Close</button>`);
      return;
    }
    openModal(`<span class="eyebrow">PERMANENT RIDE REVIEW</span><h2>${esc(profile.name)}'s timetable</h2>
      <div class="row between"><div class="muted">${esc(profile.student_id)} · ${esc(profile.department||'')}</div>${match?`<span class="tag">${match.compatibility}% timetable match</span>`:'<span class="tag">Timetable available</span>'}</div>
      <div style="max-height:52vh;overflow:auto;margin-top:12px">${renderWeekSchedule(profile.schedule)}</div>
      <div class="notice">Review the complete weekly timetable and compatibility before confirming this permanent ride request.</div>
      <div class="row" style="margin-top:14px"><button class="btn lime" onclick="closeModal();decide(${requestId},'Accepted')">Accept & confirm</button><button class="btn red" onclick="closeModal();decide(${requestId},'Declined')">Decline</button></div>`);
  }catch(e){toast(e.message);}
}

function requestsPage(){
  let incoming = reqs.filter(q => q.recipient_id === me.id);
  let sent = reqs.filter(q => q.sender_id === me.id);
  let myPassengerReqs = passengerReqs.filter(p => p.is_mine);
  let incomingPending = incoming.filter(q => q.status === 'Pending');

  if(requestTab === 'passenger'){
    const cards = passengerReqs.map(q => renderPassengerCard(q)).join('');
    $('#view').innerHTML = `<div class="sectionhead">
      <div><h2>Requests & Activity Center</h2><div class="sub">Passenger trip requests are shown separately from ride booking requests.</div></div>
      <button class="btn lime" onclick="openPassengerRequestModal()">＋ Need a ride?</button>
    </div>
    <div class="panel">
      <div class="tabs">
        <button class="tab ${requestTab==='received'?'active':''}" onclick="requestTab='received';requestsPage()">Action Needed ${incomingPending.length ? `<span class="tag clash" style="font-size:10px;padding:1px 6px;margin-left:4px;">${incomingPending.length}</span>` : ''}</button>
        <button class="tab ${requestTab==='sent'?'active':''}" onclick="requestTab='sent';requestsPage()">My Sent Requests (${sent.length + myPassengerReqs.length})</button>
        <button class="tab active" onclick="requestTab='passenger';requestsPage()">Passenger Board (${passengerReqs.length})</button>
      </div>
      <div style="margin-top:16px;">
        ${cards || '<div class="empty">No open passenger requests yet. Post one from Find a Ride or click the button above.</div>'}
      </div>
    </div>`;
    return;
  }

  let totalSentCount = sent.length + myPassengerReqs.length;

  $('#view').innerHTML = `<div class="sectionhead">
    <div><h2>Requests & Activity Center</h2><div class="sub">Manage incoming bookings, sent requests, and passenger board.</div></div>
  </div>
  <div class="panel">
    <div class="tabs">
      <button class="tab ${requestTab==='received'?'active':''}" onclick="requestTab='received';requestsPage()">Action Needed ${incomingPending.length ? `<span class="tag clash" style="font-size:10px;padding:1px 6px;margin-left:4px;">${incomingPending.length}</span>` : `(${incoming.length})`}</button>
      <button class="tab ${requestTab==='sent'?'active':''}" onclick="requestTab='sent';requestsPage()">My Sent Requests (${totalSentCount})</button>
      <button class="tab ${requestTab==='passenger'?'active':''}" onclick="requestTab='passenger';requestsPage()">Passenger Board (${passengerReqs.length})</button>
    </div>
    <div style="margin-top:16px;">
      ${requestTab === 'received' ? (incoming.length ? incoming.map(q => {
        let isJoin = q.request_type === 'Join';
        return `<div class="ride" style="margin-bottom:14px;">
          <div class="row between">
            <div class="profile" style="cursor:pointer;" onclick="viewStudent(${q.sender_id})" title="Click to view profile">
              ${initialsAvatar(q.sender_name)}
              <div><b>${esc(q.sender_name)} ↗</b><div class="muted">${isJoin ? 'Requested to join your ride' : 'Offered you a ride'} · ${esc(q.kind)}</div></div>
            </div>
            <div style="display:flex;gap:6px;align-items:center;">
              <span class="tag ${q.status==='Pending'?'orange':(q.status==='Accepted'?'':'dark')}">${q.status==='Pending'?'⏳ Pending':(q.status==='Accepted'?'✅ Accepted':q.status)}</span>
              <span class="tag dark">${isJoin?'Join Request':'Invitation'}</span>
            </div>
          </div>
          <div class="route" style="margin-top:10px;"><i></i>${esc(q.origin)} → ${esc(q.destination)}</div>
          ${q.pickup||q.dropoff?`<div class="notice" style="margin-top:8px;">Passenger pickup & drop-off: <b>${esc(q.pickup||'')}</b> → <b>${esc(q.dropoff||'')}</b></div>`:''}
          <div class="row between" style="margin-top:6px;">
            <span class="muted">${esc(q.departure_time)} · ${q.kind==='Permanent'?(q.requested_days||q.days||[]).join(', '):esc(q.travel_date)} · ${q.seats} seat(s)</span>
            <b class="price">Rs ${Number(q.fare||q.price||0).toLocaleString()} <small class="muted">/ seat</small></b>
          </div>
          ${q.message ? `<p class="muted" style="margin:8px 0;background:rgba(255,255,255,0.02);padding:8px;border-radius:8px;">“${esc(q.message)}”</p>` : ''}
          ${q.partner_suggestion?`<div class="notice" style="margin-top:10px;">Potential permanent partner: <b>${q.partner_suggestion.compatibility}% compatibility</b> · Shared days: ${q.partner_suggestion.shared_days.join(', ')} <button class="btn soft" style="margin-left:8px" onclick="sendPermanentPartnerRequest(${q.sender_id},decodeURIComponent('${encArg(q.sender_name)}'))">Explore partnership</button></div>`:''}
          ${q.status==='Pending' ? `
            <div class="row" style="margin-top:13px;gap:10px;">
              ${q.kind==='Permanent'?`<button class="btn lime" onclick="reviewPermanentRideRequest(${q.id},${q.sender_id})" style="padding:9px 18px;">Review profile & timetable before accepting</button>`:`<button class="btn lime" onclick="decide(${q.id},'Accepted')" style="padding:9px 18px;">✅ Accept & Confirm</button><button class="btn soft" onclick="viewStudent(${q.sender_id})" style="padding:9px 14px;">View Profile</button>`}
              <button class="btn red" onclick="decide(${q.id},'Declined')" style="padding:9px 18px;">Decline</button>
            </div>
          ` : ''}
          ${q.status==='Accepted' ? `
            <div class="row" style="margin-top:13px;">
              <button class="btn soft" onclick="go('connections')" style="font-size:12px;padding:6px 12px;">View in Confirmed Rides →</button>
            </div>
          ` : ''}
        </div>`;
      }).join('') : '<div class="empty">No incoming requests waiting for action.</div>') : ''}

      ${requestTab === 'sent' ? `
        ${myPassengerReqs.length ? `
          <div style="margin-bottom:18px;">
            <h4 style="margin:0 0 10px 0;color:#609efb;font-size:14px;">Your Posted Commute Requests (Need a Ride)</h4>
            ${myPassengerReqs.map(p => renderPassengerCard(p)).join('')}
          </div>
        ` : ''}
        <h4 style="margin:14px 0 10px 0;color:#c3c9d7;font-size:14px;">Seat Requests Sent to Drivers</h4>
        ${sent.length ? sent.map(q => {
          let isJoin = q.request_type === 'Join';
          return `<div class="ride" style="margin-bottom:14px;">
            <div class="row between">
              <div class="profile" style="cursor:pointer;" onclick="viewStudent(${q.recipient_id})" title="Click to view profile">
                ${initialsAvatar(q.recipient_name)}
                <div><b>${esc(q.recipient_name)} ↗</b><div class="muted">${isJoin ? 'You requested to join this ride' : 'You invited this student'} · ${esc(q.kind)}</div></div>
              </div>
              <div style="display:flex;gap:6px;align-items:center;">
                <span class="tag ${q.status==='Pending'?'orange':(q.status==='Accepted'?'':'dark')}">${q.status==='Pending'?'⏳ Pending Host Decision':(q.status==='Accepted'?'✅ Accepted':q.status)}</span>
                <span class="tag dark">${isJoin?'Join Request':'Invitation'}</span>
              </div>
            </div>
            <div class="route" style="margin-top:10px;"><i></i>${esc(q.origin)} → ${esc(q.destination)}</div>
          ${q.pickup||q.dropoff?`<div class="notice" style="margin-top:8px;">Passenger pickup & drop-off: <b>${esc(q.pickup||'')}</b> → <b>${esc(q.dropoff||'')}</b></div>`:''}
            <div class="row between" style="margin-top:6px;">
              <span class="muted">${esc(q.departure_time)} · ${q.kind==='Permanent'?(q.requested_days||q.days||[]).join(', '):esc(q.travel_date)} · ${q.seats} seat(s)</span>
              <b class="price">Rs ${Number(q.fare||q.price||0).toLocaleString()} <small class="muted">/ seat</small></b>
            </div>
            ${q.message ? `<p class="muted" style="margin:8px 0;background:rgba(255,255,255,0.02);padding:8px;border-radius:8px;">“${esc(q.message)}”</p>` : ''}
            ${q.status==='Pending' ? `
              <div class="row" style="margin-top:13px;">
                <button class="btn soft" onclick="decide(${q.id},'Cancelled')">Cancel Request</button>
              </div>
            ` : ''}
            ${q.status==='Accepted' ? `
              <div class="row" style="margin-top:13px;">
                <button class="btn soft" onclick="go('connections')" style="font-size:12px;padding:6px 12px;">View in Confirmed Rides →</button>
              </div>
            ` : ''}
          </div>`;
        }).join('') : '<div class="empty">You have not sent any seat requests to drivers yet.</div>'}
      ` : ''}
    </div>
  </div>`;
}

async function openPassengerRequestModal(){
  openModal(`<span class="eyebrow">PASSENGER REQUEST</span>
    <h2>Where do you need a ride?</h2>
    <p class="muted">Post your trip details. UniLift drivers can see your request and offer a seat.</p>
    <form id="passengerrequestform">
      <div class="fieldgrid">
        <div><label>Pickup area</label><input name="origin" required minlength="2" placeholder="e.g. Gulshan-e-Iqbal"></div>
        <div><label>Destination</label><input name="destination" required minlength="2" ></div>
        <div><label>Date</label><input name="travel_date" type="date" min="${new Date().toISOString().slice(0,10)}" required></div>
        <div>${timePickerMarkup("departure_time","Departure time")}</div>
        <div><label>Seats needed</label><input name="seats" type="number" min="1" max="4" value="1" required></div>
        <div><label>Maximum budget (Rs)</label><input name="budget" type="number" min="0" max="100000" value="0"><small class="muted">Enter 0 if flexible.</small></div>
      </div>
      <label>Extra details (optional)</label>
      <textarea name="message" rows="2" maxlength="500" placeholder="Pickup landmark or other details…"></textarea>
      <button class="btn lime" style="width:100%;margin-top:16px">Post passenger request ↗</button>
    </form>`);

  $('#passengerrequestform').onsubmit=async e=>{
    e.preventDefault();
    const btn=e.target.querySelector('button[type="submit"], button.btn.lime');
    if(btn)btn.disabled=true;
    syncTimePickers(e.target);
    const f=new FormData(e.target);
    const data=Object.fromEntries(f);
    data.seats=Number(data.seats);
    data.budget=Number(data.budget);
    try{
      await api('/passenger-requests',{method:'POST',body:JSON.stringify(data)});
      closeModal();
      toast('Passenger request posted!');
      await refresh();
      if(page!=='find'){ requestTab='sent'; go('requests'); }
    }catch(err){
      toast(err.message);
      if(btn)btn.disabled=false;
    }
  };
}

async function cancelPassengerRequest(id){
  try{
    await api(`/passenger-requests/${id}/cancel`,{method:'POST'});
    toast('Passenger request cancelled.');
    await refresh();
    if(page!=='find'){ requestTab='sent'; requestsPage(); }
  }catch(err){
    toast(err.message);
  }
}

window.offerRideToPassengerById = function(reqId){
  const q = passengerReqs.find(x => x.id === reqId);
  if(!q) return;
  offerRideToPassenger(q.requester_id, q.requester_name, q.origin, q.destination, q.travel_date, q.seats);
};

window.offerRideToPassenger = function(studentId, studentName, origin, destination, date, seatsNeeded){
  let availableRides = myrides.filter(r => r.active && (r.kind === 'Permanent' ? r.max_day_seats : r.available_seats) >= 1);
  if(!availableRides.length){
    openModal(`<span class="eyebrow">NO OPEN RIDES</span>
      <h2>Offer a seat to ${esc(studentName)}</h2>
      <p class="muted">You don't have an active ride with open seats right now. Publish a ride first, then you can invite them!</p>
      <button class="btn lime" style="width:100%;margin-top:16px;" onclick="closeModal();openRideModal()">＋ Offer a ride first ↗</button>`);
    return;
  }
  openModal(`<span class="eyebrow">OFFER A SEAT</span>
    <h2>Offer ride to ${esc(studentName)}</h2>
    <p class="muted">Passenger requested trip: <b>${esc(origin)} → ${esc(destination)}</b> on ${esc(date)} (${seatsNeeded} seat needed).</p>
    <form id="offerpassengerform">
      <label>Choose which of your rides to offer</label>
      <select name="ride_id">
        ${availableRides.map(r => `<option value="${r.id}" data-kind="${r.kind}" data-days="${(r.days||[]).join(',')}">${esc(r.origin)} → ${esc(r.destination)} · ${r.kind} (${r.available_seats} seats free · Rs ${r.price})</option>`).join('')}
      </select>
      <div id="offerDays"></div>
      <label>Seats to offer</label>
      <input name="seats" type="number" min="1" max="4" value="${Math.min(seatsNeeded || 1, 4)}" required>
      <label>Personal message</label>
      <textarea name="message" rows="2" placeholder="Hi! Join my ride…">Hi ${esc(studentName)}, I have a seat available on my ride. Want to join?</textarea>
      <button class="btn lime" style="width:100%;margin-top:16px;">Send ride invitation ↗</button>
    </form>`);

  const drawOfferDays = () => {
    let s = $('#offerpassengerform select');
    if(!s) return;
    let o = s.selectedOptions[0], box = $('#offerDays');
    if(!o || o.dataset.kind !== 'Permanent'){
      box.innerHTML = '';
      return;
    }
    box.innerHTML = '<label>Choose recurring days</label><div class="days">' + (o.dataset.days||'').split(',').filter(Boolean).map(d => `<label class="day"><input type="checkbox" name="days" value="${d}" checked>${d.slice(0,3)}</label>`).join('') + '</div>';
  };
  drawOfferDays();
  $('#offerpassengerform select').onchange = drawOfferDays;

  $('#offerpassengerform').onsubmit = async (e) => {
    e.preventDefault();
    const btn=e.target.querySelector('button.btn.lime');
    if(btn)btn.disabled=true;
    let f = new FormData(e.target);
    let selectedDays = f.getAll('days');
    let opt = $('#offerpassengerform select').selectedOptions[0];
    if(opt.dataset.kind === 'Permanent' && !selectedDays.length){
      toast('Choose at least one recurring day.');
      if(btn)btn.disabled=false;
      return;
    }
    try{
      await api(`/rides/${f.get('ride_id')}/invite/${studentId}`, {
        method: 'POST',
        body: JSON.stringify({
          seats: Number(f.get('seats')),
          message: f.get('message'),
          days: selectedDays
        })
      });
      closeModal();
      toast(sentMessage('Invitation sent to ' + studentName + '!'));
      await refresh();
    }catch(err){
      toast(err.message);
      if(btn)btn.disabled=false;
    }
  };
};

function connectionsPage(){
  $('#view').innerHTML=`<div class="sectionhead">
    <div><h2>Confirmed Rides & Carpools</h2><div class="sub">All your approved instant trips and recurring carpool connections.</div></div>
  </div>
  <div class="panel" style="margin-bottom:18px;"><div class="sectionhead"><div><h3 style="margin:0">Permanent Partners</h3><div class="sub">Confirmed timetable-based carpool partners.</div></div><button class="btn soft" onclick="go('profile');openPermanentPartnerHub()">Manage partners</button></div>${partnerData.partners?.length?partnerData.partners.map(p=>`<div class="profile" style="justify-content:space-between;padding:12px 0;border-bottom:1px solid var(--line);"><div><b>${esc(p.name)}</b><div class="muted">${esc(p.student_id)} · ${esc(p.department)} · ${(p.shared_days||[]).join(', ')}</div>${p.phone?`<div class="muted">${esc(p.phone)}</div>`:'<div class="muted">Phone unavailable</div>'}</div><div>${p.phone?`<a class="btn soft" href="tel:${esc(p.phone)}">Call</a> <a class="btn lime" href="https://wa.me/${waNum(p.phone)}" target="_blank">WhatsApp</a>`:''}</div></div>`).join(''):'<div class="empty">No permanent partners confirmed yet.</div>'}</div>
  ${connections.length ? connections.map(c=>{
    return `<div class="panel" style="border-left:4px solid #9fb1dc;margin-bottom:16px;">
      <div class="row between">
        <div class="profile" style="cursor:pointer;" onclick="viewStudent(${c.other_id})" title="Click to view profile">
          ${initialsAvatar(c.name)}
          <div>
            <b>${esc(c.name)} ↗</b>
            <div class="muted">${esc(c.student_id)} · ${esc(c.department||'University / community member')}</div>
          </div>
        </div>
        <div style="display:flex;gap:6px;align-items:center;">
          <span class="tag ${c.kind==='Instant'?'orange':''}">${c.kind==='Instant'?'⚡ Instant Trip':'↻ Permanent'}</span>
          <span class="tag">${esc(c.my_role||'Connected')}</span>
        </div>
      </div>
      <div class="route" style="margin-top:14px;"><i></i>${esc(c.origin)} <span class="muted">→</span> ${esc(c.destination)}</div>
      <div class="row between" style="margin-top:10px;">
        <span class="muted">${c.kind==='Instant' ? 'Date: ' + esc(c.travel_date) : 'Days: ' + (c.days||[]).join(', ')} · ⏰ ${esc(c.departure_time)} ${c.return_time?'(Return '+esc(c.return_time)+')':''}</span>
        <b class="price">Rs ${Number(c.fare||c.price||0).toLocaleString()} <small class="muted">/ seat</small></b>
      </div>
      <div style="margin-top:14px;padding:14px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.08);border-radius:10px;">
        <div class="row between" style="align-items:center;flex-wrap:wrap;gap:10px;">
          <div>
            <div class="muted" style="font-size:11px;letter-spacing:0.5px;font-weight:700;">${esc(c.my_role==='Host (Driver)'?'PASSENGER PHONE NUMBER':'RIDE HOST PHONE NUMBER')}:</div>
            ${c.phone ? `
              <div style="font-size:17px;font-weight:800;color:#9fb1dc;margin-top:2px;">${esc(c.phone)}</div>
            ` : '<div class="muted" style="margin-top:2px;">Phone number not shared</div>'}
            <small class="muted">${c.seats} seat(s) reserved for this ride</small>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            ${c.phone ? `
              <a class="btn soft" href="tel:${esc(c.phone)}" style="text-decoration:none;font-size:12px;padding:8px 14px;">Call ${esc(c.phone)}</a>
              <a class="btn lime" href="https://wa.me/${waNum(c.phone)}" target="_blank" style="text-decoration:none;font-size:12px;padding:8px 14px;">Chat on WhatsApp</a>
            ` : ''}
            <button class="btn soft" style="font-size:12px;padding:8px 14px;" onclick="completeRide(${c.id})">✅ Mark Completed</button>
          </div>
        </div>
      </div>
      <div class="notice" style="margin-top:12px;">✅ Confirmed active trip. Direct contact details are verified. (Automatically archives 1 day after travel date, or click 'Mark Completed' when done).</div>
    </div>`;
  }).join('') : '<div class="panel empty">No confirmed rides right now. Completed rides are moved to Ride History!</div>'}`;
}

window.completeRide = async function(cnId){
  if(!confirm('Mark this ride as completed? It will be moved to Ride History for both host and passenger.')) return;
  try{
    await api('/connections/' + cnId + '/complete', { method: 'POST' });
    toast('Ride completed! Moved to Ride History.');
    await refresh();
    connectionsPage();
  }catch(e){
    toast(e.message);
  }
};

function profilePage(){
  if(me.is_quick){
    $('#view').innerHTML=`<div class="sectionhead">
      <div><h2>Community profile</h2><div class="sub">Your account is saved. Log in any time with your phone number and password.</div></div>
    </div>
    <div class="panel">
      <div class="profile">${initialsAvatar(me.name,'width:64px;height:64px;font-size:23px')}<div><h2 style="margin:0;font:800 23px Manrope">${esc(me.name)}</h2><div class="muted">${esc(me.department||"Community member")} · COMMUNITY ACCOUNT</div></div></div>
      <div class="notice" style="margin-top:14px">Your community account is saved. You can offer and request Instant rides, browse rides and receive notifications.</div>
      <label>Phone number (required)</label><input id="phone" type="tel" value="${esc(me.phone||'')}" placeholder="03XXXXXXXXX">
      <label>Email (for ride updates)</label><input id="email" type="email" value="${esc(realEmail())}" placeholder="you@example.com">
      <button class="btn soft" style="margin-top:10px" onclick="savePhone()">Save contact details</button>
    </div>
    <div class="panel danger-zone">
      <h3 style="margin:0;color:var(--red)">Delete account</h3>
      <div class="sub">Permanently delete your account, published rides, requests, and connections. This cannot be undone.</div>
      <button class="btn red" style="margin-top:12px" onclick="openDeleteAccountModal()">Delete account permanently</button>
    </div>`;
    return;
  }

  $('#view').innerHTML=`<div class="sectionhead">
    <div><h2>Your student profile</h2><div class="sub">Your UniLift student identity. Host rides or join someone else’s ride from this same account.</div></div>
  </div>
  <div class="panel">
    <div class="profile">
      ${initialsAvatar(me.name,'width:64px;height:64px;font-size:23px')}
      <div>
        <h2 style="margin:0;font:800 23px Manrope">${esc(me.name)}</h2>
        <div class="muted">${esc(me.student_id)} · ${esc(me.department||'your university')}${me.section?' · '+esc(me.section):''}</div>
      </div>
    </div>
    <div class="notice">Your name, roll number and department are visible to UniLift students. Phone number and private contact details are not public.</div>
    <label>Phone number</label>
    <input id="phone" placeholder="03xx-xxxxxxx" value="${esc(me.phone||'')}">
    <label>Email (for ride updates)</label><input id="email" type="email" value="${esc(realEmail())}" placeholder="you@example.com">
    <button class="btn soft" style="margin-top:10px" onclick="savePhone()">Save contact details</button>
    <div class="muted" style="margin-top:8px;">Your number is never public. It is revealed only to the other person after a ride is approved.</div>
  </div>
  <div class="panel">
    <div class="row between" style="align-items:center;flex-wrap:wrap;gap:10px;">
      <div><h3 style="margin:0">Permanent partner matching</h3><div class="sub">Find students with compatible university days and class timings.</div></div>
      <button class="btn lime" onclick="openPermanentPartnerHub()">Find My Permanent Partner ↗</button>
    </div>
    <label style="display:flex;gap:9px;align-items:center;margin-top:14px;"><input id="partnerVisibility" type="checkbox" ${me.permanent_match_opt_in===0?'':'checked'} onchange="setPartnerVisibility(this.checked)"> Show my profile in permanent partner suggestions</label>
    <div id="partnerHub" style="margin-top:14px;"></div>
  </div>
  <div class="panel">
    <div class="row between">
      <h3 style="margin:0">Timetable snapshot</h3>
      <button class="btn soft" onclick="toggleWeekProfile()">Complete timetable⌄</button>
    </div>
    <div class="sub">${esc(tt.roll_number||me.student_id)} · Automatically mapped by roll number.</div>
    <div id="profileweek" class="hidden">${weekHTML()}</div>
  </div>
  <div class="panel danger-zone">
    <h3 style="margin:0;color:var(--red)">Delete account</h3>
    <div class="sub">Permanently delete your account, rides, requests, timetable, and confirmed connections. This cannot be undone.</div>
    <button class="btn red" style="margin-top:12px" onclick="openDeleteAccountModal()">Delete account permanently</button>
  </div>`;
}

async function openNotifications(){
  try{notifications=await api('/notifications');}catch(e){toast(e.message);return;}
  openModal(`<div class="row between"><div><span class="eyebrow">YOUR ACTIVITY</span><h2 style="margin:4px 0">Notifications</h2></div><button class="btn soft" onclick="markAllNotificationsRead()">Mark all read</button></div>
    <div style="margin-top:12px">${notifications.length?notifications.map(n=>`<div class="panel" style="padding:12px;margin:8px 0;${n.read?'opacity:.7':''}"><div class="row between"><b>${esc(n.title)}</b>${n.read?'':'<span class="tag">New</span>'}</div><div class="muted" style="margin-top:5px">${esc(n.body)}</div><div class="row between" style="margin-top:8px"><small class="muted">${esc(n.created_at)}</small>${n.read?'':`<button class="btn soft" onclick="markOneNotificationRead(${n.id})">Mark read</button>`}</div></div>`).join(''):'<div class="empty">No notifications yet.</div>'}</div>`);
}
async function markOneNotificationRead(id){try{await api(`/notifications/${id}/read`,{method:'POST'});notifications=await api('/notifications');openNotifications();}catch(e){toast(e.message);}}
async function markAllNotificationsRead(){try{await api('/notifications/read-all',{method:'POST'});notifications=await api('/notifications');openNotifications();}catch(e){toast(e.message);}}

async function setPartnerVisibility(enabled){
  try{ await api('/permanent-match-preference',{method:'POST',body:JSON.stringify({enabled})}); me.permanent_match_opt_in=enabled?1:0; toast(enabled?'Visible in partner suggestions.':'Hidden from partner suggestions.'); }
  catch(e){toast(e.message); const el=$('#partnerVisibility'); if(el)el.checked=!enabled;}
}

async function sendPermanentPartnerRequest(studentId,studentName){
  try{
    await api(`/permanent-partners/requests/${studentId}`,{method:'POST',body:JSON.stringify({message:'Would you like to become permanent carpool partners?'})});
    toast(sentMessage(`Partner request sent to ${studentName}.`));
    partnerData=await api('/permanent-partners/requests').catch(()=>partnerData);
    if(page==='profile') await openPermanentPartnerHub();
  }catch(e){toast(e.message);}
}

async function openPermanentPartnerHub(){
  const host=$('#partnerHub'); if(!host)return;
  host.innerHTML='<div class="muted">Finding compatible students…</div>';
  try{
    const [matches,requests]=await Promise.all([api('/permanent-partners/matches'),api('/permanent-partners/requests')]);
    partnerData=requests;
    host.innerHTML=`<div class="sectionhead"><div><h3 style="margin:0">Your permanent partners</h3><div class="sub">Confirmed connections</div></div></div>
      ${requests.partners.length?requests.partners.map(p=>`<div class="profile" style="justify-content:space-between;margin:8px 0;padding:10px;border:1px solid var(--line);border-radius:12px;"><div><b>${esc(p.name)}</b><div class="muted">${esc(p.student_id)} · ${esc(p.department)} · ${(p.shared_days||[]).join(', ')}</div></div><button class="btn soft" onclick="endPermanentPartner(${p.id})">End connection</button></div>`).join(''):'<div class="empty">No confirmed permanent partners yet.</div>'}
      ${requests.incoming.length?`<div class="sectionhead" style="margin-top:18px"><div><h3 style="margin:0">Incoming requests</h3></div></div>${requests.incoming.map(q=>`<div class="panel" style="padding:12px;margin:8px 0;"><b>${esc(q.sender_name)}</b> · ${q.compatibility}% compatibility<div class="muted">Shared days: ${q.shared_days.join(', ')||'—'} ${q.message?'<br>'+esc(q.message):''}</div><div class="row" style="margin-top:10px"><button class="btn lime" onclick="reviewPermanentPartnerRequest(${q.id},${q.sender_id})">Review timetable before accepting</button><button class="btn soft" onclick="decidePartnerRequest(${q.id},'Decline')">Decline</button></div></div>`).join('')}`:''}
      ${requests.outgoing.length?`<div class="sectionhead" style="margin-top:18px"><div><h3 style="margin:0">Sent requests</h3></div></div>${requests.outgoing.map(q=>`<div class="muted" style="padding:7px 0">To ${esc(q.recipient_name)} · ${q.status}</div>`).join('')}`:''}
      <div class="sectionhead" style="margin-top:18px"><div><h3 style="margin:0">Compatible students</h3><div class="sub">Ranked using shared days and similar first/last class times.</div></div></div>
      ${matches.length?matches.map(m=>`<div class="profile" style="justify-content:space-between;margin:8px 0;padding:12px;border:1px solid var(--line);border-radius:12px;"><div><b>${esc(m.name)}</b><div class="muted">${esc(m.student_id)} · ${esc(m.department)}</div><div class="muted">${m.compatibility}% compatibility · ${m.shared_days.join(', ')}</div></div><div>${m.connected?'<span class="tag">Connected</span>':m.request_status==='Pending'?'<span class="tag">Request sent</span>':m.request_status.startsWith('Incoming')?'<span class="tag">Incoming request</span>':`<button class="btn lime" onclick="sendPermanentPartnerRequest(${m.id},decodeURIComponent('${encArg(m.name)}'))">Connect</button>`}</div></div>`).join(''):'<div class="empty">No compatible students found yet. Matching requires timetable data and visibility enabled.</div>'}`;
  }catch(e){host.innerHTML=`<div class="notice">${esc(e.message)}</div>`;}
}

async function reviewPermanentPartnerRequest(requestId, senderId){
  try{
    const profile=await api(`/students/${senderId}`);
    if(profile.is_quick||profile.is_guest||!profile.schedule||!Object.keys(profile.schedule).length){
      toast('This account does not have a verified timetable.');return;
    }
    openModal(`<span class="eyebrow">PARTNER REQUEST REVIEW</span><h2>${esc(profile.name)}'s complete timetable</h2>
      <div class="row between"><div class="muted">${esc(profile.student_id)} · ${esc(profile.department||'')}</div>${profile.compatibility!==null&&profile.compatibility!==undefined?`<span class="tag">${profile.compatibility}% compatibility</span>`:'<span class="tag">Timetable available</span>'}</div>
      <div style="max-height:52vh;overflow:auto;margin-top:12px">${renderWeekSchedule(profile.schedule)}</div>
      <div class="notice">Check the full weekly timetable and match percentage before accepting this permanent partner request.</div>
      <div class="row" style="margin-top:14px"><button class="btn lime" onclick="closeModal();decidePartnerRequest(${requestId},'Accept')">Accept connection</button><button class="btn red" onclick="closeModal();decidePartnerRequest(${requestId},'Decline')">Decline</button></div>`);
  }catch(e){toast(e.message);}
}

async function decidePartnerRequest(id,decision){
  try{await api(`/permanent-partners/requests/${id}/decision`,{method:'POST',body:JSON.stringify({decision})});toast(`Request ${decision.toLowerCase()}ed.`);await openPermanentPartnerHub();}
  catch(e){toast(e.message);}
}

async function endPermanentPartner(id){
  if(!confirm('End this permanent partner connection?'))return;
  try{await api(`/permanent-partners/${id}`,{method:'DELETE'});toast('Connection ended.');await openPermanentPartnerHub();}
  catch(e){toast(e.message);}
}

function toggleWeekProfile(){
  $('#profileweek').classList.toggle('hidden');
}

function openModal(html){
  $('#modalroot').innerHTML=`<div class="modalback" onclick="if(event.target===this)closeModal()"><div class="modal"><button class="close" onclick="closeModal()">×</button>${html}</div></div>`;
}

function closeModal(){
  $('#modalroot').innerHTML='';
}

function openRideModal(){
  openModal(`<span class="eyebrow">SHARE YOUR COMMUTE</span>
    <h2>Offer a ride</h2>
    <p class="muted">${me.is_quick ? 'Community accounts can publish Instant rides.' : 'Any university student can offer a ride. You can still request rides from others using the same account.'}</p>
    <form id="rideform">
      <label>Ride type</label>
      <select name="kind" id="kind" onchange="rideKindChanged()">
        <option>Instant</option>
        ${me.is_quick?'':'<option>Permanent</option>'}
      </select>
      <div class="fieldgrid">
        <div><label>Pickup area</label><input name="origin" required placeholder="e.g. Gulshan-e-Iqbal"></div>
        <div><label>Destination</label><input name="destination" required ></div>
        <div>${timePickerMarkup("departure_time","Departure time")}</div>
        <div id="datefield"><label>Date</label><input name="travel_date" type="date" min="${new Date().toISOString().slice(0,10)}" value="${new Date().toISOString().slice(0,10)}"></div>
        <div><label>Available seats</label><input name="seats_total" type="number" min="1" max="8" value="2" required></div>
        <div><label>Full fare to destination, per seat (Rs)</label><input name="price" type="number" min="0" placeholder="e.g. 250" required></div>
        <div><label>Vehicle (optional)</label><input name="vehicle" placeholder="e.g. Corolla"></div>
      </div>
      <div class="ride-route-editor" style="margin-top:12px;">
        <div class="ride-route-editor-head">
          <div><label>Intermediate stops (optional)</label><small class="muted">Add places along the route and set each stop fare.</small></div>
          <button type="button" class="btn soft sm" onclick="addRouteStop()">＋ Add stop</button>
        </div>
        <div id="route-stops"></div>
      </div>
      <div id="daysfield" class="hidden">
        <label>Recurring days</label>
        <div class="days">${days.slice(0,5).map(d=>`<label class="day"><input type="checkbox" name="days" value="${d}">${d.slice(0,3)}</label>`).join('')}</div>
      </div>
      <label>Notes (optional)</label>
      <textarea name="notes" rows="2" placeholder="Pickup point, luggage, preferences…"></textarea>
      <button class="btn lime" style="width:100%;margin-top:18px">Publish ride ↗</button>
    </form>`);
  $('#rideform').onsubmit=submitRide;
}

function addRouteStop(value='',cost=0){
  const wrap=$('#route-stops');
  if(!wrap)return;
  const row=document.createElement('div');
  row.className='row route-stop-row';
  row.style.marginTop='8px';
  row.innerHTML=`<input class="route-stop-input" maxlength="150" placeholder="Intermediate location" value="${esc(value)}" required><input class="route-stop-price" type="number" min="1" max="100000" value="${cost>0?Number(cost):''}" required aria-label="Fare to get off at this stop" placeholder="Stop fare (Rs)"><button type="button" class="btn soft sm" aria-label="Remove stop">Remove</button>`;
  row.querySelector('button').onclick=()=>row.remove();
  wrap.appendChild(row);
}

function rideKindChanged(){
  let p=$('#kind').value==='Permanent';
  $('#datefield').classList.toggle('hidden',p);
  $('#daysfield').classList.toggle('hidden',!p);
}

async function submitRide(e){
  e.preventDefault();
  const btn=e.target.querySelector('button.btn.lime');
  if(btn)btn.disabled=true;
  syncTimePickers(e.target);
  let f=new FormData(e.target),o=Object.fromEntries(f);
  o.days=f.getAll('days');
  const stopRows=[...document.querySelectorAll('#route-stops .route-stop-row')];
  o.route_stops=stopRows.map(row=>row.querySelector('.route-stop-input').value.trim()).filter(Boolean);
  o.stop_prices={};
  stopRows.forEach(row=>{const name=row.querySelector('.route-stop-input').value.trim();if(name)o.stop_prices[name]=Number(row.querySelector('.route-stop-price').value||0);});
  o.seats_total=Number(o.seats_total);
  o.price=Number(o.price);
  if(!o.travel_date)o.travel_date=null;
  try{
    await api('/rides',{method:'POST',body:JSON.stringify(o)});
    closeModal();
    toast('Your ride is live!');
    await refresh();
    go('offers');
  }catch(err){
    toast(err.message);
    if(btn)btn.disabled=false;
  }
}

function askJoin(id,kind,rideDaysRaw='',routeRaw=''){
  let decodedDays=rideDaysRaw?decodeURIComponent(rideDaysRaw):'';
  let rideDays=decodedDays?decodedDays.split(',').filter(Boolean):[];
  let routeData=routeRaw?JSON.parse(decodeURIComponent(routeRaw)):[];
  let route=Array.isArray(routeData)?routeData:(routeData.route||[]);
  let stopPrices=Array.isArray(routeData)?{}:(routeData.stop_prices||{});
  openModal(`<span class="eyebrow">RIDE REQUEST</span>
    <h2>Request your seat</h2>
    <p class="muted">The host will review your request. Phone details are shared only after approval.</p>
    <form id="joinform">
      ${route.length>2?`<label>Pickup location</label><select name="pickup" required>${route.slice(0,-1).map(x=>`<option>${esc(x)}</option>`).join('')}</select><label>Drop-off location</label><select name="dropoff" required>${route.slice(1).map(x=>`<option>${esc(x)}</option>`).join('')}</select>`:''}
      <div class="notice" id="fareestimate">Estimated contribution: Rs ${Number((rides.find(r=>r.id===id)||{}).price||0).toLocaleString()} per seat</div>
      <label>Number of seats</label>
      <input name="seats" type="number" min="1" max="4" value="1">
      <label>Message (optional)</label>
      <textarea name="message" rows="3" placeholder="Hi! I'd like to join this ride."></textarea>
      ${kind==='Permanent'?'<label>Choose the days you want (required)</label><div class="days">'+rideDays.map(d=>`<label class="day"><input type="checkbox" name="days" value="${d}" checked>${d.slice(0,3)}</label>`).join('')+'</div>':''}
      <button class="btn lime" style="width:100%;margin-top:18px">Send request ↗</button>
    </form>`);

  const updateFareEstimate=()=>{
    const ride=rides.find(r=>r.id===id)||{};
    const base=Number(ride.price||0);
    const pickup=$('#joinform [name="pickup"]')?.value||route[0];
    const dropoff=$('#joinform [name="dropoff"]')?.value||route[route.length-1];
    // getting off at an intermediate stop costs that stop's fare; the last stop costs the full fare
    const i=route.indexOf(dropoff);
    const total=(i>0&&i<route.length-1&&Number(stopPrices[dropoff])>0)?Number(stopPrices[dropoff]):base;
    const box=$('#fareestimate');if(box)box.textContent=`Estimated contribution: Rs ${total.toLocaleString()} per seat`;
  };
  $('#joinform [name="pickup"]')?.addEventListener('change',updateFareEstimate);
  $('#joinform [name="dropoff"]')?.addEventListener('change',updateFareEstimate);
  updateFareEstimate();

  $('#joinform').onsubmit=async e=>{
    e.preventDefault();
    const btn=e.target.querySelector('button.btn.lime');
    if(btn)btn.disabled=true;
    let f=new FormData(e.target);
    let chosen=f.getAll('days');
    if(route.length>2 && route.indexOf(f.get('pickup')) >= route.indexOf(f.get('dropoff'))){
      toast('Choose a pickup that comes before your drop-off.');
      if(btn)btn.disabled=false;
      return;
    }
    if(kind==='Permanent'&&!chosen.length){
      toast('Choose at least one recurring day.');
      if(btn)btn.disabled=false;
      return;
    }
    const endpoint = kind==='Permanent' ? `/rides/${id}/permanent-request` : `/rides/${id}/request`;
    try{
      await api(endpoint,{
        method:'POST',
        body:JSON.stringify({seats:Number(f.get('seats')),message:f.get('message'),days:chosen,pickup:f.get('pickup')||'',dropoff:f.get('dropoff')||''})
      });
      closeModal();
      toast(sentMessage('Request sent to the owner.'));
      await refresh();
      requestTab='sent';
      go('requests');
    }catch(err){
      toast(err.message);
      if(btn)btn.disabled=false;
    }
  };
}

async function viewStudent(id){
  try{
    let s=await api(`/students/${id}`),d=today(),classes=s.schedule?.[d]||[];
    let compatibility=(s.compatibility!==undefined&&s.compatibility!==null)?s.compatibility:null;
    const displayName = s.is_guest ? 'Guest' : s.name;
    const isSelf = me && s.id === me.id;
    openModal(`<span class="eyebrow">${s.is_quick ? 'COMMUNITY ACCOUNT · NOT VERIFIED' : 'UNILIFT STUDENT PROFILE'}</span>
      <div class="profile" style="margin-top:14px;align-items:center;">
        ${initialsAvatar(displayName,'width:52px;height:52px;font-size:20px;')}
        <div>
          <h2 style="margin:0;font-size:20px;">${esc(displayName)}</h2>
          <div class="muted">${esc(s.student_id)} · ${esc(s.department||'University / community member')}</div>
          ${compatibility!==null?`<div class="tag" style="margin-top:5px">${compatibility}% timetable compatibility</div>`:''}
          ${s.phone ? `<div style="margin-top:6px;display:flex;gap:8px;">
            <a class="btn soft" href="tel:${esc(s.phone)}" style="text-decoration:none;font-size:11px;padding:4px 10px;">Call ${esc(s.phone)}</a>
            <a class="btn lime" href="https://wa.me/${waNum(s.phone)}" target="_blank" style="text-decoration:none;font-size:11px;padding:4px 10px;">WhatsApp</a>
          </div>` : '<div class="muted" style="font-size:11px;margin-top:4px;">Phone shared after ride approval</div>'}
        </div>
      </div>
      ${s.is_guest ? `
        <div class="notice" style="margin-top:16px;">Temporary Guest session — university timetable is not associated with Community accounts.</div>
      ` : (s.is_quick ? `
        <div class="notice" style="margin-top:16px;">Community account. Instant rides are available on this account.</div>
      ` : (!Object.keys(s.schedule || {}).length ? `
        <div class="notice" style="margin-top:16px;">This student's university timetable is private.</div>
      ` : `
        <div class="row between" style="margin-top:20px;align-items:center;">
          <h3 style="margin:0;font-size:15px;">Today's Classes · <span class="tag">${d}</span></h3>
          <button class="btn soft" id="studentweekbtn" style="font-size:12px;padding:5px 12px;" onclick="toggleStudentWeek()">Complete Timetable ⌄</button>
        </div>
        <div class="timetable" style="margin-top:10px;max-height:200px;overflow-y:auto;">
          ${classes.length?classes.map(c=>`<div class="classrow"><div class="time">${esc(c.start)} – ${esc(c.end)}</div><div><b>${esc(courseName(c))}</b><small>${esc(c.teacher||'')} ${esc(c.location||'')}</small></div>${c.conflict?'<span class="tag clash">CLASH</span>':''}</div>`).join(''):'<div class="empty">No classes scheduled for today.</div>'}
        </div>
        <div id="studentweekview" class="hidden" style="margin-top:14px;max-height:280px;overflow-y:auto;">
          <div style="font-size:12px;font-weight:700;color:#9fb1dc;margin-bottom:8px;">FULL WEEKLY SCHEDULE:</div>
          ${renderWeekSchedule(s.schedule)}
        </div>
      `))}
      ${!isSelf && !s.is_quick && !s.is_guest ? `
        <div class="profile-actions" style="margin-top:16px;">
          <button class="btn lime" onclick="closeModal();sendPermanentPartnerRequest(${s.id},decodeURIComponent('${encArg(displayName)}'))">Request permanent partner connection</button>
          <button class="btn soft" onclick="closeModal();inviteStudent(${s.id},decodeURIComponent('${encArg(displayName)}'))">Invite to my ride</button>
        </div>
      ` : ''}`);
  }catch(e){
    toast(e.message);
  }
}

window.toggleStudentWeek = function(){
  let el=$('#studentweekview'), btn=$('#studentweekbtn');
  if(!el) return;
  el.classList.toggle('hidden');
  if(btn) btn.textContent = el.classList.contains('hidden') ? 'Complete Timetable ⌄' : 'Hide Timetable ⌃';
};

function inviteStudent(id,name){
  let activeOffers = myrides.filter(r=>r.active && (r.kind==='Permanent'?r.max_day_seats:r.available_seats)>0);
  if(!activeOffers.length){
    toast('Offer a ride first, then invite students.');
    return;
  }
  openModal(`<span class="eyebrow">SEND INVITATION</span>
    <h2>Invite ${esc(name)}</h2>
    <form id="inviteform">
      <label>Select one of your rides</label>
      <select name="ride_id">
        ${activeOffers.map(r=>`<option value="${r.id}" data-kind="${r.kind}" data-days="${(r.days||[]).join(',')}">${esc(r.origin)} → ${esc(r.destination)} · ${r.kind}</option>`).join('')}
      </select>
      <div id="inviteDays"></div>
      <label>Seats</label>
      <input name="seats" type="number" min="1" value="1">
      <label>Message</label>
      <textarea name="message" rows="2" placeholder="Want to join my ride?"></textarea>
      <button class="btn lime" style="width:100%;margin-top:18px">Send invitation ↗</button>
    </form>`);

  updateInviteDays();
  $('#inviteform select').onchange=updateInviteDays;
  $('#inviteform').onsubmit=async e=>{
    e.preventDefault();
    const btn=e.target.querySelector('button.btn.lime');
    if(btn)btn.disabled=true;
    let f=new FormData(e.target);
    let selectedDays=f.getAll('days');
    let opt=$('#inviteform select').selectedOptions[0];
    if(opt.dataset.kind==='Permanent'&&!selectedDays.length){
      toast('Choose at least one day for this permanent invitation.');
      if(btn)btn.disabled=false;
      return;
    }
    try{
      await api(`/rides/${f.get('ride_id')}/invite/${id}`,{
        method:'POST',
        body:JSON.stringify({seats:Number(f.get('seats')),message:f.get('message'),days:selectedDays})
      });
      closeModal();
      toast(sentMessage('Invitation sent.'));
      await refresh();
    }catch(err){
      toast(err.message);
      if(btn)btn.disabled=false;
    }
  };
}

async function updateInviteDays(){
  let s=$('#inviteform select');
  if(!s)return;
  let o=s.selectedOptions[0],box=$('#inviteDays');
  if(!o||o.dataset.kind!=='Permanent'){
    box.innerHTML='';
    return;
  }
  box.innerHTML='<label>Invite for these recurring days</label><div class="days">'+(o.dataset.days||'').split(',').filter(Boolean).map(d=>`<label class="day"><input type="checkbox" name="days" value="${d}">${d.slice(0,3)}</label>`).join('')+'</div>';
}

async function decide(id,decision){
  try{
    await api(`/requests/${id}/decision`,{method:'POST',body:JSON.stringify({decision})});
    if(decision==='Accepted'){
      await refresh();
      openModal(`<span class="eyebrow">RIDE CONFIRMED</span>
        <h2 style="margin-top:8px;">Booking Approved!</h2>
        <p class="muted">You and the rider are now officially connected for this commute.</p>
        <div class="notice" style="margin-top:14px;">
          The trip has been saved in your <b>Confirmed Rides</b> section where direct phone number, Call button, and WhatsApp chat link are available.
        </div>
        <div class="row" style="margin-top:18px;gap:10px;">
          <button class="btn lime" style="flex:1;" onclick="closeModal();go('connections');">Go to Confirmed Rides ↗</button>
          <button class="btn soft" onclick="closeModal();requestsPage();">Stay on Requests</button>
        </div>`);
    } else {
      toast(`Request ${decision.toLowerCase()}.`);
      await refresh();
      requestsPage();
    }
  }catch(e){
    toast(e.message);
  }
}

function realEmail(){
  const e=me?.email||'';
  return e.endsWith('.local')?'':e;
}

function sentMessage(text){
  return realEmail()?`${text} You will receive an email when they respond.`:`${text} Add your email in Profile to receive email updates.`;
}

async function savePhone(){
  try{
    const emailVal=($('#email').value||'').trim().toLowerCase();
    await api('/profile',{method:'POST',body:JSON.stringify({phone:$('#phone').value,email:emailVal})});
    me.phone=$('#phone').value;
    if(emailVal)me.email=emailVal;
    toast('Contact details saved.');
  }catch(e){
    toast(e.message);
  }
}

async function offersPage() {
  const mine = myrides.filter(ride => ride.active);
  $('#view').innerHTML = `
  <div class="sectionhead">
    <div><h2>Your ride offers</h2><div class="sub">Manage the rides you have published.</div></div>
    <button class="btn lime" onclick="openRideModal()">＋ Offer a ride</button>
  </div>
  <div class="offer-list">
    ${mine.length ? mine.map(ride => {
      const route = ride.route?.length ? ride.route : [ride.origin, ...(ride.route_stops || []), ride.destination];
      const dateLabel = ride.kind === 'Instant' ? (ride.travel_date || 'Date not set') : (ride.days || []).join(', ');
      const seatsLeft = ride.available_seats ?? 0;
      const stopPrices = ride.stop_prices || {};
      return `
      <article class="ride offer-card">
        <div class="offer-card-head">
          <div class="offer-title">
            <b>${esc(ride.origin)} <span>→</span> ${esc(ride.destination)}</b>
            <small>${ride.kind === 'Instant' ? 'One-time ride' : 'Recurring carpool'}${ride.vehicle ? ` · ${esc(ride.vehicle)}` : ''}</small>
          </div>
          <div class="offer-tags">
            <span class="tag ${ride.kind === 'Instant' ? 'orange' : ''}">${ride.kind === 'Instant' ? '⚡ Instant' : '↻ Permanent'}</span>
            <span class="tag ${seatsLeft > 0 ? 'dark' : 'clash'}">${seatsLeft > 0 ? `${seatsLeft} seat(s) left` : 'Fully booked'}</span>
          </div>
        </div>
        <div class="offer-meta">
          <div><small>Departure</small><b>${esc(ride.departure_time || '—')}</b></div>
          <div><small>${ride.kind === 'Instant' ? 'Travel date' : 'Days'}</small><b>${esc(dateLabel || '—')}</b></div>
          <div><small>Full fare</small><b>Rs ${Number(ride.price || 0).toLocaleString()}</b></div>
          <div><small>Seats</small><b>${Number(ride.available_seats || 0)} / ${Number(ride.seats_total || 0)} left</b></div>
        </div>
        <div class="offer-route">
          <small>Route &amp; stop fares</small>
          <div class="offer-stops-track">
            ${route.map((stop, index, all) => {
              const isEndpoint = index === 0 || index === all.length - 1;
              const isStart = index === 0;
              const fare = isStart ? 0 : (isEndpoint ? Number(ride.price || 0) : Number(stopPrices[stop] || 0));
              const label = isStart ? 'Pickup' : (isEndpoint ? 'Destination' : 'Stop');
              return `${index ? '<span class="offer-arrow">→</span>' : ''}<span class="stop-chip ${isEndpoint ? 'endpoint' : ''}"><small>${label}</small><b>${esc(stop)}</b>${fare > 0 ? `<span class="stop-chip-fare">Rs ${fare.toLocaleString()}</span>` : ''}</span>`;
            }).join('')}
          </div>
        </div>
        <div class="offer-card-footer">
          <span class="offer-status"><i></i> Active offer</span>
          <div class="offer-actions">
            <button class="btn soft sm" onclick="openRouteStopsModal(${ride.id},'${encArg(JSON.stringify({stops:ride.route_stops||[],prices:ride.stop_prices||{}}))}')">Edit stops</button>
            <button class="btn soft sm" onclick="go('requests')">Requests</button>
            <button class="btn red sm" onclick="closeMyRide(${ride.id})">Close offer</button>
          </div>
        </div>
      </article>`;
    }).join('') : '<div class="panel empty">You have not published any active rides yet. Click ＋ Offer a ride to get started!</div>'}
  </div>`;
}

function openRouteStopsModal(id, stopsRaw=''){
  let stops=[],prices={};
  try{const parsed=stopsRaw?JSON.parse(decodeURIComponent(stopsRaw)):[];stops=Array.isArray(parsed)?parsed:(parsed.stops||[]);prices=parsed.prices||{};}catch{}
  openModal(`<span class="eyebrow">EDIT RIDE ROUTE</span><h2>Intermediate stops</h2>
    <p class="muted">Add, edit or remove stops. Start and destination remain unchanged.</p>
    <form id="routeeditform">
      <div id="route-stops"></div>
      <button type="button" class="btn soft" onclick="addRouteStop()">＋ Add stop</button>
      <button class="btn lime" style="width:100%;margin-top:16px">Save route</button>
    </form>`);
  stops.forEach(stop=>addRouteStop(stop,prices[stop]||0));
  $('#routeeditform').onsubmit=async e=>{
    e.preventDefault();
    const btn=e.target.querySelector('button.btn.lime');if(btn)btn.disabled=true;
    const rows=[...document.querySelectorAll('#route-stops .route-stop-row')];
    const route_stops=rows.map(row=>row.querySelector('.route-stop-input').value.trim()).filter(Boolean);
    const stop_prices={};rows.forEach(row=>{const name=row.querySelector('.route-stop-input').value.trim();if(name)stop_prices[name]=Number(row.querySelector('.route-stop-price').value||0);});
    try{
      await api(`/rides/${id}/route`,{method:'PUT',body:JSON.stringify({route_stops,stop_prices})});
      closeModal();await refresh();offersPage();toast('Ride route updated.');
    }catch(err){toast(err.message);if(btn)btn.disabled=false;}
  };
}

window.closeMyRide = async function(id){
  if(!confirm('Are you sure you want to close this ride offer? No more passengers will be able to book.')) return;
  try {
    await api('/rides/' + id + '/close', { method: 'POST' });
    toast('Ride offer closed.');
    await refresh();
    offersPage();
  } catch(e) {
    toast(e.message);
  }
};

function historyPage() {
  if(historyData===null){
    $('#view').innerHTML = `<div class="sectionhead"><div><h2>Ride history</h2><div class="sub">Completed rides and past trip records.</div></div></div><div class="panel empty">Loading ride history…</div>`;
    return;
  }
  const history = historyData;

  $('#view').innerHTML = `<div class="sectionhead">
    <div><h2>Ride history</h2><div class="sub">Completed rides and past trip records.</div></div>
  </div>
  ${history.length ? history.map(ride => `
    <article class="panel" style="margin-bottom:16px;">
      <div class="row between">
        <div style="display:flex;gap:8px;align-items:center;">
          <span class="tag ${ride.relation==='Offered'?'lime':'orange'}">${ride.relation==='Offered'?'You Offered':'You Joined'}</span>
          <span class="tag dark">✅ Completed</span>
        </div>
        <span class="muted">${esc(ride.travel_date || 'Past date')} · ${esc(ride.departure_time)}</span>
      </div>
      <div class="route" style="margin-top:12px;"><i></i>${esc(ride.origin)} <span class="muted">→</span> ${esc(ride.destination)}</div>
      <div class="row between" style="margin-top:10px;font-size:13px;">
        <div>
          ${ride.relation==='Offered' ? `
            ${ride.participants && ride.participants.length ? `
              <div class="muted"><b>Passenger(s):</b> ${ride.participants.map(p => `${esc(p.name)} (${esc(p.student_id)}) - ${p.seats} seat(s) ${p.phone ? ''+esc(p.phone) : ''}`).join(' | ')}</div>
            ` : '<div class="muted">No passengers booked this ride.</div>'}
          ` : `
            <div class="muted"><b>Driver:</b> ${esc(ride.owner_name)} ${ride.owner_phone ? ''+esc(ride.owner_phone) : '(Private)'} · <b>${ride.reserved_seats||1} seat(s)</b></div>
          `}
        </div>
        <b>Rs ${Number(ride.price).toLocaleString()} <small class="muted">/ seat</small></b>
      </div>
    </article>
  `).join('') : '<div class="panel empty">No past rides in history yet. When a ride is completed or passes its date, it will be saved here!</div>'}`;
}

function communityPage() {
  $('#view').innerHTML = `<div class="sectionhead">
    <div><h2>Meet the community</h2><div class="sub">Discover verified university students, check their public profiles and connect.</div></div>
  </div>
  <div class="panel">
    <input id="communitysearch" placeholder="Search name or roll number…" oninput="filterCommunity()">
    <div id="communitylist" class="grid" style="margin-top:14px">${studentCards(students)}</div>
  </div>`;
}

function filterCommunity() {
  const query = $('#communitysearch').value.toLowerCase();
  $('#communitylist').innerHTML = studentCards(students.filter(student => `${student.name} ${student.student_id} ${student.department}`.toLowerCase().includes(query)));
}

function renderFindRideView(matches = []) {
  $('#view').innerHTML = `<div class="sectionhead find-head">
    <div><h2>Find a ride</h2><div class="sub">Find a seat or post a request across UniLift.</div></div>
    <button class="btn lime" onclick="openPassengerRequestModal()">＋ Request a ride</button>
  </div>
  <div class="tabs find-tabs" style="margin-top:4px">
    <button class="tab ${findSection==='rides'?'active':''}" data-find="rides" onclick="showFindRideSection('rides')">Available Rides (${rides.length})</button>
    <button class="tab ${findSection==='passengers'?'active':''}" data-find="passengers" onclick="showFindRideSection('passengers')">Passengers Needing a Ride (${passengerReqs.length})</button>
    ${!me.is_quick?`<button class="tab ${findSection==='permanent'?'active':''}" data-find="permanent" onclick="showFindRideSection('permanent')">↻ Timetable Match Offers (${recommended.length})</button>`:''}
  </div>
  <div class="panel find-search-panel ${findSection==='rides'?'':'hidden'}" id="ridesearchpanel">
    <div class="fieldgrid find-search-grid">
      <div class="find-field-origin"><label for="searchorigin">Pickup area</label><input id="searchorigin" placeholder="e.g. Gulshan" onkeydown="if(event.key==='Enter')runRideSearch()" oninput="runRideSearch()"></div>
      <div class="find-field-dest"><label for="searchdestination">Destination</label><input id="searchdestination" placeholder="e.g. Area" onkeydown="if(event.key==='Enter')runRideSearch()" oninput="runRideSearch()"></div>
      <div class="find-field-date"><label for="searchdate">Ride date (instant)</label><input id="searchdate" type="date" onchange="runRideSearch()"></div>
      <div class="find-field-time"><label for="searchtime" title="Exact 24-hour filter">Departure time</label><input id="searchtime" type="time" onchange="runRideSearch()"></div>
      <div class="find-field-kind"><label for="searchkind">Ride type</label><select id="searchkind" onchange="runRideSearch()"><option value="All">All rides</option><option value="Instant">Instant rides</option><option value="Permanent">Permanent rides</option></select></div>
      <div class="find-search-actions">
        <button class="btn lime" onclick="runRideSearch()">Search</button>
        <button class="btn soft" onclick="resetRideSearch()">Reset</button>
      </div>
    </div>
  </div>
  <div id="find-ride-section"></div>`;
  window.findRideMatches=matches;
  showFindRideSection(findSection);
}
function showFindRideSection(which){
  findSection=which==='passengers'?'passengers':(which==='permanent'?'permanent':'rides');
  const host=$('#find-ride-section');
  if(!host)return;
  document.querySelectorAll('[data-find]').forEach(b=>b.classList.toggle('active',b.dataset.find===findSection));
  const sp=$('#ridesearchpanel');
  if(sp)sp.classList.toggle('hidden',findSection!=='rides');
  if(findSection==='permanent'){
    host.innerHTML=`<div class="sectionhead"><div><h2>Recurring Ride Matches</h2><div class="sub">FAST timetable-based matches, using verified FAST roll numbers and the available FAST timetable dataset.</div></div><button class="btn soft" onclick="openCommunityMatches()">Best community matches</button></div><div class="panel">${recommended.length?rideCards(recommended):'<div class="empty">No active permanent ride offers match your timetable right now.</div>'}</div>`;
  }else if(findSection==='passengers'){
    host.innerHTML=`<div class="sectionhead"><div><h2>Passengers Needing a Ride</h2><div class="sub">Offer an available seat to a student requesting transport.</div></div></div><div class="panel">${passengerReqs.length?passengerReqs.map(q=>renderPassengerCard(q)).join(''):'<div class="empty">No passenger requests posted right now.</div>'}</div>`;
  }else{
    const matches=window.findRideMatches||[];
    host.innerHTML=`<div class="sectionhead"><div><h2>Available Rides</h2><div class="sub">Car and bike seats shared by the community.</div></div></div><div id="searchresults">${rideCards(rides)}</div>${matches.length?`<div class="sectionhead" style="margin-top:22px"><div><h2>Timetable-based suggestions</h2><div class="sub">Recurring matches based on your timetable.</div></div></div>${rideCards(matches)}`:''}`;
    runRideSearch();
  }
}

function findRidePage() {
  // Draws instantly from the data already in memory; the silent sync keeps it fresh.
  renderFindRideView(recommended);
}

function normalizePlace(value){
  return (value||'').toLocaleLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g,'').replace(/[^a-z0-9]/g,'');
}
function placeMatches(candidate, query){
  const a=normalizePlace(candidate),b=normalizePlace(query);
  if(!b)return true;
  if(a.includes(b)||b.includes(a))return true;
  // Bounded edit distance: tolerate small typing errors without broadening date/type filters.
  if(Math.min(a.length,b.length)<4)return false;
  let prev=Array.from({length:b.length+1},(_,i)=>i);
  for(let i=1;i<=a.length;i++){
    const cur=[i];
    for(let k=1;k<=b.length;k++)cur[k]=Math.min(cur[k-1]+1,prev[k]+1,prev[k-1]+(a[i-1]===b[k-1]?0:1));
    if(Math.min(...cur)>2)return false;
    prev=cur;
  }
  return prev[b.length]<=2;
}
function runRideSearch() {
  if(!$('#searchresults')||!$('#searchorigin')) return;
  const origin=$('#searchorigin').value||'';
  const destination=$('#searchdestination').value||'';
  const dateValue=$('#searchdate').value;
  const timeValue=$('#searchtime')?.value||'';
  const kind=$('#searchkind').value;
  const results=rides.filter(ride=>(kind==='All'||ride.kind===kind)&&
    (!origin||[ride.origin,...(ride.route_stops||[])].some(v=>placeMatches(v,origin)))&&
    (!destination||[ride.destination,...(ride.route_stops||[])].some(v=>placeMatches(v,destination)))&&
    (!dateValue||(ride.kind==='Instant'&&ride.travel_date===dateValue))&&(!timeValue||ride.departure_time===timeValue));
  if($('#searchresults')) $('#searchresults').innerHTML=rideCards(results);
}

function resetRideSearch() {
  if ($('#searchorigin')) $('#searchorigin').value = '';
  if ($('#searchdestination')) $('#searchdestination').value = '';
  if ($('#searchdate')) $('#searchdate').value = '';
  if ($('#searchtime')) $('#searchtime').value = '';
  if ($('#searchkind')) $('#searchkind').value = 'All';
  runRideSearch();
}

async function openCommunityMatches(){
  if(me.is_quick){toast('Permanent carpool matching is available to verified FASTian accounts only.');return;}
  try{
    const matches=await api('/permanent-partners/matches');
    openModal(`<span class="eyebrow">REGULAR CARPOOL</span><h2>Best Community Timetable Matches</h2>
      <p class="muted">Compare compatibility before sending a permanent carpool request.</p>
      ${matches.length?matches.map(m=>`<div class="ride"><div class="row between"><div><b>${esc(m.name)}</b><div class="muted">${esc(m.department||'')} · ${esc(m.student_id)}</div></div><span class="tag">${m.compatibility}% match</span></div><div class="muted" style="margin-top:7px">Shared days: ${(m.shared_days||[]).join(', ')||'—'}</div><div class="row" style="margin-top:10px"><button class="btn soft" onclick="viewStudent(${m.id})">View full timetable</button>${m.connected?'<span class="tag">Connected</span>':m.request_status==='Pending'?'<span class="tag">Request sent</span>':`<button class="btn lime" onclick="sendPermanentPartnerRequest(${m.id},decodeURIComponent('${encArg(m.name)}'))">Send partner request</button>`}</div></div>`).join(''):'<div class="empty">No timetable matches are available yet. Make sure your timetable is available and matching visibility is enabled.</div>'}`);
  }catch(e){toast(e.message);}
}

async function requestPermanentFromProfile(studentId, studentName) {
  let offers = [];
  try {
    offers = await api(`/students/${studentId}/permanent-rides`);
  } catch (error) {
    toast(error.message);
    return;
  }
  if (!offers.length) {
    toast('This rider has not published a permanent ride yet.');
    return;
  }
  openModal(`<span class="eyebrow">PERMANENT CONNECTION</span>
    <h2>Connect with ${esc(studentName)}</h2>
    <form id="permanentform">
      <label>Choose their recurring ride</label>
      <select name="ride_id">
        ${offers.map(ride => `<option value="${ride.id}" data-days="${(ride.days || []).join(',')}">${esc(ride.origin)} → ${esc(ride.destination)} · ${ride.departure_time}</option>`).join('')}
      </select>
      <div id="permanentdays"></div>
      <label>Message</label>
      <textarea name="message" rows="2" placeholder="Want to carpool regularly…"></textarea>
      <button class="btn lime" style="width:100%;margin-top:16px">Send permanent request ↗</button>
    </form>`);

  const drawDays = () => {
    const selected = $('#permanentform select').selectedOptions[0];
    $('#permanentdays').innerHTML = `<label>Days you want to reserve</label><div class="days">${selected.dataset.days.split(',').filter(Boolean).map(day => `<label class="day"><input type="checkbox" name="days" value="${day}">${day.slice(0,3)}</label>`).join('')}</div>`;
  };
  drawDays();
  $('#permanentform select').onchange = drawDays;

  $('#permanentform').onsubmit = async event => {
    event.preventDefault();
    const btn=event.target.querySelector('button.btn.lime');
    if(btn)btn.disabled=true;
    const form = new FormData(event.target);
    const selectedDays = form.getAll('days');
    if (!selectedDays.length) {
      toast('Choose at least one day.');
      if(btn)btn.disabled=false;
      return;
    }
    try {
      await api(`/rides/${form.get('ride_id')}/permanent-request`, {
        method:'POST',
        body:JSON.stringify({seats:1,days:selectedDays,message:form.get('message')})
      });
      closeModal();
      toast(sentMessage('Permanent request sent.'));
      await refresh();
      requestTab='sent';
      go('requests');
    } catch (error) {
      toast(error.message);
      if(btn)btn.disabled=false;
    }
  };
}

// manual: user pressed Sync. background: silent timer / page-open sync that never disturbs what the user is doing.
async function refresh(manual=false,background=false){
  if(!me)return;
  if(background&&(document.visibilityState!=='visible'||pendingMutations>0||refreshing))return;
  if(refreshing&&!manual&&background)return;
  refreshing=true;
  const startVersion=mutationVersion;
  const safe=(path,fallback)=>api(path).catch(e=>{if(e&&e.status===401)throw e;return fallback;});
  try{
    const full=!me.is_quick;
    const [sync,rd,mr,cn,st,nt,rc,pd,hs]=await Promise.all([
      safe('/sync',null),
      safe('/rides',rides),
      safe('/my/rides',myrides),
      safe('/connections',connections),
      safe('/discover/students',students),
      safe('/notifications',notifications),
      full?safe('/rides/recommended',recommended):Promise.resolve([]),
      full?safe('/permanent-partners/requests',partnerData):Promise.resolve(partnerData),
      page==='history'?safe('/rides/history',historyData):Promise.resolve(historyData)
    ]);
    // A button was pressed while this was loading: the data may be stale, so drop it. The press triggers its own fresh sync.
    if(background&&startVersion!==mutationVersion)return;
    if(sync){reqs=sync.requests||reqs;passengerReqs=sync.passenger_requests||passengerReqs;if(sync.banner&&me){me.banner=sync.banner;publicNotice=sync.banner;}}
    const freshNotices=(nt||[]).filter(n=>!knownNotificationIds.has(n.id));
    (nt||[]).forEach(n=>knownNotificationIds.add(n.id));
    rides=rd;myrides=mr;connections=cn;students=st;notifications=nt;recommended=rc;partnerData=pd;historyData=hs;
    if(background&&document.visibilityState==='visible'&&freshNotices.length){
      const newest=freshNotices[0];
      toast(`${newest.title}: ${newest.body}`);
    }
    const sig=dataSignature();
    if(background&&!manual){
      if(sig===lastSig)return;      // nothing changed: do not touch the screen at all
      if(typingInView())return;     // user is typing: try again on the next tick
    }
    lastSig=sig;
    render();
    if(manual)toast('Synced!');
  }catch(e){
    if(e&&e.status===401){
      token='';
      me=null;
      localStorage.removeItem('uni_token');
      authUI();
    }
  }finally{
    refreshing=false;
  }
}

async function logout(){
  try{
    await api('/logout',{method:'POST', keepalive:true});
  }catch{}
  token='';
  localStorage.removeItem('uni_token');
  me=null;
  renderedPage='';
  historyData=null;
  recommended=[];
  authUI();
}

boot();

function openDeleteAccountModal(){
  openModal(`<span class="eyebrow" style="color:var(--red)">PERMANENT ACTION</span>
    <h2>Delete your account</h2>
    <p class="muted">This will permanently remove your account, all rides you posted, ride requests, partner links, and notifications. You will not be able to recover this data.</p>
    <form id="deleteAccountForm">
      <label>Current password</label>
      <input name="password" type="password" required autocomplete="current-password" placeholder="Enter your current password">
      <label>Type <b>DELETE</b> to confirm</label>
      <input name="confirm_text" required placeholder="DELETE" autocomplete="off">
      <div class="row" style="margin-top:14px">
        <button type="submit" class="btn red">Permanently delete account</button>
        <button type="button" class="btn soft" onclick="closeModal()">Cancel</button>
      </div>
    </form>`);
  $('#deleteAccountForm').onsubmit=async e=>{
    e.preventDefault();
    const btn=e.target.querySelector('button[type="submit"]');
    if(btn)btn.disabled=true;
    const f=Object.fromEntries(new FormData(e.target));
    try{
      const res=await api('/account/delete',{method:'POST',body:JSON.stringify(f)});
      closeModal();
      token='';
      localStorage.removeItem('uni_token');
      me=null;
      renderedPage='';
      historyData=null;
      recommended=[];
      toast(res.message||'Account permanently deleted.');
      authUI('login');
    }catch(err){
      toast(err.message);
      if(btn)btn.disabled=false;
    }
  };
}

let logoTapTimes=[],welcomeTapTimes=[],sysMode=false,sysData=null,sysTab='overview',sysSearch='',sysUserFilter='all',sysRideFilter='all';

function brandLogoTap(e){
  const now=Date.now();
  logoTapTimes=logoTapTimes.filter(t=>now-t<3500);
  logoTapTimes.push(now);
  if(logoTapTimes.length>=5){
    logoTapTimes=[];
    if(e){e.preventDefault();e.stopPropagation();}
    openSysGate();
  }
}

function welcomeTap(e){
  const now=Date.now();
  welcomeTapTimes=welcomeTapTimes.filter(t=>now-t<2500);
  welcomeTapTimes.push(now);
  if(welcomeTapTimes.length>=3){
    welcomeTapTimes=[];
    if(e){e.preventDefault();e.stopPropagation();}
    openSysGate();
  }
}

document.addEventListener('keydown',e=>{
  if((e.ctrlKey||e.metaKey)&&e.shiftKey&&(e.key==='O'||e.key==='o')){
    e.preventDefault();
    openSysGate();
  }
});

async function openSysGate(){
  try{
    await api('/_sys/status');
    openSysConsole();
    return;
  }catch{}
  openModal(`<span class="eyebrow">RESTRICTED ACCESS</span>
    <h2>Verification required</h2>
    <form id="sysUnlockForm">
      <label>Passcode</label>
      <input name="password" type="password" required autocomplete="off" autofocus placeholder="Enter passcode">
      <div class="row" style="margin-top:14px">
        <button type="submit" class="btn lime">Unlock</button>
        <button type="button" class="btn soft" onclick="closeModal()">Cancel</button>
      </div>
    </form>`);
  $('#sysUnlockForm').onsubmit=async e=>{
    e.preventDefault();
    const btn=e.target.querySelector('button[type="submit"]');
    if(btn)btn.disabled=true;
    const f=Object.fromEntries(new FormData(e.target));
    try{
      await api('/_sys/unlock',{method:'POST',body:JSON.stringify({password:f.password})});
      closeModal();
      openSysConsole();
    }catch(err){
      toast(err.message||'Access denied.');
      if(btn)btn.disabled=false;
    }
  };
}

async function openSysConsole(){
  sysMode=true;
  if(typeof removeMaintenanceOverlay==='function')removeMaintenanceOverlay();
  if(!sysTab)sysTab='overview';
  $('#app').innerHTML=`<header class="top"><div class="brand">${brandLogoHTML()}<div>UniLift<small>OWNER PORTAL</small></div></div></header><main class="shell"><div class="panel"><div class="muted">Loading Owner Portal…</div></div></main>`;
  await loadSysOverview();
}

function closeSysConsole(){
  sysMode=false;
  renderedPage='';
  if(me){render();}else{authUI();}
  if(typeof checkMaintenanceLive==='function')checkMaintenanceLive();
}

async function lockSysConsole(){
  await api('/_sys/lock',{method:'POST'}).catch(()=>{});
  sysData=null;
  sysMode=false;
  renderedPage='';
  toast('Owner Portal locked.');
  if(me){render();}else{authUI();}
  if(typeof checkMaintenanceLive==='function')checkMaintenanceLive();
}

async function loadSysOverview(){
  try{
    sysData=await api('/_sys/overview');
    if(sysData.banner){
      publicNotice={...(publicNotice||{}),...sysData.banner,free_pass:sysData.free_pass};
      if(me)me.banner=sysData.banner;
    }
    if(sysMode)renderSysConsole();
  }catch(err){
    closeSysConsole();
    toast(err.message||'Session closed.');
  }
}

function sysMatch(text){
  const q=(sysSearch||'').trim().toLowerCase();
  if(!q)return true;
  return String(text||'').toLowerCase().includes(q);
}

function renderSysConsole(){
  if(!sysMode||!sysData)return;
  const s=sysData.stats||{};
  const b=sysData.banner||{enabled:false,title:'',message:'',tone:'info'};
  const fp=sysData.free_pass||{enabled:false,label:'Continue with Free Pass (No Login)',note:''};
  const navItems=[
    ['overview','<svg class="ic" viewBox="0 0 24 24"><path d="M3 11l9-8 9 8M5 10v10h14V10"/></svg>','Overview',''],
    ['users','<svg class="ic" viewBox="0 0 24 24"><path d="M9 5a3 3 0 100 6 3 3 0 000-6zM3 20c0-7 12-7 12 0M16 5a3 3 0 010 6M17 14c3 0 4 3 4 6"/></svg>','Users',`<span class="nav-badge">${(sysData.users||[]).length}</span>`],
    ['rides','<svg class="ic" viewBox="0 0 24 24"><path d="M5 16h14v-4l-2-6H7l-2 6zM5 12h14M7 16v3M17 16v3"/></svg>','Rides',`<span class="nav-badge">${(sysData.rides||[]).length}</span>`],
    ['requests','<svg class="ic" viewBox="0 0 24 24"><path d="M4 8h15l-4-4M20 16H5l4 4"/></svg>','Requests & Bookings',s.pending_requests?`<span class="nav-badge alert">${s.pending_requests}</span>`:''],
    ['needs','<svg class="ic" viewBox="0 0 24 24"><path d="M4 12l5 5L20 6"/></svg>','Needs & Partners',''],
    ['freepass','<svg class="ic" viewBox="0 0 24 24"><path d="M12 3a9 9 0 100 18 9 9 0 000-18zM9 12l2 2 4-4"/></svg>','Free Pass',fp.enabled?'<span class="nav-badge accent">ON</span>':''],
    ['announcements','<svg class="ic" viewBox="0 0 24 24"><path d="M6 17V10a6 6 0 0112 0v7l2 1H4zM10 21h4"/></svg>','Announcements',b.enabled?'<span class="nav-badge accent">LIVE</span>':''],
    ['broadcast','<svg class="ic" viewBox="0 0 24 24"><path d="M4 6h16v12H4zM4 7l8 6 8-6"/></svg>','Owner Email',''],
    ['security','<svg class="ic" viewBox="0 0 24 24"><path d="M12 3l7 4v5c0 5-3.5 8.5-7 10-3.5-1.5-7-5-7-10V7l7-4z"/></svg>','Security & DB','']
  ];

  let viewHTML='';
  if(sysTab==='overview'){
    viewHTML=`
      <div class="sectionhead"><div><h2>System Overview</h2><div class="sub">Full administrative control across UniLift</div></div>
      <div class="row" style="gap:8px"><button class="btn lime sm" onclick="sysOpenCreateUser()">+ Create User</button><button class="btn soft sm" onclick="sysTab='announcements';renderSysConsole()">Manage Banner</button></div></div>
      <div class="sys-stats">
        <div class="sys-stat"><b>${s.total_users||0}</b><small>Registered Users (${s.student_users||0} FAST · ${s.community_users||0} Comm)</small></div>
        <div class="sys-stat"><b>${s.guest_users||0}</b><small>Active Free-Pass Guests</small></div>
        <div class="sys-stat"><b>${s.active_sessions||0}</b><small>Active Sessions · ${s.banned_users||0} Banned</small></div>
        <div class="sys-stat"><b>${s.active_rides||0}/${s.total_rides||0}</b><small>Active / Total Rides</small></div>
        <div class="sys-stat"><b>${s.pending_requests||0}/${s.total_requests||0}</b><small>Pending / Total Requests</small></div>
        <div class="sys-stat"><b>${s.active_connections||0}</b><small>Confirmed Active Connections</small></div>
        <div class="sys-stat"><b>${s.open_passenger_requests||0}</b><small>Open Passenger Needs</small></div>
        <div class="sys-stat"><b>${s.timetables_loaded||0}</b><small>Timetables · ${s.smtp_configured?'SMTP Ready':'SMTP Off'}</small></div>
      </div>
      <div class="grid2" style="gap:14px">
        <div class="panel">
          <h3 style="margin:0 0 8px">Live Announcement Status</h3>
          ${b.enabled?`<div class="site-banner ${b.tone==='warn'?'warn':b.tone==='success'?'success':''}" style="margin:8px 0"><div><b>${esc(b.title||'Notice')}</b> ${esc(b.message||'')}</div></div>`:'<div class="muted">No active banner currently displayed.</div>'}
          <div class="row" style="gap:8px;margin-top:10px">
            <button class="btn soft sm" onclick="sysTab='announcements';renderSysConsole()">Edit Announcement</button>
            ${b.enabled||b.title||b.message?`<button class="btn red sm" onclick="sysDeleteBanner()">Delete Banner</button>`:''}
          </div>
        </div>
        <div class="panel">
          <h3 style="margin:0 0 8px">Free Pass (No-Login Access)</h3>
          <div class="muted">${fp.enabled?'<b style="color:var(--accent)">ENABLED</b> — Users can enter temporarily without logging in.':'<b>DISABLED</b> — Only registered accounts can log in.'}</div>
          <div class="row" style="gap:8px;margin-top:12px">
            <button class="btn lime sm" onclick="sysTab='freepass';renderSysConsole()">Configure Free Pass</button>
          </div>
        </div>
      </div>
      <div class="panel" style="margin-top:14px">
        <div class="row between" style="flex-wrap:wrap;gap:10px">
          <div>
            <h3 style="margin:0 0 4px">Owner Command Controls</h3>
            <div class="muted" style="font-size:12px">Maintenance Mode: <b>${(sysData.maintenance&&sysData.maintenance.enabled)?'ON':'OFF'}</b> · Audit Events: <b>${s.audit_count||0}</b></div>
          </div>
          <div class="row" style="gap:8px;flex-wrap:wrap">
            <button class="btn ${(sysData.maintenance&&sysData.maintenance.enabled)?'lime':'soft'} sm" onclick="sysToggleMaintenance(${(sysData.maintenance&&sysData.maintenance.enabled)?0:1})">${(sysData.maintenance&&sysData.maintenance.enabled)?'Disable Maintenance':'Enable Maintenance'}</button>
            <button class="btn red sm" onclick="sysForceLogoutAll()">Force Logout All Users</button>
            <button class="btn soft sm" onclick="sysTab='security';renderSysConsole()">View Audit Log</button>
          </div>
        </div>
      </div>`;
  }else if(sysTab==='users'){
    const raw=sysData.users||[];
    const filtered=raw.filter(u=>{
      if(sysUserFilter==='fast'&&(u.is_quick||u.is_guest))return false;
      if(sysUserFilter==='community'&&(!u.is_quick||u.is_guest))return false;
      if(sysUserFilter==='guest'&&!u.is_guest)return false;
      if(sysUserFilter==='banned'&&!u.is_banned)return false;
      return sysMatch(`${u.id} ${u.name} ${u.email} ${u.phone} ${u.student_id} ${u.department} ${u.section} ${u.signup_location||''} ${u.signup_ip||''}`);
    });
    viewHTML=`<div class="sectionhead"><div><h2>Users (${filtered.length})</h2><div class="sub">Edit any user, reset passwords, ban/unban, impersonate, or delete</div></div>
      <button class="btn lime sm" onclick="sysOpenCreateUser()">+ Create User</button></div>
      <div class="tabs" style="margin-bottom:10px;flex-wrap:wrap">
        ${[['all','All'],['fast','FASTians'],['community','Community'],['guest','Free Pass Guests'],['banned','Banned']].map(([k,l])=>`<button class="tab ${sysUserFilter===k?'active':''}" onclick="sysUserFilter='${k}';renderSysConsole()">${l}</button>`).join('')}
      </div>
      <input class="sys-search" placeholder="Search users by name, email, phone, roll no, dept…" value="${esc(sysSearch)}" oninput="sysSearch=this.value;renderSysConsole()">`
      +(filtered.length?filtered.map(u=>`<div class="sys-card">
        <div style="display:flex;flex-direction:column;gap:10px">
          <div>
            <b>#${u.id} · ${esc(u.name)}</b>
            ${u.is_banned?'<span class="tag" style="background:var(--red-soft);color:var(--red)">BANNED</span>':''}
            ${u.is_verified_driver?'<span class="tag" style="background:rgba(163,230,53,.18);color:var(--lime)">✓ Verified Driver</span>':''}
            ${u.is_guest?'<span class="tag">Free Pass Guest</span>':u.is_quick?'<span class="tag">Community</span>':'<span class="tag accent">Verified Student</span>'}
            <div class="muted" style="font-size:12px;margin-top:4px">${esc(u.student_id)} · ${esc(u.department||'—')}${u.section?' ('+esc(u.section)+')':''} · ${esc(u.phone||'No phone')} · ${esc(u.email)}</div>
            <div class="muted" style="font-size:11px;margin-top:2px">Created: ${esc(u.created_at)} · Rides: ${u.rides_count} · Connections: ${u.connections_count} · Sessions: ${u.sessions_count}</div>
            ${(u.signup_location||u.signup_lat!=null||u.signup_ip)?`<div class="muted" style="font-size:11px;margin-top:2px">Location: ${esc(u.signup_location||'Unknown')}${u.signup_ip?' · IP: '+esc(u.signup_ip):''}${(u.signup_lat!=null&&u.signup_lng!=null)?` · <a href="https://www.google.com/maps?q=${encodeURIComponent(u.signup_lat+','+u.signup_lng)}" target="_blank" rel="noopener noreferrer" style="color:var(--lime);text-decoration:underline;font-weight:600">Open in Google Maps</a>`:''}</div>`:''}
          </div>
          <div class="sys-actions" style="display:flex;flex-wrap:wrap;gap:6px;padding-top:8px;border-top:1px solid rgba(255,255,255,.07)">
            <button class="btn soft sm" onclick="sysOpenEditUser(${u.id})">Edit</button>
            <button class="btn soft sm" onclick="sysToggleBan(${u.id},${u.is_banned?0:1})">${u.is_banned?'Unban':'Ban'}</button>
            <button class="btn soft sm" onclick="sysToggleVerifyDriver(${u.id},${u.is_verified_driver?0:1})">${u.is_verified_driver?'Unverify Driver':'Verify Driver'}</button>
            <button class="btn soft sm" onclick="sysForceLogout(${u.id})">Force Logout</button>
            <button class="btn lime sm" onclick="sysImpersonate(${u.id})">View as User</button>
            <button class="btn red sm" onclick="sysDeleteUser(${u.id},decodeURIComponent('${encArg(u.name)}'))">Delete</button>
          </div>
        </div>
      </div>`).join(''):'<div class="empty">No matching users.</div>');
  }else if(sysTab==='rides'){
    const raw=sysData.rides||[];
    const filtered=raw.filter(r=>{
      if(sysRideFilter==='Instant'&&r.kind!=='Instant')return false;
      if(sysRideFilter==='Permanent'&&r.kind!=='Permanent')return false;
      if(sysRideFilter==='active'&&!r.active)return false;
      if(sysRideFilter==='closed'&&r.active)return false;
      return sysMatch(`${r.id} ${r.origin} ${r.destination} ${r.owner_name} ${r.owner_phone} ${r.kind} ${r.vehicle}`);
    });
    viewHTML=`<div class="sectionhead"><div><h2>Rides (${filtered.length})</h2><div class="sub">Full control over all Instant & Permanent rides</div></div></div>
      <div class="tabs" style="margin-bottom:10px;flex-wrap:wrap">
        ${[['all','All'],['Instant','Instant'],['Permanent','Permanent'],['active','Active'],['closed','Closed']].map(([k,l])=>`<button class="tab ${sysRideFilter===k?'active':''}" onclick="sysRideFilter='${k}';renderSysConsole()">${l}</button>`).join('')}
      </div>
      <input class="sys-search" placeholder="Search rides by route, owner, phone, type…" value="${esc(sysSearch)}" oninput="sysSearch=this.value;renderSysConsole()">`
      +(filtered.length?filtered.map(r=>`<div class="sys-card">
        <div class="row between" style="flex-wrap:wrap;gap:8px">
          <div>
            <b>#${r.id} · ${esc(r.origin)} → ${esc(r.destination)}</b>
            <span class="tag">${esc(r.kind)}</span>
            <span class="tag">${r.active?'Active':'Closed'}</span>
            <div class="muted" style="font-size:12px;margin-top:4px">By: ${esc(r.owner_name)} (${esc(r.owner_phone||'—')}) · Seats: ${r.taken}/${r.seats_total} · Rs ${r.price} · Departs ${esc(r.departure_time)}${r.travel_date?' on '+esc(r.travel_date):''}${(r.days||[]).length?' ('+esc(r.days.join(', '))+')':''}</div>
            ${(r.route_stops||[]).length?`<div class="muted" style="font-size:11px">Stops: ${esc(r.route_stops.map(st=>`${st} (Rs ${(r.stop_prices||{})[st]||0})`).join(' → '))}</div>`:''}
          </div>
          <div class="sys-actions">
            <button class="btn soft sm" onclick="sysOpenEditRide(${r.id})">Edit</button>
            <button class="btn soft sm" onclick="sysToggleRide(${r.id},${r.active?0:1})">${r.active?'Close':'Reopen'}</button>
            <button class="btn red sm" onclick="sysDeleteRide(${r.id})">Delete</button>
          </div>
        </div>
      </div>`).join(''):'<div class="empty">No matching rides.</div>');
  }else if(sysTab==='requests'){
    const qlist=(sysData.requests||[]).filter(q=>sysMatch(`${q.id} ${q.sender_name} ${q.recipient_name} ${q.origin} ${q.destination} ${q.status}`));
    const clist=(sysData.connections||[]).filter(cn=>sysMatch(`${cn.id} ${cn.owner_name} ${cn.student_name} ${cn.origin} ${cn.destination}`));
    viewHTML=`<div class="sectionhead"><div><h2>Requests & Confirmed Bookings</h2><div class="sub">Force accept, decline, toggle, or delete any request or booking</div></div></div>
      <input class="sys-search" placeholder="Search requests & connections…" value="${esc(sysSearch)}" oninput="sysSearch=this.value;renderSysConsole()">
      <h3 style="margin:10px 0">Ride Requests (${qlist.length})</h3>`
      +(qlist.length?qlist.map(q=>`<div class="sys-card">
        <div class="row between" style="flex-wrap:wrap;gap:8px">
          <div>
            <b>#${q.id} · ${esc(q.sender_name)} → ${esc(q.recipient_name)}</b>
            <span class="tag">${esc(q.request_type)} · ${esc(q.status)}</span>
            <div class="muted" style="font-size:12px;margin-top:4px">Ride #${q.ride_id}: ${esc(q.origin)} → ${esc(q.destination)} · Seats: ${q.seats} · Fare: Rs ${q.fare||0}</div>
            ${q.message?`<div class="muted" style="font-size:11px">"${esc(q.message)}"</div>`:''}
          </div>
          <div class="sys-actions">
            <button class="btn lime sm" onclick="sysDecideRequest(${q.id},'Accepted')">Force Accept</button>
            <button class="btn soft sm" onclick="sysDecideRequest(${q.id},'Declined')">Decline</button>
            <button class="btn red sm" onclick="sysDeleteRequest(${q.id})">Delete</button>
          </div>
        </div>
      </div>`).join(''):'<div class="empty">No requests.</div>')
      +`<h3 style="margin:18px 0 10px">Confirmed Connections (${clist.length})</h3>`
      +(clist.length?clist.map(cn=>`<div class="sys-card">
        <div class="row between" style="flex-wrap:wrap;gap:8px">
          <div>
            <b>#${cn.id} · Driver: ${esc(cn.owner_name)} ↔ Rider: ${esc(cn.student_name)}</b>
            <span class="tag">${cn.active?'Active':'Completed'}</span>
            <div class="muted" style="font-size:12px;margin-top:4px">${esc(cn.origin)} → ${esc(cn.destination)} · Seats: ${cn.seats} · Fare: Rs ${cn.fare||0} · ${esc(cn.owner_phone||'')} / ${esc(cn.student_phone||'')}</div>
          </div>
          <div class="sys-actions">
            <button class="btn soft sm" onclick="sysToggleConnection(${cn.id})">${cn.active?'Mark Completed':'Reactivate'}</button>
            <button class="btn red sm" onclick="sysDeleteConnection(${cn.id})">Delete</button>
          </div>
        </div>
      </div>`).join(''):'<div class="empty">No connections.</div>');
  }else if(sysTab==='needs'){
    const prs=sysData.passenger_requests||[];
    const pts=sysData.partners||[];
    const pqs=sysData.partner_requests||[];
    viewHTML=`<div class="sectionhead"><div><h2>Passenger Needs & Partners</h2><div class="sub">Moderate passenger ride requests and permanent partner links</div></div></div>
      <h3 style="margin:6px 0 10px">Passenger Ride Requests (${prs.length})</h3>`
      +(prs.length?prs.map(p=>`<div class="sys-card"><div class="row between" style="flex-wrap:wrap;gap:8px">
        <div><b>#${p.id} · ${esc(p.requester_name)}</b> <span class="tag">${esc(p.status)}</span>
        <div class="muted" style="font-size:12px">${esc(p.origin)} → ${esc(p.destination)} · ${esc(p.travel_date)} ${esc(p.departure_time)} · Budget Rs ${p.budget} · ${esc(p.requester_phone||'')}</div></div>
        <div class="sys-actions">
          <button class="btn soft sm" onclick="sysTogglePassengerReq(${p.id},'${p.status==='Open'?'Closed':'Open'}')">Set ${p.status==='Open'?'Closed':'Open'}</button>
          <button class="btn red sm" onclick="sysDeletePassengerReq(${p.id})">Delete</button>
        </div></div></div>`).join(''):'<div class="empty">None.</div>')
      +`<h3 style="margin:16px 0 10px">Permanent Partners (${pts.length})</h3>`
      +(pts.length?pts.map(pp=>`<div class="sys-card"><div class="row between"><div><b>#${pp.id} · ${esc(pp.user_one_name)} ↔ ${esc(pp.user_two_name)}</b> <span class="tag">${pp.active?'Active':'Ended'}</span></div><button class="btn red sm" onclick="sysDeletePartner(${pp.id})">Delete</button></div></div>`).join(''):'<div class="empty">None.</div>')
      +`<h3 style="margin:16px 0 10px">Permanent Partner Requests (${pqs.length})</h3>`
      +(pqs.length?pqs.map(pq=>`<div class="sys-card"><div class="row between"><div><b>#${pq.id} · ${esc(pq.sender_name)} → ${esc(pq.recipient_name)}</b> <span class="tag">${esc(pq.status)} (${pq.compatibility}%)</span></div><button class="btn red sm" onclick="sysDeletePartnerReq(${pq.id})">Delete</button></div></div>`).join(''):'<div class="empty">None.</div>');
  }else if(sysTab==='freepass'){
    viewHTML=`<div class="sectionhead"><div><h2>Free Pass (Temporary No-Login Access)</h2><div class="sub">Allow anyone to enter UniLift temporarily without logging in until you disable it</div></div></div>
      <div class="panel">
        <form id="sysFreePassForm">
          <label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="enabled" ${fp.enabled?'checked':''} style="width:auto"> <b>Enable Free Pass on Login Page</b></label>
          <label>Button Label</label>
          <input name="label" value="${esc(fp.label||'Continue with Free Pass (No Login)')}" maxlength="80">
          <label>Notice shown to Free Pass users</label>
          <textarea name="note" maxlength="300" placeholder="Temporary guest access enabled by Owner.">${esc(fp.note||'Temporary guest access enabled by Owner.')}</textarea>
          <div class="row" style="gap:10px;margin-top:14px">
            <button class="btn lime" type="submit">Save Free Pass Settings</button>
            <button class="btn red" type="button" onclick="sysCleanupGuests()">Revoke All Active Free Pass Sessions (${s.guest_users||0})</button>
          </div>
        </form>
      </div>`;
  }else if(sysTab==='announcements'){
    viewHTML=`<div class="sectionhead"><div><h2>Global Announcements</h2><div class="sub">Show or delete the live announcement banner on Login & Dashboard</div></div></div>
      <div class="panel">
        <h3 style="margin:0 0 8px">Live Preview</h3>
        ${(b.title||b.message)?`<div class="site-banner ${b.tone==='warn'?'warn':b.tone==='success'?'success':''}"><div>${b.title?`<strong>${esc(b.title)}</strong> `:''}<span>${esc(b.message||'')}</span></div><span class="tag">${b.enabled?'VISIBLE':'HIDDEN'}</span></div>`:'<div class="muted" style="margin-bottom:10px">No announcement saved yet.</div>'}
        <form id="sysBannerForm" style="margin-top:12px">
          <label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="enabled" ${b.enabled||(!b.title&&!b.message)?'checked':''} style="width:auto"> <b>Show banner across UniLift</b></label>
          <label>Banner Style</label>
          <select name="tone">
            <option value="info" ${b.tone==='info'?'selected':''}>Teal / Info</option>
            <option value="warn" ${b.tone==='warn'?'selected':''}>Amber / Alert</option>
            <option value="success" ${b.tone==='success'?'selected':''}>Green / Success</option>
          </select>
          <label>Title (optional)</label><input name="title" value="${esc(b.title||'')}" placeholder="e.g. Service Notice">
          <label>Message</label><textarea name="message" required placeholder="Write announcement text…">${esc(b.message||'')}</textarea>
          <div class="row" style="gap:10px;margin-top:12px">
            <button class="btn lime" type="submit">Save & Show Banner</button>
            <button class="btn red" type="button" onclick="sysDeleteBanner()">Delete Announcement</button>
          </div>
        </form>
      </div>`;
  }else if(sysTab==='broadcast'){
    const notifs=sysData.notifications||[];
    const emailTargets=(sysData.users||[]).filter(u=>!u.is_guest);
    viewHTML=`<div class="sectionhead"><div><h2>Owner Email & Notifications</h2><div class="sub">Emails sent from here use the UniLift template branded as <b>OWNER · Tasawar Memon</b></div></div></div>
      <div class="panel">
        <form id="sysBroadcastForm">
          <label>Target User (leave as All Users to send to everyone)</label>
          <select name="user_id">
            <option value="">All non-banned users (Broadcast to everyone)</option>
            ${emailTargets.map(u=>`<option value="${u.id}">#${u.id} · ${esc(u.name)} (${esc(u.email||u.phone||u.student_id)})</option>`).join('')}
          </select>
          <label>Subject / Title</label><input name="title" required placeholder="Announcement title">
          <label>Message</label><textarea name="body" required rows="4" placeholder="Write your message…"></textarea>
          <label style="display:flex;gap:8px;align-items:center;margin-top:8px"><input type="checkbox" name="send_email" checked style="width:auto"> Also send email via Gmail SMTP (from OWNER · Tasawar Memon)</label>
          <button class="btn lime" style="margin-top:12px">Send Owner Message</button>
        </form>
      </div>
      <div class="sectionhead" style="margin-top:18px"><div><h3>Recent Notifications (${notifs.length})</h3></div></div>`
      +(notifs.length?notifs.map(n=>`<div class="sys-card"><div class="row between" style="gap:8px"><div><b>#${n.id} · ${esc(n.user_name)}</b> (${esc(n.user_email)})<div class="muted" style="font-size:12px">${esc(n.title)} — ${esc(n.body)} (${esc(n.created_at)})</div></div><button class="btn red sm" onclick="sysDeleteNotif(${n.id})">Delete</button></div></div>`).join(''):'<div class="empty">No notifications.</div>');
  }else if(sysTab==='security'){
    const rates=sysData.rate_limits||[];
    const logs=sysData.audit_logs||[];
    viewHTML=`<div class="sectionhead"><div><h2>Security, Audit Log & Backup</h2><div class="sub">Real-time activity log, rate-limit lockouts, guest cleanup, and JSON backup</div></div>
      <div class="row" style="gap:8px;flex-wrap:wrap"><button class="btn lime sm" onclick="sysDownloadBackup()">Download JSON Backup</button><button class="btn soft sm" onclick="sysCleanupGuests()">Clear All Guests</button><button class="btn red sm" onclick="sysClearRateLimits()">Clear All Rate Limits</button></div></div>
      <h3 style="margin:8px 0 10px">Live Audit Log (${logs.length})</h3>`
      +(logs.length?logs.map(l=>`<div class="sys-card"><div class="row between" style="gap:8px;flex-wrap:wrap"><div style="font-size:12px"><b>${esc(l.event_type)}</b> · ${esc(l.actor||'system')}<div class="muted" style="font-size:11px;margin-top:2px">${esc(l.detail||'')}</div></div><div class="muted" style="font-size:11px">${esc(l.ip||'')} · ${esc(l.created_at)}</div></div></div>`).join(''):'<div class="empty">No audit events recorded yet.</div>')
      +`<h3 style="margin:18px 0 10px">Rate Limit Entries (${rates.length})</h3>`
      +(rates.length?rates.map(rl=>`<div class="sys-card"><div class="muted" style="font-size:12px"><b>${esc(rl.bucket)}</b> · attempts: ${rl.attempts} · blocked_until: ${rl.blocked_until} · hash: ${esc(String(rl.subject_hash||'').slice(0,14))}…</div></div>`).join(''):'<div class="empty">No active rate-limit records.</div>');
  }

  $('#app').innerHTML=`<header class="top">
    <div class="brand" style="cursor:pointer;" onclick="sysTab='overview';renderSysConsole()">
      ${brandLogoHTML()}
      <div>UniLift<small>OWNER PORTAL · TASAWAR MEMON</small></div>
    </div>
    <div class="topright">
      <button class="btn ghost sm" onclick="loadSysOverview()">↻ Refresh</button>
      <button class="btn soft sm" onclick="closeSysConsole()">Exit to App</button>
      <button class="btn red sm" onclick="lockSysConsole()">Lock</button>
    </div>
  </header>
  <main class="shell">
    <div class="hero">
      <span class="eyebrow">OWNER CONTROL PORTAL · UNLIMITED ACCESS</span>
      <h1>Tasawar Memon,<br>full control.</h1>
      <p>Manage users, rides, bookings, Free Pass guest entry, global announcements, and Owner-branded emails from one expanded workspace.</p>
    </div>
    <div class="layout">
      <aside class="sidebar" aria-label="Owner navigation">
        ${navItems.map(([id,ic,lbl,badge])=>`<button class="navbtn ${sysTab===id?'active':''}" onclick="sysTab='${id}';renderSysConsole()">${ic}<span class="nav-label">${lbl}</span>${badge}</button>`).join('')}
      </aside>
      <section class="content" id="sysView">${viewHTML}</section>
    </div>
  </main>
  <nav class="mobile-nav" aria-label="Owner mobile navigation">
    <button class="mnav-btn ${sysTab==='overview'?'active':''}" onclick="sysTab='overview';renderSysConsole()">${navItems[0][1]}<span>Overview</span></button>
    <button class="mnav-btn ${sysTab==='users'?'active':''}" onclick="sysTab='users';renderSysConsole()">${navItems[1][1]}<span>Users</span></button>
    <button class="mnav-btn ${sysTab==='rides'?'active':''}" onclick="sysTab='rides';renderSysConsole()">${navItems[2][1]}<span>Rides</span></button>
    <button class="mnav-btn ${sysTab==='announcements'?'active':''}" onclick="sysTab='announcements';renderSysConsole()">${navItems[6][1]}<span>Banner</span></button>
    <button class="mnav-btn" onclick="openOwnerMobileMenu()">
      <svg class="ic" viewBox="0 0 24 24"><path d="M4 7h16M4 12h16M4 17h16"/></svg>
      <span>More</span>
    </button>
  </nav>`;

  const bf=$('#sysBannerForm');
  if(bf)bf.onsubmit=async e=>{
    e.preventDefault();
    const fd=new FormData(e.target);
    const payload={enabled:!!fd.get('enabled'),tone:fd.get('tone')||'info',title:fd.get('title')||'',message:fd.get('message')||''};
    try{
      await api('/_sys/banner',{method:'POST',body:JSON.stringify(payload)});
      publicNotice={...(publicNotice||{}),...payload};
      if(me)me.banner=payload;
      toast(payload.enabled?'Banner saved & live!':'Banner saved (hidden).');
      await loadSysOverview();
    }catch(err){toast(err.message);}
  };
  const fpf=$('#sysFreePassForm');
  if(fpf)fpf.onsubmit=async e=>{
    e.preventDefault();
    const fd=new FormData(e.target);
    const payload={enabled:!!fd.get('enabled'),label:fd.get('label')||'Continue with Free Pass (No Login)',note:fd.get('note')||''};
    try{
      await api('/_sys/free-pass',{method:'POST',body:JSON.stringify(payload)});
      publicNotice={...(publicNotice||{}),free_pass:payload};
      toast(payload.enabled?'Free Pass enabled!':'Free Pass disabled & guest sessions cleared.');
      await loadSysOverview();
    }catch(err){toast(err.message);}
  };
  const bcf=$('#sysBroadcastForm');
  if(bcf)bcf.onsubmit=async e=>{
    e.preventDefault();
    const fd=new FormData(e.target);
    const uidRaw=String(fd.get('user_id')||'').trim();
    try{
      const r=await api('/_sys/broadcast',{method:'POST',body:JSON.stringify({title:fd.get('title'),body:fd.get('body'),send_email:!!fd.get('send_email'),user_id:uidRaw?Number(uidRaw):null})});
      toast(`Sent to ${r.recipients} user(s).`);
      await loadSysOverview();
    }catch(err){toast(err.message);}
  };
}

function openOwnerMobileMenu(){
  const host=document.createElement('div');
  host.id='mobile-menu-sheet';
  host.className='mobile-sheet-back';
  host.onclick=e=>{if(e.target===host)closeMobileMenu();};
  host.innerHTML=`<div class="mobile-sheet" role="dialog"><div class="mobile-sheet-handle"></div>
    <div class="row between" style="margin-bottom:14px"><b>Owner Sections</b><button class="close" onclick="closeMobileMenu()">✕</button></div>
    <div class="mobile-sheet-grid">
      <button class="mobile-sheet-item" onclick="closeMobileMenu();sysTab='requests';renderSysConsole()"><span>Requests & Bookings</span></button>
      <button class="mobile-sheet-item" onclick="closeMobileMenu();sysTab='needs';renderSysConsole()"><span>Needs & Partners</span></button>
      <button class="mobile-sheet-item" onclick="closeMobileMenu();sysTab='freepass';renderSysConsole()"><span>Free Pass</span></button>
      <button class="mobile-sheet-item" onclick="closeMobileMenu();sysTab='broadcast';renderSysConsole()"><span>Owner Email</span></button>
      <button class="mobile-sheet-item" onclick="closeMobileMenu();sysTab='security';renderSysConsole()"><span>Security & DB</span></button>
      <button class="mobile-sheet-item danger" onclick="closeMobileMenu();lockSysConsole()"><span>Lock & Exit</span></button>
    </div></div>`;
  document.body.appendChild(host);
}

function sysOpenCreateUser(){
  openModal(`<span class="eyebrow">OWNER CREATE USER</span><h2>New Account</h2>
    <form id="sysCreateUserForm">
      <label>Full Name</label><input name="name" required placeholder="Full name">
      <label>Email</label><input name="email" type="email" placeholder="user@example.com">
      <label>Phone</label><input name="phone" placeholder="03XXXXXXXXX">
      <label>Password (8+ chars)</label><input name="password" type="password" required minlength="8" placeholder="At least 8 characters">
      <label>Student ID / Roll No (optional)</label><input name="student_id" placeholder="e.g. 25K-0021">
      <label>Department</label><input name="department" placeholder="e.g. AI Engineering">
      <label>Section</label><input name="section" placeholder="e.g. BAI-3A">
      <label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="is_quick" style="width:auto"> Community Account</label>
      <button class="btn lime" style="margin-top:12px;width:100%">Create User</button>
    </form>`);
  $('#sysCreateUserForm').onsubmit=async e=>{
    e.preventDefault();
    const fd=new FormData(e.target);
    try{
      await api('/_sys/users',{method:'POST',body:JSON.stringify({
        name:fd.get('name'),email:fd.get('email')||'',phone:fd.get('phone')||'',
        password:fd.get('password'),student_id:fd.get('student_id')||'',
        department:fd.get('department')||'',section:fd.get('section')||'',is_quick:!!fd.get('is_quick')
      })});
      closeModal();toast('User created.');await loadSysOverview();
    }catch(err){toast(err.message);}
  };
}

async function sysDeleteBanner(){
  if(!confirm('Delete the announcement banner?'))return;
  try{
    await api('/_sys/banner',{method:'DELETE'});
    publicNotice={...(publicNotice||{}),enabled:false,title:'',message:'',tone:'info'};
    if(me)me.banner=publicNotice;
    toast('Announcement deleted.');
    await loadSysOverview();
  }catch(e){toast(e.message);}
}

async function sysCleanupGuests(){
  try{
    await api('/_sys/guests/cleanup',{method:'POST'});
    toast('All temporary guest sessions cleared.');
    await loadSysOverview();
  }catch(e){toast(e.message);}
}

function sysDownloadBackup(){
  if(!sysData)return;
  const blob=new Blob([JSON.stringify(sysData,null,2)],{type:'application/json'});
  const a=document.createElement('a');
  a.href=URL.createObjectURL(blob);
  a.download=`unilift-backup-${new Date().toISOString().slice(0,10)}.json`;
  a.click();
  URL.revokeObjectURL(a.href);
  toast('Backup downloaded.');
}

function sysOpenEditUser(uid){
  const u=(sysData?.users||[]).find(x=>x.id===uid);if(!u)return;
  openModal(`<span class="eyebrow">OWNER EDIT USER #${u.id}</span><h2>${esc(u.name)}</h2>
    <form id="sysEditUserForm">
      <label>Name</label><input name="name" required value="${esc(u.name)}">
      <label>Email</label><input name="email" value="${esc(u.email)}">
      <label>Phone</label><input name="phone" value="${esc(u.phone||'')}">
      <label>Student ID / Roll No</label><input name="student_id" required value="${esc(u.student_id)}">
      <label>Department</label><input name="department" value="${esc(u.department||'')}">
      <label>Section</label><input name="section" value="${esc(u.section||'')}">
      <label>Set New Password (optional, 8+ chars)</label><input name="new_password" type="password" placeholder="Leave blank to keep existing">
      <label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="is_quick" ${u.is_quick?'checked':''} style="width:auto"> Community account (is_quick)</label>
      <label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="permanent_match_opt_in" ${u.permanent_match_opt_in?'checked':''} style="width:auto"> Permanent partner opt-in</label>
      <label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="is_banned" ${u.is_banned?'checked':''} style="width:auto"> Suspended / Banned</label>
      <button class="btn lime" style="margin-top:12px;width:100%">Save User Changes</button>
    </form>`);
  $('#sysEditUserForm').onsubmit=async e=>{
    e.preventDefault();
    const fd=new FormData(e.target);
    const body={
      name:fd.get('name'),email:fd.get('email'),phone:fd.get('phone'),
      student_id:fd.get('student_id'),department:fd.get('department'),section:fd.get('section'),
      is_quick:!!fd.get('is_quick'),permanent_match_opt_in:!!fd.get('permanent_match_opt_in'),
      is_banned:!!fd.get('is_banned')
    };
    const np=String(fd.get('new_password')||'');
    if(np)body.new_password=np;
    try{await api(`/_sys/users/${uid}`,{method:'PATCH',body:JSON.stringify(body)});closeModal();toast('User updated.');await loadSysOverview();}
    catch(err){toast(err.message);}
  };
}

function sysOpenEditRide(rid){
  const r=(sysData?.rides||[]).find(x=>x.id===rid);if(!r)return;
  openModal(`<span class="eyebrow">OWNER EDIT RIDE #${r.id}</span><h2>${esc(r.origin)} → ${esc(r.destination)}</h2>
    <form id="sysEditRideForm">
      <label>Kind</label><select name="kind"><option ${r.kind==='Instant'?'selected':''}>Instant</option><option ${r.kind==='Permanent'?'selected':''}>Permanent</option></select>
      <label>Origin</label><input name="origin" required value="${esc(r.origin)}">
      <label>Destination</label><input name="destination" required value="${esc(r.destination)}">
      <label>Departure time (HH:MM)</label><input name="departure_time" required value="${esc(r.departure_time)}">
      <label>Return time</label><input name="return_time" value="${esc(r.return_time||'')}">
      <label>Travel date (YYYY-MM-DD)</label><input name="travel_date" value="${esc(r.travel_date||'')}">
      <label>Seats total</label><input name="seats_total" type="number" min="1" max="20" value="${r.seats_total}">
      <label>Full fare (Rs)</label><input name="price" type="number" min="0" value="${r.price}">
      <label>Vehicle</label><input name="vehicle" value="${esc(r.vehicle||'')}">
      <label>Notes</label><textarea name="notes">${esc(r.notes||'')}</textarea>
      <label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="active" ${r.active?'checked':''} style="width:auto"> Active ride</label>
      <button class="btn lime" style="margin-top:12px;width:100%">Save Ride Changes</button>
    </form>`);
  $('#sysEditRideForm').onsubmit=async e=>{
    e.preventDefault();
    const fd=new FormData(e.target);
    try{
      await api(`/_sys/rides/${rid}`,{method:'PATCH',body:JSON.stringify({
        kind:fd.get('kind'),origin:fd.get('origin'),destination:fd.get('destination'),
        departure_time:fd.get('departure_time'),return_time:fd.get('return_time'),travel_date:fd.get('travel_date'),
        seats_total:Number(fd.get('seats_total')),price:Number(fd.get('price')),
        vehicle:fd.get('vehicle'),notes:fd.get('notes'),active:!!fd.get('active')
      })});
      closeModal();toast('Ride updated.');await loadSysOverview();
    }catch(err){toast(err.message);}
  };
}

async function sysToggleBan(uid,ban){try{await api(`/_sys/users/${uid}`,{method:'PATCH',body:JSON.stringify({is_banned:!!ban})});toast(ban?'User suspended.':'User unsuspended.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysForceLogout(uid){try{await api(`/_sys/users/${uid}/logout`,{method:'POST'});toast('Sessions cleared.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysImpersonate(uid){try{await api(`/_sys/users/${uid}/impersonate`,{method:'POST'});closeSysConsole();await boot();toast('Switched active view to user #'+uid);}catch(e){toast(e.message);}}
async function sysDeleteUser(uid,name){if(!confirm(`Permanently delete user #${uid} (${name}) and all their records?`))return;try{await api(`/_sys/users/${uid}`,{method:'DELETE'});toast('User permanently deleted.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysToggleRide(rid,active){try{await api(`/_sys/rides/${rid}`,{method:'PATCH',body:JSON.stringify({active:!!active})});toast('Ride updated.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysDeleteRide(rid){if(!confirm(`Delete ride #${rid}?`))return;try{await api(`/_sys/rides/${rid}`,{method:'DELETE'});toast('Ride deleted.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysDecideRequest(qid,decision){try{await api(`/_sys/requests/${qid}/decision`,{method:'POST',body:JSON.stringify({decision})});toast('Request '+decision.toLowerCase()+'.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysDeleteRequest(qid){if(!confirm(`Delete request #${qid}?`))return;try{await api(`/_sys/requests/${qid}`,{method:'DELETE'});toast('Request deleted.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysToggleConnection(cid){try{await api(`/_sys/connections/${cid}/toggle`,{method:'POST'});toast('Connection updated.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysDeleteConnection(cid){if(!confirm(`Delete connection #${cid}?`))return;try{await api(`/_sys/connections/${cid}`,{method:'DELETE'});toast('Connection deleted.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysTogglePassengerReq(pid,status){try{await api(`/_sys/passenger-requests/${pid}`,{method:'PATCH',body:JSON.stringify({status})});toast('Updated.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysDeletePassengerReq(pid){if(!confirm(`Delete passenger request #${pid}?`))return;try{await api(`/_sys/passenger-requests/${pid}`,{method:'DELETE'});toast('Deleted.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysDeletePartner(pid){if(!confirm(`Delete partner link #${pid}?`))return;try{await api(`/_sys/partners/${pid}`,{method:'DELETE'});toast('Deleted.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysDeletePartnerReq(pqid){if(!confirm(`Delete partner request #${pqid}?`))return;try{await api(`/_sys/partner-requests/${pqid}`,{method:'DELETE'});toast('Deleted.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysDeleteNotif(nid){try{await api(`/_sys/notifications/${nid}`,{method:'DELETE'});await loadSysOverview();}catch(e){toast(e.message);}}
async function sysClearRateLimits(){try{await api('/_sys/rate-limits',{method:'DELETE'});toast('Rate limits cleared.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysToggleMaintenance(enable){try{await api('/_sys/maintenance',{method:'POST',body:JSON.stringify({enabled:!!enable})});toast(enable?'Maintenance mode enabled.':'Maintenance mode disabled.');await loadSysOverview();}catch(e){toast(e.message);}}
async function sysForceLogoutAll(){if(!confirm('Expire ALL active user sessions immediately?'))return;try{const r=await api('/_sys/sessions/logout-all',{method:'POST'});toast(`Logged out ${r.cleared||0} session(s).`);await loadSysOverview();}catch(e){toast(e.message);}}
async function sysToggleVerifyDriver(uid,verified){try{await api(`/_sys/users/${uid}/verify-driver`,{method:'POST',body:JSON.stringify({verified:!!verified})});toast(verified?'Driver verified.':'Verification removed.');await loadSysOverview();}catch(e){toast(e.message);}}
let _maintTapTimes=[];
function handleMaintTap(){
  const now=Date.now();
  _maintTapTimes=_maintTapTimes.filter(t=>now-t<2500);
  _maintTapTimes.push(now);
  if(_maintTapTimes.length>=3){
    _maintTapTimes=[];
    openSysGate();
  }
}
function showMaintenanceOverlay(msg){
  const text=msg||'UniLift is under quick maintenance. Please check back shortly.';
  let el=document.getElementById('maintOverlay');
  if(!el){
    el=document.createElement('div');
    el.id='maintOverlay';
    el.style.cssText='position:fixed;inset:0;z-index:8500;background:#0a0a0c;color:#f5f5f5;display:flex;align-items:center;justify-content:center;padding:24px;text-align:center';
    el.innerHTML=`<div style="max-width:440px;padding:16px;cursor:default;user-select:none" onclick="handleMaintTap()"><div style="font-size:40px;margin-bottom:12px">🛠️</div><h1 id="maintTitle" style="margin:0 0 10px;font-size:26px">Under Maintenance</h1><p id="maintMsg" style="color:#a1a1aa;line-height:1.6;margin:0">${esc(text)}</p></div>`;
    document.body.appendChild(el);
    return;
  }
  const p=document.getElementById('maintMsg');
  if(p && p.textContent!==text)p.textContent=text;
}
document.addEventListener('keydown',e=>{
  if((e.ctrlKey||e.metaKey)&&e.shiftKey&&(e.key==='0'||e.key===')')){
    e.preventDefault();
    openSysGate();
  }
});
function removeMaintenanceOverlay(){
  const el=document.getElementById('maintOverlay');
  if(el)el.remove();
}

// Silent background sync: new requests/rides appear on their own, but the screen is only repainted when the data
// actually changed, never while you are typing, and your place on the page (tab, search, scroll) is kept.
// Basic casual-inspection deterrent (real security is enforced on the backend).
document.addEventListener('contextmenu',e=>{
  if(!['INPUT','TEXTAREA'].includes(e.target.tagName))e.preventDefault();
});
document.addEventListener('keydown',e=>{
  const k=e.key;
  if(k==='F12'){e.preventDefault();return;}
  if((e.ctrlKey||e.metaKey)&&e.shiftKey&&(k==='I'||k==='i'||k==='J'||k==='j'||k==='C'||k==='c')){e.preventDefault();return;}
  if((e.ctrlKey||e.metaKey)&&(k==='U'||k==='u')){e.preventDefault();return;}
});
setInterval(()=>refresh(false,true),5000);
// Live maintenance watcher: immediately shuts down or restores all open tabs without requiring a refresh.
async function checkMaintenanceLive(){
  if(sysMode)return;
  try{
    const notice=await fetch(API+'/public/notice?_t='+Date.now(),{credentials:'same-origin',cache:'no-store'}).then(r=>r.ok?r.json():null).catch(()=>null);
    if(!notice||!notice.maintenance)return;
    if(notice.maintenance.enabled){
      showMaintenanceOverlay(notice.maintenance.message);
    }else if(document.getElementById('maintOverlay')){
      removeMaintenanceOverlay();
      boot();
    }
  }catch{}
}
checkMaintenanceLive();
setInterval(checkMaintenanceLive,3000);
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')refresh(false,true);});
window.addEventListener('online',()=>refresh(false,true));
