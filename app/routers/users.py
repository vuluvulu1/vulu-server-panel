"""Kullanıcı yönetimi (yalnızca yönetici). Her değişiklik, isteği yapanın parolasıyla onaylanır: açık kalmış ya da çalınmış
bir oturumla kalıcı bir hesap açılamasın."""
import json
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import auth
from ..db import get_conn
from ..i18n import _t
from ..permissions import ROLES, current

router = APIRouter()


def _confirm(request: Request, password: str) -> dict:
    u = current(request)
    ip = auth.client_ip(request.scope)
    if auth.limiter.wait("pw:" + ip) > 0:
        raise HTTPException(429, _t("Çok fazla hatalı deneme, biraz bekle."))
    if not auth.authenticate(u["username"], password):
        auth.limiter.fail("pw:" + ip)
        raise HTTPException(400, _t("Kendi parolanı doğru gir."))
    auth.limiter.ok("pw:" + ip)
    return u


def _servers(role: str, ids: list[int] | None) -> str | None:
    if role == "admin" or ids is None:
        return None
    with get_conn() as c:
        known = {r["id"] for r in c.execute("SELECT id FROM instances")}
    return json.dumps(sorted(set(ids) & known))


def _role(role: str) -> str:
    if role not in ROLES:
        raise HTTPException(400, _t("Geçersiz rol."))
    return role


@router.get("/api/users")
async def list_users(request: Request):
    me = current(request)
    with get_conn() as c:
        rows = c.execute("SELECT u.id, u.username, u.role, u.servers, u.created_at, MAX(s.last_seen) AS last_seen FROM users u "
                         "LEFT JOIN sessions s ON s.user_id = u.id GROUP BY u.id ORDER BY u.id").fetchall()
        inst = [dict(r) for r in c.execute("SELECT id, name FROM instances ORDER BY id")]
    return {"users": [{**dict(r), "servers": json.loads(r["servers"]) if r["servers"] else None, "me": r["id"] == me["id"]} for r in rows],
            "roles": {k: _t(v) for k, v in ROLES.items()}, "instances": inst}


class CreateBody(BaseModel):
    username: str = Field(max_length=32)
    password: str = Field(max_length=256)
    role: str = Field(max_length=20)
    servers: list[int] | None = Field(None, max_length=500)
    confirm: str = Field("", max_length=256)


@router.post("/api/users/create")
async def create(request: Request, b: CreateBody):
    name, role = b.username.strip(), _role(b.role)
    if not auth.USERNAME_RE.match(name):
        raise HTTPException(400, _t("Kullanıcı adı 3-32 karakter olmalı (harf, rakam, . _ -)."))
    if p := auth.password_problem(b.password, name):
        raise HTTPException(400, p)
    _confirm(request, b.confirm)
    try:
        auth.create_user(name, b.password, role, _servers(role, b.servers))
    except sqlite3.IntegrityError:
        raise HTTPException(400, _t("Bu kullanıcı adı zaten var."))
    return {"message": _t("{name} eklendi.", name=name)}


class UpdateBody(BaseModel):
    id: int
    role: str = Field(max_length=20)
    servers: list[int] | None = Field(None, max_length=500)
    password: str = Field("", max_length=256)
    confirm: str = Field("", max_length=256)


@router.post("/api/users/update")
async def update(request: Request, b: UpdateBody):
    role = _role(b.role)
    me = _confirm(request, b.confirm)
    if b.id == me["id"]:
        raise HTTPException(400, _t("Kendi rolünü değiştiremezsin; parolanı Hesap bölümünden değiştir."))
    with get_conn() as c:
        row = c.execute("SELECT username FROM users WHERE id = ?", (b.id,)).fetchone()
        if not row:
            raise HTTPException(404, _t("Kullanıcı bulunamadı."))
        if b.password and (p := auth.password_problem(b.password, row["username"])):
            raise HTTPException(400, p)
        c.execute("UPDATE users SET role = ?, servers = ? WHERE id = ?", (role, _servers(role, b.servers), b.id))
    if b.password:                                    # parola sıfırlandı: açık oturumları kapanır
        auth.set_password(b.id, b.password)
        auth.delete_other_sessions(b.id, None)
    return {"message": _t("{name} güncellendi.", name=row["username"])}


class DeleteBody(BaseModel):
    id: int
    confirm: str = Field("", max_length=256)


@router.post("/api/users/delete")
async def delete(request: Request, b: DeleteBody):
    me = _confirm(request, b.confirm)
    if b.id == me["id"]:
        raise HTTPException(400, _t("Kendi hesabını silemezsin."))
    with get_conn() as c:
        if not c.execute("DELETE FROM users WHERE id = ?", (b.id,)).rowcount:
            raise HTTPException(404, _t("Kullanıcı bulunamadı."))
    return {"message": _t("Kullanıcı silindi.")}
