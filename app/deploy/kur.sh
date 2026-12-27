#!/usr/bin/env bash
# ============================================================
#  vulu panel: Linux sunucusunda (VDS) kalıcı kurulum
#
#    sudo bash app/deploy/kur.sh                       panel arka planda çalışır, bilgisayar açılınca kendiliğinden başlar
#    sudo bash app/deploy/kur.sh panel.alanadin.com    ek olarak Caddy ile HTTPS (alan adı bu sunucuya yönlenmiş olmalı)
#
#  Yeniden çalıştırmak güvenlidir. Kaldırmak için:
#    sudo systemctl disable --now vulu-panel && sudo rm /etc/systemd/system/vulu-panel.service
# ============================================================
set -euo pipefail

DIR="$(cd "$(dirname "$0")/../.." && pwd)"
DOMAIN="${1:-}"
UNIT=/etc/systemd/system/vulu-panel.service
say() { printf '\n[vulu] %s\n' "$*"; }
die() { printf '\n[vulu] HATA: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "Yönetici yetkisi gerekiyor: sudo bash app/deploy/kur.sh"
command -v systemctl >/dev/null || die "Bu sistemde systemd yok."
[ -f "$DIR/run.py" ] || die "Panel dosyaları bulunamadı ($DIR)."
[[ "$DIR" =~ ^[A-Za-z0-9_./-]+$ ]] || die "Panel klasörünün yolunda boşluk ya da özel karakter olmamalı: $DIR"
if [ -n "$DOMAIN" ]; then
    [[ "$DOMAIN" =~ ^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$ ]] || die "Alan adı geçersiz (örn. panel.alanadin.com): $DOMAIN"
fi

# Panel, klasörün sahibiyle çalışır; sahibi root ise ayrı bir kullanıcı açılır (Minecraft sunucusu root olarak çalışmasın)
OWNER="$(stat -c %U "$DIR")"
if [ "$OWNER" = root ] || [ "$OWNER" = UNKNOWN ]; then
    OWNER=vulu-panel
    id "$OWNER" >/dev/null 2>&1 || useradd --system --home-dir "$DIR" --shell /usr/sbin/nologin "$OWNER"
    chown -R "$OWNER": "$DIR"
    say "Panel '$OWNER' kullanıcısıyla çalışacak."
fi
cd "$DIR"                       # komutun yazıldığı klasörü (/root) bu kullanıcı okuyamayabilir
as_owner() { runuser -u "$OWNER" -- "$@"; }

# ---------- Python ve paketler ----------
PY=""
for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then PY="$(command -v "$c")"; break; fi
done
[ -n "$PY" ] || die "Python 3.11 ya da daha yenisi gerekli."
if [ ! -x "$DIR/.venv/bin/python" ]; then
    say "Sanal ortam oluşturuluyor…"
    as_owner "$PY" -m venv "$DIR/.venv" || die "Sanal ortam oluşturulamadı. Debian/Ubuntu: apt install python3-venv"
fi
say "Paketler denetleniyor…"
as_owner "$DIR/.venv/bin/python" -m pip install --disable-pip-version-check --no-input -q -r "$DIR/requirements.txt"

# ---------- HTTPS ayarı: panel yalnızca bu makineden dinler, dışarıya Caddy açılır ----------
if [ -n "$DOMAIN" ]; then
    as_owner "$DIR/.venv/bin/python" - "$DIR" "$DOMAIN" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from app import panel_settings as ps
from app.config import DATA_DIR
s = ps.load(DATA_DIR)
s["host"] = "127.0.0.1"
s["allowed_hosts"] = sorted({*s.get("allowed_hosts", []), sys.argv[2]})
ps.save(DATA_DIR, s)
PY
fi
PORT="$(as_owner "$DIR/.venv/bin/python" -c 'import sys; sys.path.insert(0, sys.argv[1]); from app.config import PORT; print(PORT)' "$DIR")"

# ---------- systemd ----------
[ -f "$UNIT" ] && cp "$UNIT" "$UNIT.eski"
sed -e "s|@DIR@|$DIR|g" -e "s|@USER@|$OWNER|g" "$DIR/app/deploy/vulu-panel.service" > "$UNIT"
systemctl daemon-reload
systemctl enable -q vulu-panel
systemctl restart vulu-panel
say "Panel çalışıyor. Durum: systemctl status vulu-panel   Çıktı: journalctl -u vulu-panel -f"

# ---------- Caddy ----------
if [ -n "$DOMAIN" ]; then
    if ! command -v caddy >/dev/null; then
        say "Caddy kuruluyor…"
        if command -v apt-get >/dev/null; then apt-get update -q && apt-get install -y -q caddy || true
        elif command -v dnf >/dev/null; then dnf install -y -q caddy || true; fi
    fi
    command -v caddy >/dev/null || die "Caddy kurulamadı. https://caddyserver.com/docs/install adresinden kurup bu komutu yeniden çalıştır."
    mkdir -p /etc/caddy/conf.d
    sed -e "s|@DOMAIN@|$DOMAIN|g" -e "s|@PORT@|$PORT|g" "$DIR/app/deploy/Caddyfile" > /etc/caddy/conf.d/vulu-panel.caddy
    touch /etc/caddy/Caddyfile
    grep -qF 'import /etc/caddy/conf.d/*.caddy' /etc/caddy/Caddyfile || { cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.eski; printf '\nimport /etc/caddy/conf.d/*.caddy\n' >> /etc/caddy/Caddyfile; }
    caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile >/dev/null 2>&1 || die "Caddy ayarı geçersiz: caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile"
    systemctl enable -q caddy
    systemctl reload-or-restart caddy
    say "Adres: https://$DOMAIN  (80 ve 443 portları açık, alan adı bu sunucuya yönlenmiş olmalı)"
fi
CODE="$DIR/data/setup-code.txt"
for _ in 1 2 3 4 5 6 7 8 9 10; do [ -f "$CODE" ] && break; sleep 0.5; done
if [ -f "$CODE" ]; then say "İlk kurulum kodu: $(cat "$CODE")"; fi
