/* Paket penceresi: kurulu paket, sürüm değiştirme (önce değişiklik listesi), elle yüklenecek dosyalar, geri alma. */
(function () {
  const root = document.getElementById('pack-root');
  if (!root) return;
  const id = root.dataset.instanceId;
  const $ = (k) => document.getElementById(k);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const prog = VuluProgress.attach('pack');
  const LOADERS = { vanilla: 'Vanilla', fabric: 'Fabric', forge: 'Forge', neoforge: 'NeoForge' };
  const TYPES = { beta: _t('beta'), alpha: _t('alfa'), archived: _t('arşiv') };
  let state = null, versions = [], timer = null, watching = null, listed = null;

  const note = (kind, text) => $('pack-notes').replaceChildren(...(text ? [el('div', `alert alert-${kind} py-2 small`, text)] : []));
  const fail = (e) => note('danger', String(e.message || e));
  const mb = (n) => n < 1048576 ? Math.max(1, Math.round(n / 1024)) + ' KB' : (n / 1048576).toLocaleString(VULU_LANG, { maximumFractionDigits: 1 }) + ' MB';
  async function api(path, data) {
    const r = await fetch(`/api/instances/${id}/pack${path}`, data ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) } : { cache: 'no-store' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(typeof j.detail === 'string' ? j.detail : (_t('Hata ') + r.status)); e.status = r.status; throw e; }
    return j;
  }
  const stopped = () => state && (state.status === 'stopped' || state.status === 'crashed');

  // ---------- durum ----------
  async function load() {
    clearTimeout(timer);
    try { state = await api(''); } catch (e) { fail(e); return; }
    const h = state.installed;
    $('pack-title').textContent = h ? h.title : _t('Henüz kurulmadı');
    $('pack-sub').textContent = h
      ? _t('Kurulu sürüm: {v}', { v: h.version }) + ` · ${LOADERS[h.loader] || h.loader} ${h.loader_version} · MC ${h.mc}` + (h.at ? ' · ' + h.at.slice(0, 16) : '')
      : _t('Paket, sunucu ilk kez başlatılınca kurulur.');
    if (h && h.icon) { $('pack-icon').src = h.icon; $('pack-icon').classList.remove('d-none'); $('pack-icon').onerror = () => $('pack-icon').classList.add('d-none'); }
    pendingRow(); manualCard(); rollbackCard(); lists();
    refreshButton();
    if (listed !== null && listed !== (h ? h.version_id : '')) loadVersions();     // kurulum bitti: "kurulu" işareti yeni sürüme geçsin
    if (state.job_id) watch(state.job_id);
    else if (state.status === 'preparing') timer = setTimeout(load, 1500);
    else prog.hide();
  }

  function watch(jobId) {
    if (watching === jobId) return;
    watching = jobId;
    VuluProgress.watchJob(jobId, (s) => {
      prog.show(s);
      if (s.status === 'running') return;
      watching = null;
      VuluModal.changed();
      setTimeout(load, 800);                          // kurulumun sonraki adımı başlamış olabilir
    });
  }

  function pendingRow() {
    const box = $('pending-row');
    const show = state.pending && state.installed && state.status !== 'preparing';
    box.classList.toggle('d-none', !show);
    if (!show) return;
    const v = versions.find(x => x.id === state.wanted);
    box.replaceChildren(el('span', '', _t('{v} seçildi ama henüz kurulmadı.', { v: v ? v.number : state.wanted }) + ' '));
    if (stopped() && !state.manual.length) {
      const go = el('button', 'btn btn-sm btn-primary me-1', _t('Şimdi kur')); go.type = 'button';
      go.addEventListener('click', install);
      box.appendChild(go);
    }
    const x = el('button', 'btn btn-sm btn-outline-secondary', _t('Vazgeç')); x.type = 'button';
    x.addEventListener('click', async () => { try { await api('/cancel', {}); VuluModal.changed(); load(); } catch (e) { fail(e); } });
    box.appendChild(x);
  }

  async function install() {
    try { await api('/install', {}); note(); VuluModal.changed(); setTimeout(load, 400); } catch (e) { fail(e); }
  }

  // ---------- elle yüklenecek dosyalar ----------
  function manualCard() {
    const m = state.manual, waiting = state.pending && state.status !== 'preparing';
    $('manual-card').classList.toggle('d-none', !m.length || !waiting);
    $('manual-title').textContent = _t('{n} dosyayı senin indirmen gerekiyor', { n: m.length });
    $('manual-list').replaceChildren(...m.map(x => {
      const li = el('li'), a = el('a', '', x.title);
      a.href = x.page; a.target = '_blank'; a.rel = 'noopener noreferrer';
      li.append(a, el('span', 'text-body-secondary small', ' ' + x.path.split('/').pop() + (x.size ? ' · ' + mb(x.size) : '')));
      return li;
    }));
    $('manual-continue').disabled = !!m.length || !stopped();
    $('manual-skip').disabled = !stopped();
  }

  async function upload(files) {
    let ok = 0; const bad = [];
    for (const f of files) {
      const fd = new FormData(); fd.append('file', f, f.name);
      try {
        prog.show({ status: 'running', title: _t('Yükleniyor'), percent: 100 * (ok + bad.length) / files.length, message: f.name });
        const r = await fetch(`/api/instances/${id}/pack/manual/upload`, { method: 'POST', body: fd });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : (_t('Hata ') + r.status));
        ok++;
      } catch (e) { bad.push(String(e.message || e)); }
    }
    prog.hide();
    await load();
    if (bad.length) note('danger', bad.join(' '));
    else if (state.manual.length) note('success', _t('{n} dosya doğrulandı, {k} dosya kaldı.', { n: ok, k: state.manual.length }));
    else if (stopped()) { note('success', _t('Bütün dosyalar tamam, kurulum başlıyor.')); install(); }
  }
  const drop = $('drop'), input = $('manual-files');
  drop.addEventListener('click', () => input.click());
  drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
  input.addEventListener('click', (e) => e.stopPropagation());
  input.addEventListener('change', () => { if (input.files.length) upload([...input.files]); input.value = ''; });
  ['dragenter', 'dragover'].forEach(t => root.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(t => root.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove('over'); }));
  root.addEventListener('drop', (e) => { if (state && state.manual.length && e.dataTransfer.files.length) upload([...e.dataTransfer.files]); });
  $('manual-continue').addEventListener('click', install);
  $('manual-skip').addEventListener('click', async () => {
    if (!confirm(_t('{n} mod kurulmadan devam edilsin mi? Başka modlar bunları istiyorsa sunucu açılmayabilir.', { n: state.manual.length }))) return;
    try { await api('/manual/skip', { paths: state.manual.map(m => m.path) }); install(); } catch (e) { fail(e); }
  });

  // ---------- sürümler ----------
  async function loadVersions() {
    const sel = $('pack-version');
    try { versions = (await api('/versions')).items; }
    catch (e) { sel.replaceChildren(el('option', '', _t('Sürümler alınamadı'))); note('warning', String(e.message || e)); return; }
    const have = state && state.installed && state.installed.version_id;
    listed = have || '';
    const cur = versions.find(v => v.id === have);
    sel.replaceChildren(...versions.map(v => {
      const o = el('option', '', [v.number, TYPES[v.type] ? `(${TYPES[v.type]})` : '', v.mc ? `· MC ${v.mc}` : '', v.date ? '· ' + v.date.slice(0, 10) : '',
        v.id === have ? '· ' + _t('kurulu') : ''].filter(Boolean).join(' '));
      o.value = v.id; o.disabled = !v.supported;
      return o;
    }));
    const latest = versions.find(v => v.supported && v.type === 'release') || versions.find(v => v.supported);
    if (latest) sel.value = (cur && versions.indexOf(cur) < versions.indexOf(latest) ? cur : latest).id;
    if (latest && have && !state.pending && latest.id !== have && !(cur && versions.indexOf(cur) < versions.indexOf(latest))) note('info', _t('Yeni sürüm var: {v}', { v: latest.number }));
    refreshButton(); pendingRow();
  }
  function refreshButton() {
    const v = $('pack-version').value, have = state && state.installed;
    $('pack-preview').disabled = !have || !versions.length || !v || v === have.version_id || state.status === 'preparing';
  }
  $('pack-version').addEventListener('change', () => { $('pack-changes').replaceChildren(); refreshButton(); });

  $('pack-preview').addEventListener('click', async () => {
    const v = $('pack-version').value;
    $('pack-preview').disabled = true; $('pack-changes').replaceChildren(); note();
    try {
      const { job_id } = await api('/preview', { version: v });
      const logP = api('/changelog?version=' + encodeURIComponent(v)).catch(() => ({}));
      VuluProgress.watchJob(job_id, async (s) => {
        prog.show(s);
        if (s.status === 'running') return;
        prog.hide(); refreshButton();
        if (s.status === 'error') { note('danger', s.error); return; }
        showChanges(s.result, await logP);
      });
    } catch (e) { fail(e); refreshButton(); }
  });

  function group(title, items, open) {
    if (!items.length) return null;
    const d = el('details', 'change-group'); d.open = open && items.length <= 25;
    d.appendChild(el('summary', '', `${title} (${items.length})`));
    const ul = el('ul'); items.forEach(x => ul.appendChild(el('li', '', x))); d.appendChild(ul);
    return d;
  }

  function showChanges(r, log) {
    const box = $('pack-changes');
    const parts = [el('div', 'fw-semibold mb-1', `${r.from || '?'} → ${r.version}`)];
    if (r.platform_changes) parts.push(el('div', 'alert alert-warning py-2 small', _t('Bu sürüm {a} {b} kullanıyor; sunucu şu an {c} {d}. Geçişten sonra dünya eski sürümle açılamayabilir.',
      { a: LOADERS[r.loader] || r.loader, b: r.mc, c: LOADERS[r.loader_from] || r.loader_from, d: r.mc_from })));
    if (!r.known) parts.push(el('div', 'alert alert-warning py-2 small', _t('Kurulu sürümün dosya listesi bilinmiyor; pakette artık olmayan eski modlar sunucuda kalabilir.')));
    parts.push(group(_t('Eklenecek modlar'), r.added, true), group(_t('Kaldırılacak modlar'), r.removed, true),
      group(_t('Güncellenecek modlar'), r.updated.map(u => u.from || u.to ? `${u.title}: ${u.from || '?'} → ${u.to || '?'}` : u.title), true),
      group(_t('Senin indirmen gereken dosyalar'), r.manual.map(m => m.title), true));
    if (!r.added.length && !r.removed.length && !r.updated.length) parts.push(el('div', 'small text-body-secondary', _t('Mod listesi değişmiyor.')));
    if (r.other_files) parts.push(el('div', 'small text-body-secondary', _t('{n} ayar ya da başka dosya da yenilenecek.', { n: r.other_files })));
    if (r.size) parts.push(el('div', 'small text-body-secondary', _t('İndirilecek: en fazla {s}', { s: mb(r.size) })));
    const text = log.text || (log.notes || []).filter(n => n.note).map(n => `rev ${n.revision}\n${n.note}`).join('\n\n');
    if (text) { const d = el('details', 'change-group'); d.append(el('summary', '', _t('Sürüm notları')), el('pre', 'change-notes', text)); parts.push(d); }

    const chk = el('div', 'form-check mt-3'), cb = el('input', 'form-check-input'), lb = el('label', 'form-check-label small', _t('Önce sunucunun tam yedeğini al (geri dönebilmek için gerekli)'));
    cb.type = 'checkbox'; cb.id = 'pack-backup'; cb.checked = true; lb.htmlFor = cb.id; chk.append(cb, lb);
    const go = el('button', 'btn btn-sm btn-primary mt-2', stopped() ? _t('Bu sürümü kur') : _t('Bir sonraki başlatmada kur')); go.type = 'button';
    go.addEventListener('click', async () => {
      go.disabled = true;
      try {
        const j = await api('/update', { version: r.version_id, backup: cb.checked, allow_change: r.platform_changes });
        VuluModal.changed(); VuluModal.toast(j.message, 'success'); box.replaceChildren(); setTimeout(load, 400);
      } catch (e) { fail(e); go.disabled = false; }
    });
    parts.push(chk, go);
    box.replaceChildren(...parts.filter(Boolean));
  }

  // ---------- geri dön ----------
  function rollbackCard() {
    const b = state.rollback;
    $('rollback-card').classList.toggle('d-none', !b || state.pending);
    if (!b) return;
    $('rollback-text').textContent = _t('Son güncellemeden önce alınan yedekten {v} sürümüne dönülür. Şu anki durumun da önce yedeği alınır.', { v: b.version || '?' });
    $('rollback-btn').disabled = !stopped();
    $('rollback-btn').title = stopped() ? '' : _t('Geri dönmek için önce sunucuyu durdur.');
  }
  $('rollback-btn').addEventListener('click', async () => {
    const keep = $('rollback-world').checked;
    if (!confirm(keep ? _t('Modlar ve ayarlar önceki sürüme dönsün mü? Dünya olduğu gibi kalır.') : _t('Sunucu (dünya dahil) güncellemeden önceki haline dönsün mü?'))) return;
    try {
      const j = await api('/rollback', { keep_world: keep });
      $('rollback-btn').disabled = true;
      VuluProgress.watchJob(j.job_id, (s) => {
        prog.show(s);
        if (s.status === 'running') return;
        VuluModal.changed();
        if (s.status === 'error') { note('danger', s.error); load(); return; }
        VuluModal.toast(_t('Önceki sürüme dönüldü.'), 'success');
        load().then(loadVersions);
      });
    } catch (e) { fail(e); }
  });

  // ---------- kurulmayanlar ve uyarılar ----------
  function lists() {
    const n = state.skipped.reduce((a, g) => a + g.items.length, 0);
    $('skipped-box').classList.toggle('d-none', !n);
    $('skipped-title').textContent = _t('Sunucuya kurulmayan {n} içerik', { n });
    $('skipped-body').replaceChildren(...state.skipped.flatMap(g => [el('div', 'fw-semibold mt-2', `${g.reason} (${g.items.length})`), el('div', 'text-body-secondary', g.items.join(', '))]));
    const w = (state.installed && state.installed.warnings) || [];
    $('warn-box').classList.toggle('d-none', !w.length);
    $('warn-title').textContent = _t('{n} uyarı', { n: w.length });
    $('warn-body').replaceChildren(...w.map(x => el('li', '', x)));
  }

  load().then(loadVersions);
})();
