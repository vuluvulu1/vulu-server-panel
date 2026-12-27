"""Roller ve izinler.

  Yönetici (admin)    : her şey.
  Operatör (operator) : gözlemcinin gördükleri + sunucuyu başlatma/durdurma, konsola komut, oyuncular, yedek alma.
  Gözlemci (viewer)   : durum, konsol çıktısı, oyuncular ve yedek listesi; hiçbir şeyi değiştiremez.

Yönetici dışındakiler yalnızca aşağıda adı geçen adreslere girebilir. Yeni eklenen bir adres listeye yazılmadıkça yalnızca
yöneticiye açıktır. Dosyalar, server.properties ve yedek indirme bilerek listede yok: RCON parolası ve oyuncu bilgileri içerirler.
İstenirse bir kullanıcı yalnızca belirli sunucuları görür (users.servers; boşsa hepsi).
"""
import json
import re

ROLES = {"admin": "Yönetici", "operator": "Operatör", "viewer": "Gözlemci"}
LEVEL = {"viewer": 1, "operator": 2, "admin": 3}
NEED = {"view": 1, "operate": 2, "admin": 3}

_I = r"/instances/\d+"
_RULES = [(level, method, re.compile(rx)) for level, method, rx in (
    (1, "GET", r"/|/backups|/settings|/api/health|/api/stats|/api/account"),
    (1, "GET", rf"{_I}(/players|/backups)?"),
    (1, "GET", rf"/api{_I}/(stats|icon|playit|players/list|backups/list)"),
    (1, "WS", rf"/ws{_I}/console"),                      # komut göndermek ayrıca denetlenir
    (1, "POST", r"/api/account/(password|logout-others)|/logout"),
    (2, "POST", rf"/api{_I}/(start|stop|restart|kill|players/action|backups/create)"),
    (2, "WS", r"/ws/jobs/[0-9a-f]{12}"),
)]
_INSTANCE = re.compile(r"/(?:api/|ws/)?instances/(\d+)(?:/|$)")


def servers(user: dict) -> set[int] | None:
    """Kullanıcının görebildiği sunucular (None: hepsi)."""
    if user["role"] == "admin" or user.get("servers") is None:
        return None
    try:
        return {int(x) for x in json.loads(user["servers"])}
    except (ValueError, TypeError):
        return set()


def visible(user: dict | None, iid: int) -> bool:
    if not user:
        return False
    s = servers(user)
    return s is None or iid in s


def can(user: dict | None, need: str) -> bool:
    return bool(user) and LEVEL.get(user["role"], 0) >= NEED[need]


def allowed(user: dict, method: str, path: str) -> bool:
    if user["role"] == "admin":
        return True
    level = LEVEL.get(user["role"], 0)
    method = "GET" if method == "HEAD" else method
    if not any(level >= lv and method == m and rx.fullmatch(path) for lv, m, rx in _RULES):
        return False
    m = _INSTANCE.match(path)
    return not m or visible(user, int(m[1]))


def current(request) -> dict | None:
    return request.scope.get("state", {}).get("user")
