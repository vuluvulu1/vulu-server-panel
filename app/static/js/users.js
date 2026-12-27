/* Ayarlar → Kullanıcılar: hesap ekleme, rol ve sunucu seçimi, parola sıfırlama, silme. */
(function () {
  const card = document.getElementById('users-card');
  if (!card) return;
  const $ = (k) => document.getElementById(k);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const HELP = {
    admin: _t('Yönetici her şeyi yapabilir: sunucu ekler ve siler, dosyaları, modları, panel ayarlarını ve kullanıcıları yönetir.'),
    operator: _t('Operatör sunucuyu başlatıp durdurur, konsola komut yazar, oyuncuları yönetir ve yedek alır. Dosyalara, modlara ve ayarlara giremez.'),
    viewer: _t('İzleyici yalnızca bakar: durum, konsol çıktısı, oyuncular ve yedek listesi.'),
  };
  let data = null, editing = null;

  async function api(path, body) {
    const r = await fetch('/api/users' + path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : undefined);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : (_t('Hata ') + r.status));
    return j;
  }
  const fail = (e) => VuluModal.toast(String(e.message || e), 'danger');

  function row(u) {
    const tr = el('tr'), name = el('td', '', u.username), act = el('td', 'text-end text-nowrap');
    if (u.me) name.appendChild(el('span', 'badge text-bg-secondary ms-2', _t('sen')));
    const names = u.servers === null ? _t('hepsi') : (u.servers.map(i => (data.instances.find(x => x.id === i) || {}).name).filter(Boolean).join(', ') || _t('hiçbiri'));
    tr.append(name, el('td', '', data.roles[u.role] || u.role), el('td', 'small text-body-secondary', names), act);
    if (!u.me) {
      const e = el('button', 'btn btn-sm btn-outline-secondary'); e.type = 'button'; e.title = _t('Düzenle'); e.appendChild(el('i', 'bi bi-pencil'));
      e.addEventListener('click', () => open(u));
      const d = el('button', 'btn btn-sm btn-outline-danger ms-1'); d.type = 'button'; d.title = _t('Sil'); d.appendChild(el('i', 'bi bi-trash'));
      d.addEventListener('click', () => open(u, true));
      act.append(e, d);
    }
    return tr;
  }
  async function load() {
    try {
      data = await api('');
      $('us-body').replaceChildren(...data.users.map(row));
    } catch (e) { fail(e); }
  }

  function sync() {
    const role = $('us-role').value, del = editing && editing.del;
    $('us-role-help').textContent = del ? '' : HELP[role] || '';
    $('us-servers').classList.toggle('d-none', del || role === 'admin' || !data.instances.length);
    $('us-list').classList.toggle('d-none', $('us-all').checked);
  }
  function open(u, del) {
    editing = u ? { ...u, del: !!del } : null;
    $('us-form').reset();
    $('us-title').textContent = !u ? _t('Yeni kullanıcı') : del ? _t('{name} silinsin mi? Açık oturumları da kapanır.', { name: u.username }) : u.username;
    $('us-name-col').classList.toggle('d-none', !!u);
    $('us-pw').parentElement.classList.toggle('d-none', !!del);
    $('us-role').parentElement.classList.toggle('d-none', !!del);
    $('us-pw-label').textContent = u ? _t('Yeni parola (boşsa değişmez)') : _t('Parola (en az 10)');
    $('us-role').replaceChildren(...Object.entries(data.roles).map(([k, v]) => new Option(v, k)));
    $('us-role').value = u ? u.role : 'operator';
    $('us-all').checked = !u || u.servers === null;
    $('us-list').replaceChildren(...data.instances.map(i => {
      const l = el('label', 'form-check small'), c = el('input', 'form-check-input'); c.type = 'checkbox'; c.value = i.id;
      c.checked = !!u && Array.isArray(u.servers) && u.servers.includes(i.id);
      l.append(c, document.createTextNode(i.name)); return l;
    }));
    $('us-save').textContent = !u ? _t('Ekle') : del ? _t('Sil') : _t('Kaydet');
    $('us-save').className = 'btn btn-sm ' + (del ? 'btn-outline-danger' : 'btn-primary');
    $('us-form').classList.remove('d-none');
    sync();
    (u ? $('us-confirm') : $('us-name')).focus();
  }
  $('us-new').addEventListener('click', () => { if (data) open(null); });
  $('us-cancel').addEventListener('click', () => $('us-form').classList.add('d-none'));
  $('us-role').addEventListener('change', sync);
  $('us-all').addEventListener('change', sync);
  $('us-form').addEventListener('submit', async () => {
    const confirm = $('us-confirm').value;
    const body = { role: $('us-role').value, password: $('us-pw').value, confirm,
                   servers: $('us-all').checked ? null : [...$('us-list').querySelectorAll('input:checked')].map(c => Number(c.value)) };
    $('us-save').disabled = true;
    try {
      const j = !editing ? await api('/create', { ...body, username: $('us-name').value.trim() })
        : editing.del ? await api('/delete', { id: editing.id, confirm }) : await api('/update', { ...body, id: editing.id });
      VuluModal.toast(j.message, 'success');
      $('us-form').classList.add('d-none');
      load();
    } catch (e) { fail(e); }
    finally { $('us-save').disabled = false; }
  });
  load();
})();
