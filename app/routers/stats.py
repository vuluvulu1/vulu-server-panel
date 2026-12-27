from fastapi import APIRouter, HTTPException, Request

from ..db import get_conn, get_instance
from ..services.container import stats
from ..permissions import current, visible
from ..i18n import _t

router = APIRouter()


@router.get("/api/stats")
async def all_stats(request: Request):
    with get_conn() as conn:
        rows = conn.execute("SELECT id, ram_mb FROM instances").fetchall()
    return {str(r["id"]): stats.snapshot(r["id"], r["ram_mb"]) for r in rows if visible(current(request), r["id"])}


@router.get("/api/instances/{iid}/stats")
async def instance_stats(iid: int):
    inst = get_instance(iid)
    if not inst:
        raise HTTPException(404, _t("Sunucu bulunamadı"))
    return stats.snapshot(iid, inst["ram_mb"], history=True)   # RCON şifresi asla dönmez
