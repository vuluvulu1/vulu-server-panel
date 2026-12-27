"""Roller: adres adres kimin neye girebildiği, kullanıcı yönetimi, sunucu kısıtlaması."""
import json
import re

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import make_instance
from app import auth, permissions
from app.db import get_conn
from app.main import app

PW = "deneme-parola-1"


def login(role, servers=None):
    name = f"u{auth.secrets.token_hex(4)}"
    uid = auth.create_user(name, PW, role, None if servers is None else json.dumps(servers))
    c = TestClient(app, base_url="http://127.0.0.1", headers={"origin": "http://127.0.0.1"})      # lifespan çalıştırılmaz
    c.cookies.set(auth.COOKIE, auth.create_session(uid, False, "1.2.3.4", "test"))
    c.uid, c.name = uid, name
    return c


OPERATOR = {("POST", f"/api/instances/{{iid}}/{a}") for a in ("players/action", "backups/create")} | {("POST", "/api/instances/{iid}/{action}")}
VIEWER = {("GET", p) for p in ("/", "/backups", "/settings", "/api/health", "/api/stats", "/api/account", "/instances/{iid}", "/instances/{iid}/players", "/instances/{iid}/backups",
          "/api/instances/{iid}/stats", "/api/instances/{iid}/icon", "/api/instances/{iid}/playit", "/api/instances/{iid}/players/list", "/api/instances/{iid}/backups/list")} | {
          ("POST", p) for p in ("/api/account/password", "/api/account/logout-others", "/logout")}


def test_every_route_is_covered():
    """Yeni bir adres eklenince yönetici dışındakilere kendiliğinden açılmasın."""
    seen = {"viewer": set(), "operator": set()}
    paths = app.openapi()["paths"]
    assert len(paths) > 100
    for route, methods in paths.items():
        for m in methods:
            if route in auth.PUBLIC_PATHS:
                continue
            path = re.sub(r"\{[^}]+\}", lambda x: "start" if x[0] == "{action}" else "7", route)
            for role in seen:
                if permissions.allowed({"role": role, "servers": None}, m.upper(), path):
                    seen[role].add((m.upper(), route))
    assert seen["viewer"] == VIEWER
    assert seen["operator"] == VIEWER | OPERATOR


def test_tricky_paths():
    op = {"role": "operator", "servers": None}
    for m, p in (("GET", "/api/instances/1/files/list"), ("GET", "/instances/1/files"), ("GET", "/api/instances/1/backups/download"), ("POST", "/api/instances/1/destroy"),
                 ("GET", "//api/users"), ("GET", "/api/instances/1/stats/../files/list"), ("POST", "/api/instances/1/start/"), ("GET", "/instances/1/players\n"), ("DELETE", "/instances/1")):
        assert not permissions.allowed(op, m, p), (m, p)
    assert not permissions.allowed({"role": "bilinmeyen", "servers": None}, "GET", "/")
    assert not permissions.allowed({"role": "viewer", "servers": "bozuk"}, "GET", "/instances/1")


def test_server_restriction():
    a, b = make_instance(), make_instance()
    c = login("operator", [a["id"]])
    assert a["name"] in (home := c.get("/").text) and b["name"] not in home
    assert set(c.get("/api/stats").json()) == {str(a["id"])}
    assert b["name"] not in c.get("/backups").text
    assert c.get(f"/instances/{a['id']}").status_code == 200
    assert c.get(f"/instances/{b['id']}").status_code == 403
    assert c.post(f"/api/instances/{b['id']}/start").status_code == 403
    with pytest.raises(WebSocketDisconnect, check=lambda e: e.code == 4403):
        with c.websocket_connect(f"ws://127.0.0.1/ws/instances/{b['id']}/console"):
            pass


def test_pages_per_role():
    a = make_instance()
    for role in ("admin", "operator", "viewer"):
        c = login(role)
        for p in ("/", "/backups", "/settings", f"/instances/{a['id']}", f"/instances/{a['id']}/players", f"/instances/{a['id']}/backups"):
            assert c.get(p).status_code == 200, (role, p)
        s = c.get("/settings").text
        assert ("users-card" in s) == ("ps-form" in s) == (role == "admin")
        assert ('href="/vulupacks"' in c.get("/").text) == (role == "admin")
        assert c.get(f"/instances/{a['id']}/files").status_code == (200 if role == "admin" else 403)


def test_viewer_cannot_send_commands():
    a = make_instance()
    for role, text in (("viewer", "yetkin yok"), ("operator", "çalışmıyor")):
        with login(role).websocket_connect(f"ws://127.0.0.1/ws/instances/{a['id']}/console") as ws:
            assert ws.receive_json()["type"] == "history"
            ws.send_json({"cmd": "op ben"})
            assert text in ws.receive_json()["message"]


def test_manage_users():
    a, admin = make_instance(), login("admin")
    name = f"yeni{admin.uid}"
    new = {"username": name, "password": PW + "x", "role": "viewer", "servers": [a["id"], 99999], "confirm": "yanlış"}
    assert admin.post("/api/users/create", json=new).status_code == 400          # parola onayı şart
    new["confirm"] = PW
    assert admin.post("/api/users/create", json=new).status_code == 200
    assert admin.post("/api/users/create", json={**new, "username": name.upper()}).status_code == 400
    assert admin.post("/api/users/create", json={**new, "username": "baska1", "role": "root"}).status_code == 400
    assert admin.post("/api/users/create", json={**new, "username": "baska2", "password": "kisa"}).status_code == 400
    u = next(x for x in admin.get("/api/users").json()["users"] if x["username"] == name)
    assert (u["role"], u["servers"]) == ("viewer", [a["id"]])
    tok = auth.create_session(u["id"], False, "", "")
    assert auth.session_user(tok)["role"] == "viewer"
    assert admin.post("/api/users/update", json={"id": u["id"], "role": "operator", "servers": None, "confirm": PW}).status_code == 200
    assert auth.session_user(tok)["role"] == "operator"                          # hemen geçerli
    assert admin.post("/api/users/update", json={"id": u["id"], "role": "operator", "password": "yepyeni-parola", "confirm": PW}).status_code == 200
    assert auth.session_user(tok) is None and auth.authenticate(name, "yepyeni-parola")
    for path, extra in (("update", {"role": "viewer"}), ("delete", {})):         # yönetici kendini düşüremez, silemez
        assert admin.post(f"/api/users/{path}", json={"id": admin.uid, "confirm": PW, **extra}).status_code == 400
    assert admin.post("/api/users/delete", json={"id": u["id"], "confirm": PW}).status_code == 200
    assert not auth.authenticate(name, "yepyeni-parola")
    assert login("operator").get("/api/users").status_code == 403


def test_old_database_gets_column():
    from app.db import _migrate
    with get_conn() as c:
        c.execute("ALTER TABLE users DROP COLUMN servers")
        _migrate(c)
        assert "servers" in {r["name"] for r in c.execute("PRAGMA table_info(users)")}
