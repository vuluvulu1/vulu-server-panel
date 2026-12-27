"""Modpack arama sayfası: Modrinth, CurseForge ve FTB."""
from fastapi import APIRouter, HTTPException, Query, Request

from ..services import vuluapi
from ..services.container import packs
from ..services.packcore import PackError
from ..templating import templates

router = APIRouter()
SOURCES = {"modrinth": "Modrinth", "curseforge": "CurseForge", "ftb": "FTB"}


@router.get("/modpacks")
async def modpacks_page(request: Request, source: str = "modrinth"):
    return templates.TemplateResponse(request, "modpacks.html", {
        "sources": SOURCES, "source": source if source in SOURCES else "modrinth", "linked": bool(vuluapi.account())})


@router.get("/api/modpacks/search")
async def modpacks_search(q: str = Query("", max_length=100), offset: int = Query(0, ge=0, le=9900),
                          source: str = Query("modrinth", pattern="^(modrinth|curseforge|ftb)$")):
    try:
        return await packs.provider(source).search(q, offset)
    except PackError as e:
        raise HTTPException(502, str(e))
