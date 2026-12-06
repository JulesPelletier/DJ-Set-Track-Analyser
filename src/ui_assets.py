"""
ui_assets.py - The pages of the tools (landing page, acapellas, dig sets), as text.

They are kept in this file so the project has no extra folder to copy around. Set_app.py puts
HTML into the page and serves CSS and JS at /ui/tools.css and /ui/tools.js.
"""

HTML = r"""<div id="view-home" class="view">
  <h2 class="hero">What do you want to do?</h2>
  <div class="tiles">
    <button class="tile" data-go="build">
      <span class="tile-title">Build a set</span>
      <span class="tile-text">Pick a starting track and get suggestions for what to play next, with the mix points.</span>
      <small id="homeBuild" class="tile-hint"></small>
    </button>
    <button class="tile" data-go="acapellas">
      <span class="tile-title">Extract acapellas</span>
      <span class="tile-text">Pull the vocals out of tracks you already have, straight from your Music folder.</span>
      <small id="homeAcap" class="tile-hint"></small>
    </button>
    <button class="tile" data-go="dig">
      <span class="tile-title">Dig sets</span>
      <span class="tile-text">Find DJ sets on SoundCloud and get their tracklists.</span>
      <small id="homeDig" class="tile-hint"></small>
    </button>
  </div>
</div>

<div id="view-acapellas" class="view hidden">
  <section class="card stack">
    <div>
      <p class="muted">Choose tracks from your Music folder and press Extract. The files already on your computer are used, nothing is uploaded.
        Each acapella is saved as <em>name (Acapella)</em> in <strong id="acOut">the Acapellas folder</strong>.</p>
    </div>
    <div id="acDeps" class="notice hidden"></div>
    <div id="acFolderNotice" class="notice hidden"></div>
    <div class="row">
      <div style="flex:3 1 320px"><label for="acFolder">Music folder</label>
        <input id="acFolder" type="text" autocomplete="off" spellcheck="false"
          placeholder="Usual places (project Music folder, then the Music app library)"></div>
      <div style="flex:0 0 auto; align-self:flex-end" class="toolbar">
        <button id="acFolderUse" title="Read your music from this folder">Use this folder</button>
        <button id="acFolderReset" title="Go back to the project Music folder and the Music app library">Reset</button>
      </div>
    </div>
    <p id="acFolderInfo" class="muted" style="margin:0;font-size:13px">To get a folder's path: in Finder, right-click it, hold Option and choose <em>Copy ... as Pathname</em>.</p>
    <div class="row">
      <div><label for="acFormat">File format</label>
        <select id="acFormat"><option>wav</option><option>flac</option><option>mp3</option><option>aiff</option></select></div>
      <div style="flex:2 1 260px"><label for="acSearch">Search</label>
        <input id="acSearch" type="text" placeholder="Artist or title" autocomplete="off"></div>
    </div>
    <div class="toolbar">
      <select id="acFilter" title="Which tracks to show">
        <option value="todo">To do</option><option value="all">All</option>
        <option value="done">Done</option><option value="unavailable">Not available</option>
      </select>
      <button id="acSelectShown">Select the tracks shown</button>
      <button id="acClear">Clear</button>
      <button id="acRescan" title="Look at your Music folder again">Rescan</button>
      <span id="acInfo" class="muted grow"></span>
    </div>
    <div class="checks">
      <label class="check"><input id="acInst" type="checkbox"> Also save the instrumentals</label>
      <label class="check"><input id="acRedo" type="checkbox"> Redo tracks that are already done</label>
    </div>
    <div id="acList" class="tracklist"><div class="empty">Loading your tracks...</div></div>
    <div><button id="acStart" class="primary" disabled>Extract</button></div>
  </section>
  <section id="acJob" class="card stack hidden">
    <div class="job-head"><h2 id="acJobTitle">Extraction</h2><button id="acCancel">Cancel</button></div>
    <div class="bar" id="acBar"><div style="width:0%"></div></div>
    <div class="ptext"><span id="acStep"></span><span id="acTime"></span></div>
    <pre id="acLog" class="log"></pre>
  </section>
</div>

<div id="view-dig" class="view hidden">
  <section class="card stack">
    <div>
      <p class="muted">Looks at the uploads of the artists you list, keeps the long ones (the DJ sets) and builds a
        tracklist from the description, or by recognising the audio. Results are saved in
        <strong id="digOut">the Scraping folder</strong>.</p>
    </div>
    <div id="digDeps" class="notice hidden"></div>
    <div class="row">
      <div style="flex:1 1 320px"><label for="digArtists">SoundCloud artists (one username or profile link per line)</label>
        <textarea id="digArtists" rows="5" placeholder="djname&#10;https://soundcloud.com/another-dj"></textarea></div>
      <div style="flex:1 1 320px"><label for="digSets">Or specific set links (one per line)</label>
        <textarea id="digSets" rows="5" placeholder="https://soundcloud.com/artist/some-set"></textarea></div>
    </div>
    <div class="row">
      <div><label for="digMin">A set lasts at least (minutes)</label>
        <input id="digMin" type="number" min="1" max="600" value="40"></div>
      <div><label for="digMax">Sets per artist (most recent)</label>
        <input id="digMax" type="number" min="1" max="100" value="5"></div>
    </div>
    <div class="checks">
      <label class="check"><input id="digIdentify" type="checkbox"> Recognise the audio with Shazam when the set has no
        posted tracklist (downloads the set, slow)</label>
      <label class="check"><input id="digRefresh" type="checkbox"> Redo the sets already saved</label>
    </div>
    <div><button id="digStart" class="primary">Find the sets</button></div>
  </section>
  <section id="digJob" class="card stack hidden">
    <div class="job-head"><h2>Search</h2><button id="digCancel">Cancel</button></div>
    <div class="bar" id="digBar"><div style="width:0%"></div></div>
    <div class="ptext"><span id="digStep"></span><span id="digTime"></span></div>
    <pre id="digLog" class="log"></pre>
  </section>
  <section class="card">
    <h2>Sets found</h2>
    <div id="digResults"><div class="empty">Nothing yet.</div></div>
  </section>
</div>
"""

