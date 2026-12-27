import asyncio
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field

from ..db import get_instance
from ..services import vuluapi
from ..services.container import curseforge, jobs, launcher, mods, modupdater
from ..services.curseforge import CLASS_MOD, LOADER_TYPE
from ..services.modcheck import check_mods
from ..services.modrinth import FILENAME_ANY, LOADER_FILTER, SLUG, ModrinthError, read_mods_info, target_dir
from ..services.packcore import PackError
from ..services.packs import ref as pack_ref
from ..templating import templates
from ..i18n import _t

router = APIRouter()
STOPPED = ("stopped", "crashed")
MAX_UPLOAD = 512 * 2**20


def _inst(iid: int) -> dict:
    inst = get_instance(iid)
    if not inst:
        raise HTTPException(404, _t("Sunucu bulunamadı"))
    if not (inst.get("mc_version") and inst.get("loader") in LOADER_FILTER):
        raise HTTPException(400, _t("Mod tarayıcı için Minecraft sürümü ve Fabric/Forge/NeoForge/Paper yükleyicisi gerekli."))
    return inst


def _stopped(iid: int) -> None:
    if launcher.pm.status(iid) not in STOPPED:
        raise HTTPException(409, _t("Önce sunucuyu durdur (dosyalar çalışırken değiştirilmez)."))
    if jobs.find_running_for(iid):
        raise HTTPException(409, _t("Bu sunucu için başka bir işlem sürüyor; bitmesini bekle."))


@router.get("/instances/{iid}/mods")
async def mods_page(request: Request, iid: int):
    return templates.TemplateResponse(request, "instance_mods.html", {"inst": _inst(iid), "cf": _inst(iid)["loader"] in LOADER_TYPE, "linked": bool(vuluapi.account()),
                                                                     "from_pack": bool(pack_ref(_inst(iid)))})


@router.get("/api/instances/{iid}/mods/search")
async def mods_search(iid: int, q: str = Query("", max_length=100), offset: int = Query(0, ge=0, le=9900),
                      source: str = Query("modrinth", pattern="^(modrinth|curseforge)$")):
    inst = _inst(iid)
    try:
        if source == "curseforge":
            if inst["loader"] not in LOADER_TYPE:
                raise HTTPException(400, _t("CurseForge araması Fabric, Forge ve NeoForge sunucularında kullanılabilir."))
            res = await curseforge.search(CLASS_MOD, q, mc=inst["mc_version"], loader=inst["loader"], offset=offset)
        else:
            res = await mods.search(q, inst["mc_version"], inst["loader"], offset)
    except PackError as e:
        raise HTTPException(502, str(e))
    have = (read_mods_info(Path(inst["path"])) or {}).get("mods", {})
    keys = set(have) | {m["slug"] for k, m in have.items() if not k.startswith("cf:")}
    for h in res["hits"]:
        h["installed"] = (f"cf:{h['project_id']}" if source == "curseforge" else h["slug"]) in keys
    return res


@router.get("/api/instances/{iid}/mods/installed")
async def mods_installed(iid: int):
    inst = _inst(iid)
    folder = Path(inst["path"])
    undo = modupdater.undo_info(folder)
    return {"items": mods.installed_list(folder, inst["loader"]), "dir": target_dir(inst["loader"]), "status": launcher.pm.status(iid),
            "manual": [{k: m.get(k) for k in ("title", "filename", "page", "size")} for m in (read_mods_info(folder) or {}).get("manual", [])],
            "undo": undo and {"count": undo["count"], "at": undo["stamp"]}}


@router.get("/api/instances/{iid}/mods/check")
async def mods_check(iid: int):
    """Eksik zorunlu bağımlılıklar ve istemciye özel modlar (yalnızca okuma)."""
    inst = _inst(iid)
    if inst["loader"] == "paper":
        return {"missing": [], "client_only": [], "scanned": 0, "unreadable": []}
    return await asyncio.to_thread(check_mods, Path(inst["path"]) / target_dir(inst["loader"]))


@router.post("/api/instances/{iid}/mods/updates/check")
async def mods_updates_check(iid: int):
    """Kurulu jar'ların Modrinth'teki daha yeni sürümleri (hash ile; elle eklenenler dahil)."""
    inst = _inst(iid)
    try:
        res = await modupdater.check(inst)
    except ModrinthError as e:
        raise HTTPException(502, str(e))
    keep = ("file", "title", "current", "new", "new_type", "manual", "page")
    return {**res, "items": [{k: it[k] for k in keep} for it in res["items"]]}


class UpdateBody(BaseModel):
    files: list[str] = Field(min_length=1, max_length=1000)


