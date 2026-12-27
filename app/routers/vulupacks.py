"""vulu Packs: panelin vulu hesabına bağlanması ve paket listesi. (Kurulu paketin güncellenmesi: routers/packs.py)"""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..config import VULU_API
from ..db import get_conn
from ..i18n import _t
from ..services import vuluapi
from ..services.container import vulupacks
from ..services.packcore import PackError
from ..templating import templates

router = APIRouter()


@router.get("/vulupacks")
async def vulupacks_page(request: Request):
    acc = vuluapi.account()
    return templates.TemplateResponse(request, "vulupacks.html", {"account": acc and acc["username"], "api": VULU_API})


@router.get("/api/vulupacks")
async def vulupacks_list():
    if not vuluapi.account():
        return {"account": None, "packs": []}
    try:
        packs = await vulupacks.list()
    except PackError as e:
        if not vuluapi.account():                       # bağlantı geçersizmiş: sayfa yeniden giriş kartını gösterir
            return {"account": None, "packs": [], "message": str(e)}
        raise HTTPException(502, str(e))
    with get_conn() as conn:
        rows = conn.execute("SELECT id, name, vulu_pack_id, vulu_pack_revision FROM instances WHERE vulu_pack_id IS NOT NULL").fetchall()
    servers: dict[str, list] = {}
    for r in rows:
        servers.setdefault(r["vulu_pack_id"], []).append({"id": r["id"], "name": r["name"], "revision": r["vulu_pack_revision"]})
    for p in packs:
        p["servers"] = servers.get(p["id"], [])
    acc = vuluapi.account()
    return {"account": acc and acc["username"], "packs": packs}


class LinkBody(BaseModel):
    username: str = Field(max_length=16)
    password: str = Field(max_length=72)


@router.post("/api/vulupacks/link")
async def vulupacks_link(b: LinkBody):
    if not b.username.strip() or not b.password:
        raise HTTPException(400, _t("Kullanıcı adı ve şifre gerekli."))
    try:
        return await vulupacks.link(b.username.strip(), b.password)
    except PackError as e:
        raise HTTPException(400, str(e))


@router.post("/api/vulupacks/unlink")
async def vulupacks_unlink():
    await vulupacks.unlink()
    return {"ok": True}