CSS = r"""/* Landing page and the tools (acapellas, dig sets). Uses the colours of the main page. */
.hero { font-size:22px; text-transform:none; letter-spacing:0; color:var(--text); margin:8px 0 18px; }
.tiles { display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:16px; }
.tile { text-align:left; display:flex; flex-direction:column; gap:8px; padding:22px; border-radius:16px;
        background:var(--panel); border:1px solid var(--line); }
.tile:hover:not(:disabled) { border-color:var(--accent); background:#1c202a; }
.tile-title { font-size:18px; font-weight:700; }
.tile-text { color:var(--muted); font-size:14px; }
.tile-hint { color:#c9baff; min-height:1.2em; }
.muted { color:var(--muted); }
.grow { flex:1; }
.view > .card + .card { margin-top:18px; }
select, textarea { width:100%; background:var(--panel2); color:var(--text); border:1px solid var(--line);
                   border-radius:10px; padding:10px 12px; font:inherit; outline:none; }
select:focus, textarea:focus { border-color:var(--accent); }
textarea { resize:vertical; }
.toolbar { display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
.toolbar select { width:auto; }
.checks { display:flex; flex-direction:column; gap:6px; }
.check { display:flex; gap:8px; align-items:flex-start; margin:0; color:var(--text); cursor:pointer; font-size:14px; }
.check input { margin-top:3px; }
.notice { border:1px solid var(--warn); background:#2b2410; color:#ffd98a; border-radius:10px;
          padding:10px 12px; font-size:14px; }
.notice code { background:#00000040; padding:1px 6px; border-radius:6px; }
.tracklist { border:1px solid var(--line); border-radius:10px; max-height:420px; overflow:auto; background:var(--panel2); }
.trow { display:flex; gap:10px; align-items:center; padding:8px 12px; border-bottom:1px solid var(--line);
        margin:0; color:var(--text); cursor:pointer; font-size:14px; }
.trow:last-child { border-bottom:0; }
.trow:hover { background:#2a2f3d; }
.trow.off { cursor:default; opacity:.6; }
.trow .txt { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.trow .txt b { font-weight:600; }
.trow .txt span { color:var(--muted); }
.job-head { display:flex; justify-content:space-between; align-items:center; }
.job-head h2 { margin:0; }
.log { margin:0; background:#0b0d11; border:1px solid var(--line); border-radius:10px; padding:10px 12px;
       max-height:260px; overflow:auto; font:12px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace;
       white-space:pre-wrap; color:#c8ccd6; }
.bar.fail > div { background:var(--danger); }
.set { border-bottom:1px solid var(--line); padding:10px 0; }
.set:last-child { border-bottom:0; }
.set summary { cursor:pointer; color:var(--text); font-size:14px; }
.set summary .meta { color:var(--muted); font-size:13px; margin-left:6px; }
.set table { width:100%; border-collapse:collapse; margin-top:8px; font-size:13px; }
.set td { padding:3px 8px 3px 0; vertical-align:top; }
.set td.t { color:var(--muted); white-space:nowrap; width:70px; }
.set td.q { color:var(--warn); width:24px; }
header #homeBtn { padding:5px 10px; font-size:13px; }
"""