@router.post("/api/instances/{iid}/mods/updates/apply")
async def mods_updates_apply(iid: int, body: UpdateBody):
    inst = _inst(iid)
    _stopped(iid)
    files = [f for f in body.files if isinstance(f, str) and FILENAME_ANY.match(f)]
    if not files:
        raise HTTPException(400, _t("Geçerli dosya seçilmedi."))
    job = modupdater.ensure_apply_job(inst, files)
    return {"job_id": job.id}


class AddBody(BaseModel):
    slug: str = Field(min_length=1, max_length=64)
    title: str = Field("", max_length=100)
    source: Literal["modrinth", "curseforge"] = "modrinth"


class FileBody(BaseModel):
    filename: str = Field(min_length=1, max_length=170)
    enabled: bool = True


@router.post("/api/instances/{iid}/mods/add")
async def mods_add(iid: int, body: AddBody):
    inst = _inst(iid)
    _stopped(iid)
    ok = body.slug.isdecimal() and len(body.slug) <= 10 and inst["loader"] in LOADER_TYPE if body.source == "curseforge" else SLUG.match(body.slug)
    if not ok:
        raise HTTPException(400, _t("Geçersiz mod adı."))
    return {"job_id": mods.ensure_add_job(iid, Path(inst["path"]), inst["mc_version"], inst["loader"], body.slug, body.source, body.title).id}


@router.post("/api/instances/{iid}/mods/upload")
async def mods_upload(iid: int, file: UploadFile = File(...)):
    """Elle jar yükleme. CurseForge'dan elle indirilmesi beklenen bir dosyaysa içeriğinden tanınır."""
    inst = _inst(iid)
    _stopped(iid)
    folder, name = Path(inst["path"]), (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not name.lower().endswith(".jar"):
        raise HTTPException(400, _t("{name}: yalnızca .jar dosyası yüklenebilir.", name=name[:80]))
    (folder / target_dir(inst["loader"])).mkdir(parents=True, exist_ok=True)
    tmp = folder / target_dir(inst["loader"]) / f".{uuid.uuid4().hex}.part"
    try:
        size = 0
        with open(tmp, "wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, _t("Dosya çok büyük."))
                out.write(chunk)
        return await asyncio.to_thread(mods.accept_upload, folder, inst["loader"], tmp, name)
    except ModrinthError as e:
        raise HTTPException(422, str(e))
    except OSError as e:
        raise HTTPException(500, _t('Yüklenemedi: {v0}', v0=e.strerror or e))
    finally:
        tmp.unlink(missing_ok=True)


@router.post("/api/instances/{iid}/mods/manual/cancel")
async def mods_manual_cancel(iid: int):
    mods.drop_manual(Path(_inst(iid)["path"]))
    return {"ok": True}


@router.post("/api/instances/{iid}/mods/updates/undo")
async def mods_updates_undo(iid: int):
    inst = _inst(iid)
    _stopped(iid)
    try:
        n = await asyncio.to_thread(modupdater.undo, Path(inst["path"]), inst["loader"])
    except (ModrinthError, OSError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "message": _t("{n} mod önceki sürümüne döndü.", n=n)}


class BulkBody(BaseModel):
    action: Literal["enable", "disable", "remove"]
    files: list[str] = Field(min_length=1, max_length=2000)


@router.post("/api/instances/{iid}/mods/bulk")
async def mods_bulk(iid: int, body: BulkBody):
    """Seçilen modları topluca açar, kapatır ya da siler; biri başarısız olursa diğerleri yine yapılır."""
    inst = _inst(iid)
    _stopped(iid)
    folder, done, errors = Path(inst["path"]), 0, []
    for f in dict.fromkeys(body.files):
        try:
            if body.action == "remove":
                mods.remove(folder, inst["loader"], f)
            else:
                mods.set_enabled(folder, inst["loader"], f, body.action == "enable")
            done += 1
        except (ModrinthError, OSError) as e:
            errors.append(f"{f[:80]}: {e}")
    return {"ok": True, "count": done, "errors": errors[:20]}


@router.post("/api/instances/{iid}/mods/toggle")
async def mods_toggle(iid: int, body: FileBody):
    inst = _inst(iid)
    _stopped(iid)
    try:
        mods.set_enabled(Path(inst["path"]), inst["loader"], body.filename, body.enabled)
    except ModrinthError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/api/instances/{iid}/mods/remove")
async def mods_remove(iid: int, body: FileBody):
    inst = _inst(iid)
    _stopped(iid)
    try:
        mods.remove(Path(inst["path"]), inst["loader"], body.filename)
    except ModrinthError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}
