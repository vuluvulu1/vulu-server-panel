"""vulu hesabı bağlantısı: vulu Packs ve CurseForge istekleri buradan geçer.

Panel bir vulu hesabına bir kez bağlanır: kullanıcı adı ve şifreyle giriş yapılır, vulu-api'den yalnızca paketleri ve
CurseForge kataloğunu okuyabilen bir panel token'ı (vpt_…) alınır ve data/vulu-account.json'a yazılır. Şifre saklanmaz.
"""
from __future__ import annotations

import json
import os
import socket
import time

import httpx

from ..config import DATA_DIR, VULU_API
from ..i18n import _t
from . import http
from .packcore import PackError

ACCOUNT_FILE = DATA_DIR / "vulu-account.json"


class VuluError(PackError):
    def __init__(self, msg: str, status: int = 0) -> None:
        super().__init__(msg)
        self.status = status


def account() -> dict | None:
    try:
        a = json.loads(ACCOUNT_FILE.read_text(encoding="utf-8"))
        return a if isinstance(a.get("token"), str) and a["token"].startswith("vpt_") else None
    except (OSError, ValueError, AttributeError):
        return None


def auth_headers() -> dict:
    acc = account()
    return {"Authorization": f"Bearer {acc['token']}"} if acc else {}


def _error(r: httpx.Response, fallback: str) -> VuluError:
    try:
        msg = r.json().get("error")
    except (ValueError, AttributeError):
        msg = None
    return VuluError(str(msg)[:300] if msg else fallback, r.status_code)


def _unreachable() -> VuluError:
    return VuluError(_t("vulu hesap sunucusuna ulaşılamadı. Biraz sonra tekrar dene."))


async def link(username: str, password: str) -> dict:
    try:
        async with http.new_client() as c:
            r = await c.post(f"{VULU_API}/auth/login", json={"username": username, "password": password})
            if r.status_code != 200:
                raise _error(r, _t("Giriş yapılamadı."))
            jwt = r.json().get("token")
            r = await c.post(f"{VULU_API}/users/me/panel-token", json={"label": f"vulu panel · {socket.gethostname()[:30]}"},
                             headers={"Authorization": f"Bearer {jwt}"})
            if r.status_code != 200:
                raise _error(r, _t("Panel bağlantısı oluşturulamadı."))
            data = r.json()
    except (httpx.HTTPError, ValueError):
        raise _unreachable()
    token, user = str(data.get("token") or ""), str(data.get("username") or username)
    if not token.startswith("vpt_"):
        raise VuluError(_t("vulu hesap sunucusundan beklenmeyen yanıt geldi."))
    ACCOUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(ACCOUNT_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)          # token yalnızca panelin kullanıcısına açık
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"username": user, "token": token, "linked_at": time.strftime("%Y-%m-%d %H:%M")}, f)
    return {"username": user}


async def unlink() -> None:
    if account():
        try:
            async with http.new_client() as c:
                await c.delete(f"{VULU_API}/users/me/panel-token", headers=auth_headers(), timeout=20)
        except httpx.HTTPError:
            pass                                                  # bağlantı yine de bu panelden kaldırılır
    ACCOUNT_FILE.unlink(missing_ok=True)


async def request(method: str, path: str, *, params: dict | None = None, body: dict | None = None, drop_on_401: bool = True):
    """vulu-api'ye panel token'ıyla istek. Hata VuluError (status alanıyla)."""
    if not account():
        raise VuluError(_t("Panel bir vulu hesabına bağlı değil."), 401)
    try:
        async with http.new_client() as c:
            r = await c.request(method, f"{VULU_API}{path}", params=params, json=body, headers=auth_headers())
    except httpx.HTTPError:
        raise _unreachable()
    if r.status_code == 401:
        if drop_on_401:
            ACCOUNT_FILE.unlink(missing_ok=True)
        raise _error(r, _t("Panel bağlantısı geçersiz; vulu hesabını yeniden bağla."))
    if r.status_code != 200:
        raise _error(r, _t("vulu hesap sunucusu hata verdi (HTTP {s}).", s=r.status_code))
    try:
        return r.json()
    except ValueError:
        raise VuluError(_t("vulu hesap sunucusundan beklenmeyen yanıt geldi."))
