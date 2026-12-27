/* Modlar penceresi: kurulu liste (toplu işlem), güncelleme ve geri alma, elle yükleme, Modrinth/CurseForge'dan kurulum. */
(function () {
  const root = document.getElementById('mods-root');
  if (!root) return;
  const id = root.dataset.instanceId, noun = root.dataset.noun, fromPack = !!root.dataset.pack;
  const $ = (k) => document.getElementById(k);
  const prog = VuluProgress.attach('mod');
  const notes = $('mod-notes'), body = $('installed-body'), results = $('results'), more = $('more-btn');
  let offset = 0, total = 0, query = '', busy = false, source = 'modrinth', run = 0;
  let items = [], stopped = true;
  const selected = new Set();

  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const link = (href, text) => { const a = el('a', '', text); a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer'; return a; };
  function note(kind, text) { notes.replaceChildren(...(text ? [el('div', `alert alert-${kind} py-2 small mb-2`, text)] : [])); }
  const fail = (e) => note('danger', String(e.message || e));
  async function api(path, opts) {
    const r = await fetch(`/api/instances/${id}/mods/${path}`, opts);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : (_t('Hata ') + r.status));
    return j;
  }
  const post = (path, data) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
  const DONE = _t('Tamam. Değişikliğin geçerli olması için sunucuyu başlat ya da yeniden başlat.');

  // ---------- kurulu liste ----------
  async function loadInstalled() {
    let j;
    try { j = await api('installed'); } catch (e) { fail(e); return; }
    items = j.items;
    stopped = j.status === 'stopped' || j.status === 'crashed';
    const files = new Set(items.map(i => i.file));
    [...selected].forEach(f => { if (!files.has(f)) selected.delete(f); });
    const off = items.filter(i => !i.enabled).length;
    $('mod-count').textContent = items.length ? _t('{n} dosya', { n: items.length }) + (off ? ' · ' + _t('{n} kapalı', { n: off }) : '') : '';
    body.dataset.empty = _t('Henüz {v0} yok (klasör: {dir}/).', { v0: noun.toLowerCase(), dir: j.dir });
    drawList();
    manual(j.manual);
    const u = $('upd-undo');
    u.classList.toggle('d-none', !j.undo);
    if (j.undo) { u.lastElementChild.textContent = _t('Son güncellemeyi geri al ({n})', { n: j.undo.count }); u.disabled = !stopped; }
    $('mod-drop').classList.toggle('disabled', !stopped);
    if (!stopped) note('warning', _t('Sunucu çalışırken modlar değiştirilemez. Mod eklemek, silmek ya da açıp kapatmak için önce sunucuyu durdur.'));
  }

  const visible = () => { const q = $('mod-filter').value.trim().toLowerCase(); return items.filter(i => !q || (i.title + ' ' + i.file).toLowerCase().includes(q)); };
  function drawList() {
    const rows = visible();
    body.replaceChildren(...rows.map(row));
    if (!rows.length) { const td = el('td', 'text-body-secondary', items.length ? _t('Sonuç yok.') : body.dataset.empty); td.colSpan = 6; body.appendChild(el('tr')).appendChild(td); }
    bulkBar();
  }
  function row(it) {
    const tr = el('tr', it.enabled ? '' : 'mod-off');
    const s = el('td', 'mods-sel'), sc = el('input', 'form-check-input'); sc.type = 'checkbox'; sc.checked = selected.has(it.file); sc.disabled = !stopped; sc.setAttribute('aria-label', it.title);
    sc.addEventListener('change', () => { if (sc.checked) selected.add(it.file); else selected.delete(it.file); bulkBar(); });
    s.appendChild(sc); tr.appendChild(s);
    const name = el('td', 'mods-name'); name.appendChild(el('span', 'mod-title', it.title));
    if (it.title !== it.file.replace(/\.disabled$/, '')) name.appendChild(el('span', 'mod-file', it.file.replace(/\.disabled$/, '')));
    tr.appendChild(name);
    tr.appendChild(el('td', 'small text-body-secondary mods-ver', it.version));
    const src = el('td', 'mods-src'); src.appendChild(el('span', 'badge text-bg-secondary', it.source)); if (it.origin) src.title = it.origin; tr.appendChild(src);
    const en = el('td', 'text-center'), sw = el('div', 'form-check form-switch d-inline-block m-0 p-0'), cb = el('input', 'form-check-input m-0'); cb.type = 'checkbox'; cb.checked = it.enabled; cb.disabled = !stopped;
    cb.setAttribute('role', 'switch'); cb.setAttribute('aria-label', _t('Etkin') + ': ' + it.title);
    cb.addEventListener('change', () => act('toggle', { filename: it.file, enabled: cb.checked }));
    sw.appendChild(cb); en.appendChild(sw); tr.appendChild(en);
    const del = el('td', 'text-end'), b = el('button', 'btn btn-sm btn-outline-danger'); b.type = 'button'; b.disabled = !stopped; b.title = _t('Sil');
    b.appendChild(el('i', 'bi bi-trash'));
    b.addEventListener('click', () => { if (confirm(_t('{title} silinsin mi? Başka modların bağımlılığı olabilir.', { title: it.title }) + packWarn([it]))) act('remove', { filename: it.file }); });
    del.appendChild(b); tr.appendChild(del);
    return tr;
  }
  const packWarn = (list) => fromPack && list.some(i => i.kind === 'pack') ? '\n\n' + _t('Pakete ait modlar paket güncellenince geri gelir. Kalıcı olarak istemiyorsan silmek yerine kapat; kapalı mod güncellemede de kapalı kalır.') : '';

  // ---------- toplu işlem ----------
  function bulkBar() {
    const vis = visible(), n = selected.size;
    $('bulk-bar').classList.toggle('d-none', !n);
    $('bulk-count').textContent = _t('{n} seçili', { n });
    const all = $('sel-all'), k = vis.filter(i => selected.has(i.file)).length;
    all.disabled = !stopped || !vis.length; all.checked = !!vis.length && k === vis.length; all.indeterminate = k > 0 && k < vis.length;
  }
  $('sel-all').addEventListener('change', (e) => { visible().forEach(i => e.target.checked ? selected.add(i.file) : selected.delete(i.file)); drawList(); });
  $('mod-filter').addEventListener('input', drawList);
  $('bulk-bar').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-bulk]');
    if (!b || !selected.size) return;
    const files = [...selected], list = items.filter(i => selected.has(i.file));
    if (b.dataset.bulk === 'remove' && !confirm(_t('Seçilen {n} mod silinsin mi? Bu işlem geri alınamaz.', { n: files.length }) + packWarn(list))) return;
    try {
      const j = await post('bulk', { action: b.dataset.bulk, files });
      selected.clear(); VuluModal.changed();
      if (j.errors.length) note('warning', _t('{n} dosyada işlem yapıldı. Yapılamayanlar: ', { n: j.count }) + j.errors.join(' ')); else note('success', DONE);
    } catch (x) { fail(x); }
    loadInstalled(); loadCheck();
  });

  // ---------- elle yükleme ----------
  function manual(list) {
    $('mod-manual').classList.toggle('d-none', !list.length);
    $('mod-manual-title').textContent = _t('{n} dosyayı senin indirmen gerekiyor', { n: list.length });
    $('mod-manual-list').replaceChildren(...list.map(m => { const li = el('li'); li.append(link(m.page, m.title), el('span', 'small text-body-secondary', ' ' + m.filename)); return li; }));
  }
  $('mod-manual-cancel').addEventListener('click', async () => { try { await post('manual/cancel', {}); loadInstalled(); } catch (e) { fail(e); } });
  async function upload(files) {
    if (!stopped) return;
    const ok = [], bad = [], warn = [];
    for (const f of files) {
      const fd = new FormData(); fd.append('file', f, f.name);
      try {
        prog.show({ status: 'running', title: _t('Yükleniyor'), percent: 100 * (ok.length + bad.length) / files.length, message: f.name });
        const j = await api('upload', { method: 'POST', body: fd });
        ok.push(j.title);
        if (j.same_mod.length) warn.push(_t('{a} ile {b} aynı mod; birini kapat ya da sil, yoksa sunucu açılmaz.', { a: j.file, b: j.same_mod.join(', ') }));
        if (j.client_only) warn.push(_t('{a} yalnızca oyuncuda çalışan bir mod; sunucuda sorun çıkarabilir.', { a: j.file }));
      } catch (e) { bad.push(String(e.message || e)); }
    }
    prog.hide();
    if (ok.length) VuluModal.changed();
    await loadInstalled(); loadCheck();
    if (bad.length || warn.length) note(bad.length ? 'danger' : 'warning', [...bad, ...warn].join(' ')); else note('success', _t('Yüklendi: {names}', { names: ok.join(', ') }));
  }
  const drop = $('mod-drop'), input = $('mod-files');
  drop.addEventListener('click', () => { if (stopped) input.click(); });
  drop.addEventListener('keydown', (e) => { if (stopped && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); input.click(); } });
  input.addEventListener('click', (e) => e.stopPropagation());
  input.addEventListener('change', () => { if (input.files.length) upload([...input.files]); input.value = ''; });
  ['dragenter', 'dragover'].forEach(t => root.addEventListener(t, (e) => { e.preventDefault(); if (stopped) drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(t => root.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove('over'); }));
  root.addEventListener('drop', (e) => { if (e.dataTransfer.files.length) upload([...e.dataTransfer.files]); });

  // ---------- bağımlılık denetimi ----------
  const checkBox = $('mod-check');
  async function loadCheck() {
    try {
      const r = await api('check');
      checkBox.replaceChildren();
      if (r.missing.length) {
        const a = el('div', 'alert alert-danger py-2 small mb-2');
        a.appendChild(el('strong', '', _t('{length} zorunlu bağımlılık eksik — sunucu açılmayabilir.', { length: r.missing.length })));
        a.appendChild(el('div', 'mb-1', $('mod-sources') ? _t("Bir ada tıklayınca aşağıda aranır. Modrinth'te çıkmazsa CurseForge sekmesine geç.") : _t('Bir ada tıklayınca aşağıda aranır.')));
        const ul = el('ul', 'mb-0 ps-3');
        r.missing.slice(0, 50).forEach(m => {
          const li = el('li'), b = el('button', 'btn btn-link btn-sm p-0 align-baseline', m.id); b.type = 'button';
          b.addEventListener('click', () => { $('search-q').value = m.id; search(true); $('search-q').scrollIntoView({ behavior: 'smooth', block: 'center' }); });
          li.append(b, el('span', 'text-body-secondary', _t(' — isteyen: ') + m.required_by.slice(0, 3).join(', ')));
          ul.appendChild(li);
        });
        a.appendChild(ul); checkBox.appendChild(a);
      }
      if (r.client_only.length) {
        const w = el('div', 'alert alert-warning py-2 small mb-2');
        w.appendChild(el('strong', '', _t('İstemciye özel modlar: ')));
        w.appendChild(document.createTextNode(r.client_only.map(c => c.name).join(', ') + '. ' + _t('Sunucuda gerekmez ve çökmeye yol açabilir.') + ' '));
        const b = el('button', 'btn btn-sm btn-outline-secondary', _t('Hepsini kapat')); b.type = 'button'; b.disabled = !stopped;
        b.addEventListener('click', async () => { try { await post('bulk', { action: 'disable', files: r.client_only.map(c => c.file) }); VuluModal.changed(); note('success', DONE); } catch (e) { fail(e); } loadInstalled(); loadCheck(); });
        w.appendChild(b); checkBox.appendChild(w);
      }
    } catch (e) { /* denetim isteğe bağlı: hata sessizce geçilir */ }
  }

  async function act(kind, data) {
    try { await post(kind, data); note('success', DONE); VuluModal.changed(); }
    catch (e) { fail(e); }
    loadInstalled(); loadCheck();
  }

  // ---------- arama ----------
  function card(h) {
    const col = el('div', 'col-md-6 col-xl-4'), c = el('div', 'card static h-100'), b = el('div', 'card-body d-flex gap-3');
    const im = el(h.icon ? 'img' : 'div', 'mod-icon pack-thumb');
    if (h.icon) { im.src = h.icon; im.alt = ''; im.referrerPolicy = 'no-referrer'; im.loading = 'lazy'; }
    const mid = el('div', 'flex-grow-1 min-w-0'), t = el('h3', 'h6 mb-1'), a = link(h.url, h.title); a.className = 'text-reset text-decoration-none'; t.appendChild(a);
    mid.append(t, el('p', 'small text-body-secondary mb-1 mod-desc', h.description),
      el('div', 'small text-body-secondary', _t('{author} · {n} indirme', { author: h.author, n: h.downloads.toLocaleString(VULU_LANG) })));
    if (h.manual) mid.appendChild(el('span', 'badge text-bg-secondary mt-1', _t('elle indirilir')));
    const btn = el('button', 'btn btn-sm align-self-start flex-shrink-0 ' + (h.installed ? 'btn-outline-secondary' : 'btn-primary'), h.installed ? _t('Kurulu ✓') : _t('Kur'));
    btn.type = 'button'; btn.disabled = h.installed; if (h.installed) btn.dataset.done = '1';
    btn.addEventListener('click', () => install(h, btn));
    b.append(im, mid, btn); c.appendChild(b); col.appendChild(c);
    return col;
  }
  async function search(reset) {
    const my = ++run, cf = source === 'curseforge';
    root.querySelectorAll('[data-hint]').forEach(p => p.classList.toggle('d-none', p.dataset.hint !== source));
    more.classList.add('d-none');
    if (reset) { offset = 0; results.replaceChildren(el('p', 'text-body-secondary small', _t('Aranıyor…'))); query = $('search-q').value.trim(); }
    const locked = cf && !$('cf-link').dataset.linked;
    if ($('cf-link')) $('cf-link').classList.toggle('d-none', !locked);
    if (locked) { results.replaceChildren(); return; }
    try {
      const j = await api(`search?source=${source}&q=${encodeURIComponent(query)}&offset=${offset}`);
      if (my !== run) return;
      if (reset) results.replaceChildren();
      total = j.total; offset = j.next;
      j.hits.forEach(h => results.appendChild(card(h)));
      if (!results.children.length) results.appendChild(el('p', 'text-body-secondary', _t('Sonuç yok.')));
      if (offset < total && j.hits.length) more.classList.remove('d-none');
    } catch (e) { if (my === run) { if (reset) results.replaceChildren(); fail(e); } }
  }
  if ($('mod-sources')) $('mod-sources').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-source]');
    if (!b || b.dataset.source === source) return;
    source = b.dataset.source;
    $('mod-sources').querySelectorAll('button').forEach(x => { x.classList.toggle('active', x === b); x.setAttribute('aria-selected', x === b ? 'true' : 'false'); });
    search(true);
  });

  // ---------- kurulum ----------
  const lock = (on) => { busy = on; results.querySelectorAll('button').forEach(x => { x.disabled = on || !!x.dataset.done; }); };
  async function install(h, btn) {
    if (busy) return;
    lock(true); note();
    const finish = (s) => {
      if (s.status === 'done') {
        VuluModal.changed();
        const r = s.result || {}, w = r.warnings || [];
        if (!r.manual) { btn.textContent = _t('Kurulu ✓'); btn.className = 'btn btn-sm align-self-start flex-shrink-0 btn-outline-secondary'; btn.dataset.done = '1'; }
        const text = r.manual ? _t('{title}: {n} dosyayı senin indirmen gerekiyor; bağlantılar yukarıda.', { title: h.title, n: r.manual })
          : _t('{title} kuruldu ({v1} dosya). Etkin olması için sunucuyu (yeniden) başlat.', { title: h.title, v1: r.count || 1 });
        note(w.length || r.manual ? 'warning' : 'success', text + (w.length ? _t(' Uyarılar: ') + w.join(' ') : ''));
        if (r.manual) notes.scrollIntoView({ behavior: 'smooth', block: 'center' });
        setTimeout(() => prog.hide(), 1200);
      } else { note('danger', s.error || _t('Kurulum başarısız oldu.')); prog.hide(); }
      lock(false); loadInstalled(); loadCheck();
    };
    try {
      const j = await post('add', { slug: h.slug, title: h.title, source });
      VuluProgress.watchJob(j.job_id, (s) => { prog.show(s); if (s.status !== 'running') finish(s); });
    } catch (e) { lock(false); fail(e); }
  }

  // ---------- güncellemeler ----------
  const updBox = $('upd-box'), updBtn = $('upd-check');
  async function checkUpdates() {
    if (busy) return;
    updBtn.disabled = true; updBox.replaceChildren(el('div', 'small text-body-secondary mb-2', _t('Denetleniyor… Mod dosyaları kaynaklarındaki sürümlerle karşılaştırılıyor.')));
    try {
      const r = await post('updates/check', {});
      updBox.replaceChildren();
      const info = _t('{n} dosya denetlendi', { n: r.checked }) + (r.unknown ? _t(", {n} tanesinin kaynağı bilinmiyor", { n: r.unknown }) : '') + '.';
      if (!r.items.length) { updBox.appendChild(el('div', 'alert alert-success py-2 small mb-3', _t('Hepsi güncel. ') + info)); return; }
      const box = el('div', 'card static mb-3'), cb = el('div', 'card-body');
      cb.appendChild(el('div', 'small mb-2', _t('{length} güncelleme var. {info}', { length: r.items.length, info })));
      if (fromPack) cb.appendChild(el('div', 'alert alert-warning py-2 small', _t('Bu sunucu bir paketten kuruldu. Modları tek tek güncellemek paketin düzenini bozabilir; genelde paketin kendisini güncellemek daha güvenlidir.')));
      const list = el('div', 'mb-2');
      r.items.forEach(it => {
        const lab = el('label', 'form-check d-flex flex-wrap align-items-center gap-2 mb-1');
        const c = el('input', 'form-check-input m-0'); c.type = 'checkbox'; c.value = it.file; c.checked = it.new_type === 'release' && !it.manual && !fromPack; c.disabled = it.manual;
        lab.append(c, el('span', '', it.title), el('span', 'small text-body-secondary', `${it.current} → ${it.new}`));
        if (it.new_type !== 'release') lab.appendChild(el('span', 'badge text-bg-warning', it.new_type));
        if (it.manual) lab.appendChild(link(it.page, _t('elle indir')));
        list.appendChild(lab);
      });
      const go = el('button', 'btn btn-sm btn-primary', _t('Seçilenleri güncelle')); go.type = 'button'; go.disabled = !stopped;
      go.addEventListener('click', () => applyUpdates([...list.querySelectorAll('input:checked')].map(x => x.value), go));
      cb.append(list, go, el('div', 'form-text', _t('Eski dosyalar saklanır; bir sorun olursa "Son güncellemeyi geri al" düğmesiyle dönebilirsin. Beta ve alfa sürümler seçili gelmez.')));
      box.appendChild(cb); updBox.appendChild(box);
    } catch (e) { updBox.replaceChildren(el('div', 'alert alert-danger py-2 small mb-3', String(e.message || e))); }
    finally { updBtn.disabled = false; }
  }
  async function applyUpdates(files, btn) {
    if (!files.length || busy) return;
    lock(true); btn.disabled = true; updBtn.disabled = true;
    try {
      const j = await post('updates/apply', { files });
      VuluProgress.watchJob(j.job_id, (s) => {
        prog.show(s);
        if (s.status === 'running') return;
        lock(false); updBtn.disabled = false;
        if (s.status === 'done') { note('success', (s.result && s.result.message) || _t('Güncellendi.')); VuluModal.changed(); updBox.replaceChildren(); }
        else { note('danger', s.error || _t('Güncelleme başarısız oldu.')); btn.disabled = false; }
        setTimeout(() => prog.hide(), 1200);
        loadInstalled(); loadCheck();
      });
    } catch (e) { lock(false); btn.disabled = false; updBtn.disabled = false; fail(e); }
  }
  updBtn.addEventListener('click', checkUpdates);
  $('upd-undo').addEventListener('click', async () => {
    if (!confirm(_t('Son mod güncellemesi geri alınsın mı? Modlar güncellemeden önceki sürümlerine döner.'))) return;
    try { const j = await post('updates/undo', {}); note('success', j.message); VuluModal.changed(); updBox.replaceChildren(); } catch (e) { fail(e); }
    loadInstalled(); loadCheck();
  });

  $('search-form').addEventListener('submit', () => search(true));
  more.addEventListener('click', () => search(false));
  loadInstalled().then(loadCheck);
  search(true);
})();