JS = r"""// Landing page, acapella extraction and set digging. Loaded after the main script of the page.
(() => {
  const $ = s => document.querySelector(s);
  function h(tag, props, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (k === 'class') e.className = v;
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v);
    }
    for (const k of kids) { if (k == null) continue; e.append(k.nodeType ? k : document.createTextNode(k)); }
    return e;
  }
  async function call(url, body) {
    const r = await fetch(url, body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    let data = {};
    try { data = await r.json(); } catch (_) {}
    if (!r.ok) throw new Error(data.error || ('Server answered ' + r.status));
    return data;
  }
  const mmss = s => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (_) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (_) {} },
  };

  // ---------------------------------------------------------------- navigation
  const VIEWS = ['home', 'build', 'acapellas', 'dig'];
  const TITLES = { home: 'DJ Toolkit', build: 'Build a set', acapellas: 'Extract acapellas', dig: 'Dig sets' };
  function show(view) {
    if (!VIEWS.includes(view)) view = 'home';
    VIEWS.forEach(v => $('#view-' + v).classList.toggle('hidden', v !== view));
    $('#homeBtn').classList.toggle('hidden', view === 'home');
    $('header h1').textContent = TITLES[view];
    if (view !== 'build') { try { stopPreview(); } catch (_) {} }
    if (view === 'home') loadHome();
    if (view === 'acapellas') acEnter();
    if (view === 'dig') digEnter();
  }
  const go = view => { if (location.hash === '#' + view) show(view); else location.hash = view; };
  window.addEventListener('hashchange', () => show(location.hash.slice(1)));
  $('#homeBtn').addEventListener('click', () => go('home'));
  document.querySelectorAll('[data-go]').forEach(b => b.addEventListener('click', () => go(b.dataset.go)));

  async function loadHome() {
    try {
      const d = await call('/api/home');
      $('#homeBuild').textContent = d.tracks + ' tracks in your library';
      $('#homeAcap').textContent = d.music_folders.length
        ? 'Music folder linked' + (d.acapellas ? ' - ' + d.acapellas + ' acapellas made' : '')
        : (d.problems || []).some(p => p.state === 'denied') ? 'Music folder blocked by macOS (open to fix)'
        : 'No Music folder found yet';
      $('#homeDig').textContent = d.sets_saved ? d.sets_saved + ' sets saved' : '';
    } catch (_) {}
  }

  // shared: show the progress of a background job in a panel
  function renderJob(p, st, finishedText) {
    const panel = $(p.panel);
    panel.classList.toggle('hidden', st.state === 'idle');
    if (st.state === 'idle') return;
    const pct = st.total ? Math.round(100 * st.done / st.total) : (st.state === 'running' ? 0 : 100);
    const bar = $(p.bar);
    bar.classList.toggle('done', st.state === 'done');
    bar.classList.toggle('fail', st.state === 'error');
    bar.firstChild.style.width = pct + '%';
    let step;
    if (st.state === 'running') step = (st.current || 'Starting...') + (st.total ? '  (' + st.done + ' / ' + st.total + ')' : '');
    else if (st.state === 'error') step = 'Stopped: ' + st.error;
    else if (st.state === 'cancelled') step = 'Cancelled.';
    else step = finishedText(st.result || {});
    $(p.step).textContent = step;
    $(p.time).textContent = mmss(st.seconds || 0);
    $(p.cancel).classList.toggle('hidden', st.state !== 'running');
    $(p.cancel).disabled = false;
    const log = $(p.log);
    const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    log.textContent = (st.log || []).join('\n');
    if (atBottom) log.scrollTop = log.scrollHeight;
  }
  function follow(p, statusUrl, renderFn, onFinish) {
    clearTimeout(p.timer);
    const gen = p.gen = (p.gen || 0) + 1;            // an older loop stops when a newer one starts
    const tick = async () => {
      let st;
      try { st = await call(statusUrl); } catch (_) { if (gen === p.gen) p.timer = setTimeout(tick, 2000); return; }
      if (gen !== p.gen) return;
      renderFn(st);
      if (st.state === 'running') { p.wasRunning = true; p.timer = setTimeout(tick, 1000); }
      else if (p.wasRunning) { p.wasRunning = false; onFinish(st); }
    };
    tick();
  }
  function depsNotice(box, problems) {
    box.replaceChildren();
    box.classList.toggle('hidden', !problems.length);
    problems.forEach(([text, cmd]) => box.append(h('div', null, text + ' ', h('code', null, cmd))));
  }

  // ---------------------------------------------------------------- acapellas
  const ac = { rows: [], folders: [], sel: new Set(), loaded: false, deps: null, running: false, timer: null, wasRunning: false };
  const AC_JOB = { panel: '#acJob', bar: '#acBar', step: '#acStep', time: '#acTime', cancel: '#acCancel', log: '#acLog' };

  function acEnter() {
    if (!ac.loaded) acLoad(false);
    follow(ac, '/api/acapellas/status', acRenderJob, () => acLoad(false));
  }
  async function acLoad(rescan) {
    $('#acList').replaceChildren(h('div', { class: 'empty' }, rescan ? 'Looking at your Music folder...' : 'Loading your tracks...'));
    try {
      const q = new URLSearchParams({ source: 'folder', format: $('#acFormat').value });
      if (rescan) q.set('rescan', '1');
      const d = await call('/api/acapellas?' + q);
      ac.rows = d.rows; ac.deps = d.deps; ac.folders = d.folders || []; ac.loaded = true;
      acFolderShow(d);
      $('#acOut').textContent = d.out;
      const problems = [];
      if (!d.deps.ffmpeg) problems.push(['ffmpeg is missing. Install it with', 'brew install ffmpeg']);
      if (!d.deps.audio_separator) problems.push(['audio-separator is missing. Install it with', 'pip install "audio-separator[cpu]"']);
      depsNotice($('#acDeps'), problems);
      acRender();
    } catch (e) {
      $('#acList').replaceChildren(h('div', { class: 'empty' }, 'Could not load the tracks: ' + e.message));
    }
  }
  function acFiltered() {
    const q = $('#acSearch').value.trim().toLowerCase(), f = $('#acFilter').value;
    return ac.rows.filter(r => {
      const [, artist, name, status, done] = r;
      if (f === 'todo' && !(status === 'ready' && !done)) return false;
      if (f === 'done' && !done) return false;
      if (f === 'unavailable' && status === 'ready') return false;
      return !q || (artist + ' ' + name).toLowerCase().includes(q);
    });
  }
  function acRender() {
    const rows = acFiltered(), LIMIT = 300;
    const list = $('#acList');
    list.replaceChildren();
    if (!rows.length) list.append(h('div', { class: 'empty' }, ac.rows.length ? 'No track matches.'
      : ac.folders.length ? 'No audio files found in your Music folder.'
      : 'No Music folder could be read. See the message above, or paste the path of your music in the Music folder field.'));
    for (const [id, artist, name, status, done] of rows.slice(0, LIMIT)) {
      const ok = status === 'ready';
      const box = h('input', { type: 'checkbox' });
      box.checked = ac.sel.has(id); box.disabled = !ok;
      box.addEventListener('change', () => { box.checked ? ac.sel.add(id) : ac.sel.delete(id); acCount(); });
      const chip = done ? h('span', { class: 'chip good' }, 'done')
        : status === 'protected' ? h('span', { class: 'chip' }, 'protected Apple Music file')
        : status === 'missing' ? h('span', { class: 'chip' }, 'file not found') : null;
      list.append(h('label', { class: 'trow' + (ok ? '' : ' off') }, box,
        h('span', { class: 'txt' }, h('b', null, name), artist ? h('span', null, '  ' + artist) : null), chip));
    }
    if (rows.length > LIMIT) list.append(h('div', { class: 'empty' }, 'Showing the first ' + LIMIT + ' of ' + rows.length + '. Use the search to narrow down.'));
    const ready = ac.rows.filter(r => r[3] === 'ready').length, done = ac.rows.filter(r => r[4]).length;
    $('#acInfo').textContent = ac.rows.length + ' tracks, ' + ready + ' ready, ' + done + ' done';
    acCount();
  }
  function acCount() {
    const n = ac.sel.size, depsOk = ac.deps && ac.deps.ffmpeg && ac.deps.audio_separator;
    const b = $('#acStart');
    b.textContent = n ? 'Extract ' + n + ' track' + (n > 1 ? 's' : '') : 'Extract';
    b.disabled = !n || ac.running || !depsOk;
    b.title = depsOk ? '' : 'Install the missing tools first (see above)';
  }
  function acRenderJob(st) {
    ac.running = st.state === 'running';
    renderJob(AC_JOB, st, r => 'Done: ' + (r.done || 0) + ' extracted' + (r.silent ? ' (' + r.silent + ' with almost no vocals)' : '') +
      ', ' + (r.skipped || 0) + ' already done, ' + (r.failed || 0) + ' failed.');
    acCount();
  }
  function acFolderShow(d) {
    const box = $('#acFolderNotice'), problems = d.problems || [];
    box.replaceChildren();
    if (document.activeElement !== $('#acFolder')) $('#acFolder').value = d.chosen || '';
    $('#acFolderInfo').textContent = ac.folders.length
      ? 'Reading from: ' + ac.folders.join('  +  ')
      : 'No Music folder could be read yet.';
    const denied = problems.some(p => p.state === 'denied') || (d.walk_errors || []).length;
    problems.forEach(p => box.append(h('div', null, p.state === 'denied'
      ? 'macOS does not let Terminal read ' + p.folder + '.' : p.message)));
    (d.walk_errors || []).forEach(e => box.append(h('div', null, 'Could not read part of the folder: ' + e)));
    if (denied) {
      box.append(h('div', null, 'To allow it: System Settings > Privacy & Security > Full Disk Access, turn on Terminal ' +
        '(or the app you start Set_app.py from), then quit Terminal with Cmd+Q, reopen it and run ', h('code', null, 'python3 Set_app.py'), ' again.'));
      box.append(h('div', null, 'Or copy your wav, mp3 and flac files into the project once with ', h('code', null, 'python3 src/copy_music.py'), ' and press Rescan.'));
    }
    box.classList.toggle('hidden', !box.childNodes.length);
  }
  async function acFolderSet(folder) {
    $('#acFolderUse').disabled = $('#acFolderReset').disabled = true;
    try {
      await call('/api/music-folder', { folder });
      ac.sel.clear();
      await acLoad(true);
    } catch (e) {
      const box = $('#acFolderNotice');
      box.replaceChildren(h('div', null, e.message.replace(/^ValueError: /, '')));
      box.classList.remove('hidden');
    } finally { $('#acFolderUse').disabled = $('#acFolderReset').disabled = false; }
  }
  $('#acFolderUse').addEventListener('click', () => acFolderSet($('#acFolder').value));
  $('#acFolder').addEventListener('keydown', e => { if (e.key === 'Enter') acFolderSet($('#acFolder').value); });
  $('#acFolderReset').addEventListener('click', () => { $('#acFolder').value = ''; acFolderSet(''); });
  $('#acFormat').addEventListener('change', () => acLoad(false));
  $('#acRescan').addEventListener('click', () => { ac.sel.clear(); acLoad(true); });
  $('#acSearch').addEventListener('input', acRender);
  $('#acFilter').addEventListener('change', acRender);
  $('#acClear').addEventListener('click', () => { ac.sel.clear(); acRender(); });
  $('#acSelectShown').addEventListener('click', () => { acFiltered().forEach(r => { if (r[3] === 'ready') ac.sel.add(r[0]); }); acRender(); });
  $('#acStart').addEventListener('click', async () => {
    $('#acStart').disabled = true;
    try {
      const st = await call('/api/acapellas/start', {
        source: 'folder', format: $('#acFormat').value, ids: [...ac.sel],
        instrumentals: $('#acInst').checked, overwrite: $('#acRedo').checked });
      acRenderJob(st);
      ac.sel.clear();
      ac.wasRunning = true;                          // refresh the list when it ends, even if it ends at once
      follow(ac, '/api/acapellas/status', acRenderJob, () => acLoad(false));
    } catch (e) { alert(e.message); acCount(); }
  });
  $('#acCancel').addEventListener('click', async () => {
    $('#acCancel').disabled = true;
    try { await call('/api/acapellas/cancel', {}); } catch (_) {}
  });

  // ---------------------------------------------------------------- dig sets
  const dg = { info: null, timer: null, wasRunning: false };
  const DIG_JOB = { panel: '#digJob', bar: '#digBar', step: '#digStep', time: '#digTime', cancel: '#digCancel', log: '#digLog' };

  async function digEnter() {
    if (!dg.info) {
      try {
        dg.info = await call('/api/dig');
        $('#digOut').textContent = dg.info.out;
        if (!$('#digArtists').value) $('#digArtists').value = dg.info.artists || '';
        digDeps();
      } catch (e) { $('#digDeps').textContent = e.message; $('#digDeps').classList.remove('hidden'); }
    }
    digResults();
    follow(dg, '/api/dig/status', digRenderJob, () => digResults());
  }
  function digDeps() {
    if (!dg.info) return;
    const d = dg.info.deps, problems = [];
    if (!d.yt_dlp) problems.push(['yt-dlp is missing. Install it with', 'pip install yt-dlp']);
    if ($('#digIdentify').checked) {
      if (!d.ffmpeg) problems.push(['ffmpeg is missing (needed to recognise audio). Install it with', 'brew install ffmpeg']);
      if (!d.shazamio) problems.push(['shazamio is missing. Install it with', 'pip install shazamio']);
    }
    depsNotice($('#digDeps'), problems);
    $('#digStart').disabled = problems.length > 0 || dg.running;
  }
  function digRenderJob(st) {
    dg.running = st.state === 'running';
    renderJob(DIG_JOB, st, r => 'Done: ' + (r.sets != null ? r.sets : 0) + ' set(s) saved in total.');
    digDeps();
  }
  async function digResults() {
    const box = $('#digResults');
    try {
      const d = await call('/api/dig/results');
      box.replaceChildren();
      if (!d.sets.length) { box.append(h('div', { class: 'empty' }, 'Nothing yet.')); return; }
      for (const s of d.sets) {
        const rows = s.tracklist.map(t => h('tr', null,
          h('td', { class: 't' }, t.start || ''),
          h('td', null, (t.artist || '') + ' - ' + (t.title || '')),
          h('td', { class: 'q', title: 'Not sure about this one' }, t.confidence === 'low' ? '?' : '')));
        const link = /^https?:\/\//.test(s.url || '') ? h('a', { href: s.url, target: '_blank', rel: 'noopener', style: 'color:var(--accent2)' }, 'open') : null;
        box.append(h('details', { class: 'set' },
          h('summary', null, (s.uploader || '') + ' - ' + (s.title || ''),
            h('span', { class: 'meta' }, (s.duration || '') + ' - ' + s.tracklist.length + ' tracks' + (s.source ? ' (' + s.source + ')' : ''))),
          link, s.tracklist.length ? h('table', null, ...rows) : h('div', { class: 'muted' }, 'No tracklist found for this set.')));
      }
    } catch (e) { box.replaceChildren(h('div', { class: 'empty' }, 'Could not read the results: ' + e.message)); }
  }
  $('#digIdentify').addEventListener('change', digDeps);
  $('#digStart').addEventListener('click', async () => {
    $('#digStart').disabled = true;
    try {
      const st = await call('/api/dig/start', {
        artists: $('#digArtists').value, sets: $('#digSets').value, identify: $('#digIdentify').checked,
        refresh: $('#digRefresh').checked, min_minutes: +$('#digMin').value, max_sets: +$('#digMax').value });
      digRenderJob(st);
      dg.wasRunning = true;
      follow(dg, '/api/dig/status', digRenderJob, () => digResults());
    } catch (e) { alert(e.message); digDeps(); }
  });
  $('#digCancel').addEventListener('click', async () => {
    $('#digCancel').disabled = true;
    try { await call('/api/dig/cancel', {}); } catch (_) {}
  });

  show(location.hash.slice(1));
})();
"""
