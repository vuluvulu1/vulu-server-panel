(function () {
  const results = document.getElementById('results'), more = document.getElementById('more-btn'), notes = document.getElementById('notes');
  if (!results) return;
  const tabs = document.getElementById('pack-sources'), cfLink = document.getElementById('cf-link');
  const LOADERS = { fabric: 'Fabric', forge: 'Forge', neoforge: 'NeoForge' };
  let source = tabs.dataset.source, offset = 0, total = 0, query = '', run = 0;
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

  function card(h) {
    const col = el('div', 'col-md-6 col-xl-4'), c = el('div', 'card static h-100'), b = el('div', 'card-body d-flex gap-3');
    const im = el(h.icon ? 'img' : 'div', 'mod-icon pack-thumb');
    if (h.icon) { im.src = h.icon; im.alt = ''; im.referrerPolicy = 'no-referrer'; im.loading = 'lazy'; }
    const mid = el('div', 'flex-grow-1 min-w-0 d-flex flex-column');
    const title = el('h3', 'h6 mb-1'), link = el('a', 'text-reset text-decoration-none', h.title);
    link.href = h.url; link.target = '_blank'; link.rel = 'noopener noreferrer'; link.title = _t('Paketin sayfasını aç');
    title.appendChild(link);
    mid.append(title, el('p', 'small text-body-secondary mb-1 mod-desc', h.description),
      el('div', 'small text-body-secondary', _t('{author} · {n} indirme', { author: h.author, n: h.downloads.toLocaleString(VULU_LANG) })));
    const foot = el('div', 'd-flex flex-wrap gap-1 align-items-center mt-auto pt-2');
    if (h.mc) foot.appendChild(el('span', 'badge text-bg-secondary', _t('MC ') + h.mc));
    h.loaders.forEach(l => foot.appendChild(el('span', 'badge text-bg-secondary', LOADERS[l] || l)));
    const a = el('a', 'btn btn-sm btn-primary ms-auto', _t('Sunucu oluştur'));
    a.href = '/instances/new?pack=' + encodeURIComponent(source + ':' + h.slug);
    a.dataset.modal = _t('Yeni sunucu · ') + h.title; a.dataset.modalSize = 'md';
    foot.appendChild(a); mid.appendChild(foot);
    b.append(im, mid); c.appendChild(b); col.appendChild(c);
    return col;
  }

  async function search(reset) {
    const my = ++run;
    if (reset) { offset = 0; results.replaceChildren(el('p', 'text-body-secondary small', _t('Aranıyor…'))); query = document.getElementById('search-q').value.trim(); }
    more.classList.add('d-none'); notes.replaceChildren();
    const locked = source === 'curseforge' && !cfLink.dataset.linked;
    cfLink.classList.toggle('d-none', !locked);
    if (locked) { results.replaceChildren(); return; }
    try {
      const r = await fetch(`/api/modpacks/search?source=${source}&q=${encodeURIComponent(query)}&offset=${offset}`);
      const j = await r.json().catch(() => ({}));
      if (my !== run) return;                                   // bu arada başka arama başladı
      if (!r.ok) throw new Error(j.detail || (_t('Hata ') + r.status));
      if (reset) results.replaceChildren();
      total = j.total; offset = j.next;
      j.hits.forEach(h => results.appendChild(card(h)));
      if (!results.children.length && offset >= total) results.appendChild(el('p', 'text-body-secondary', _t('Sonuç yok.')));
      if (offset < total) more.classList.remove('d-none');
    } catch (e) {
      if (my !== run) return;
      if (reset) results.replaceChildren();
      notes.appendChild(el('div', 'alert alert-danger py-2 small', String(e.message || e)));
    }
  }
  tabs.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-source]');
    if (!b || b.dataset.source === source) return;
    source = b.dataset.source;
    tabs.querySelectorAll('button').forEach(x => { x.classList.toggle('active', x === b); x.setAttribute('aria-selected', x === b ? 'true' : 'false'); });
    const u = new URL(location.href); u.searchParams.set('source', source); history.replaceState(null, '', u);
    search(true);
  });
  document.getElementById('search-form').addEventListener('submit', () => search(true));
  more.addEventListener('click', () => search(false));
  search(true);
})();
