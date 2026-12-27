"""Güvenlik katmanı: tarayıcı kaynaklı saldırılara karşı koruma + girdi doğrulayıcıları.

Neden gerekli? Panel yalnızca 127.0.0.1'de dinlese bile, kullanıcının tarayıcısında açık
herhangi bir kötü niyetli web sitesi http://127.0.0.1:8000'e istek atabilir (cross-site POST,
WebSocket, DNS rebinding). Panel bilgisayarda süreç başlatıp dosya yazdığı için bu, uzaktan
kod çalıştırmaya kadar gidebilir. Bu middleware bunların hepsini keser.
"""
import ipaddress
import os
import re
import shlex
from pathlib import Path
from urllib.parse import urlparse

from starlette.datastructures import MutableHeaders
from starlette.responses import PlainTextResponse

from .config import ALLOWED_HOSTS_EXTRA, HOST
from .i18n import _t

BASE_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
# Panel yerel ağa açıksa (PANEL_HOST=0.0.0.0 gibi), özel ağ IP'leriyle de girilebilir (192.168.x.x, 10.x.x.x ...).
LAN_MODE = HOST not in ("127.0.0.1", "localhost", "::1")


def _private_ip(hostname: str) -> bool:
    try:
        ip = ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

SECURITY_HEADERS = {
    "X-Frame-Options": "SAMEORIGIN",                       # clickjacking: yalnızca panelin kendisi çerçeveleyebilir (açılır pencereler)
    "Content-Security-Policy": "frame-ancestors 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def _hostname(hostport: str) -> str:
    hostport = hostport.strip().lower()
    return hostport.split("]")[0] + "]" if hostport.startswith("[") else hostport.split(":")[0]


class LocalGuardMiddleware:
    """1) Host başlığı beklenen adreslerden biri olmalı (DNS rebinding'i engeller).
    2) Durum değiştiren istekler (POST/PUT/DELETE...) ve WebSocket'ler başka bir siteden gelemez
       (Origin ve Sec-Fetch-Site kontrolü). Origin göndermeyen tarayıcı dışı istemciler (curl) geçer.
    3) Güvenlik başlıklarını ekler."""

    def __init__(self, app) -> None:
        self.app = app
        self.allowed = BASE_HOSTS | set(ALLOWED_HOSTS_EXTRA)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        h = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host = h.get("host", "")
        changes_state = scope["type"] == "websocket" or scope.get("method", "GET") not in SAFE_METHODS

        hn = _hostname(host)
        bad = hn not in self.allowed and not (LAN_MODE and _private_ip(hn))
        if not bad and changes_state:
            origin, sfs = h.get("origin"), h.get("sec-fetch-site")
            if origin == "null":
                # Bazı tarayıcılar same-origin form POST'unda "null" yollar. Yalnızca tarayıcının koyduğu
                # (sahtelenemeyen) Sec-Fetch-Site açıkça same-origin ise kabul et.
                bad = sfs != "same-origin"
            elif origin is not None and urlparse(origin).netloc.lower() != host.lower():
                bad = True                                  # başka site
            if sfs not in (None, "same-origin", "none"):
                bad = True
        if bad:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await PlainTextResponse(_t("Bu adresten erişime izin yok. Paneli bir alan adıyla açıyorsan adı Ayarlar > Panel ayarları > Gelişmiş bölümüne ekle."), status_code=403)(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for k, v in SECURITY_HEADERS.items():
                    headers[k] = v
            await send(message)

        await self.app(scope, receive, send_with_headers)


# ---------------- girdi doğrulayıcıları ----------------
_JVM_TOKEN = re.compile(r"^-(X|D)[A-Za-z0-9_.:+=,/-]*$")
_JVM_FORBIDDEN = (
    "onerror", "onoutofmemory", "javaagent", "agentlib", "agentpath", "jdwp", "vmoptionsfile",
    "-xx:flags", "-xrun", "-xbootclasspath", "system.class.loader", "library.path", "jdk.attach",
)


def validate_jvm_args(raw: str) -> str | None:
    """Hata mesajı döndürür, geçerliyse None. Yalnızca -X/-D ile başlayan güvenli bayraklara izin verir;
    JVM'in komut çalıştırabilen seçenekleri (-XX:OnError, -javaagent ...) ve kabuk karakterleri yasak."""
    if not raw.strip():
        return None
    try:
        tokens = shlex.split(raw)
    except ValueError:
        return _t("Ek JVM argümanları okunamadı (tırnak hatası).")
    for t in tokens:
        if not _JVM_TOKEN.match(t):
            return (_t('JVM argümanı kabul edilmedi: {v0!r}. Yalnızca -X / -D ile başlayan ve harf, rakam ve . : + = , / - karakterleri içeren bayraklara izin var.', v0=t[:40]))
        if any(f in t.lower() for f in _JVM_FORBIDDEN):
            return _t('Güvenlik nedeniyle bu JVM argümanına izin verilmiyor: {v0!r}', v0=t[:40])
    return None


def validate_java_path(p: str) -> str | None:
    """Özel Java yolu: PATH'teki 'java' ya da bir java/java.exe dosyasına tam yol olmalı
    (panelin rastgele bir programı çalıştırmasını engeller)."""
    p = p.strip()
    if p in ("java", "java.exe"):
        return None
    if not p or len(p) > 260:
        return _t("Java yolu boş olamaz.")
    if os.path.basename(p.replace("\\", "/")).lower() not in ("java", "java.exe"):
        return _t("Java yolu bir 'java' ya da 'java.exe' dosyasına işaret etmeli.")
    if not os.path.isabs(p):
        return _t("Tam yol ver (örn. C:\\Program Files\\Java\\jdk-21\\bin\\java.exe) ya da sadece 'java' yaz.")
    if not Path(p).is_file():
        return _t('Java dosyası bulunamadı: {p}', p=p)
    return None
