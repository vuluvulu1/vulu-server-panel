"""Paketli sunucunun Paket penceresi: sürüm değiştirme, değişiklik listesi, elle dosya yükleme, geri alma."""
import asyncio
import uuid
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field

from ..db import get_instance
from ..i18n import _t
from ..services import packcore, packs as packsvc
from ..services.backup import BackupError
from ..services.container import backups, jobs, launcher, packs
from ..services.launcher import PlatformChange
from ..services.packcore import PackError
from ..services.process import ProcessError
from ..templating import templates

router = APIRouter()
STOPPED = ("stopped", "crashed")
MAX_UPLOAD = 1024 * 2**20
VERSION = r"^[A-Za-z0-9]{1,24}$"


def _inst(iid: int) -> dict:
    inst = get_instance(iid)
    if not inst:
        raise HTTPException(404, _t("Sunucu bulunamadı"))
    if not packsvc.ref(inst):
        raise HTTPException(404, _t("Bu sunucu bir paketten kurulmadı."))
    return inst


def _rollback(inst: dict, have: dict | None) -> dict | None:
    """Son güncellemeden önce alınan yedek hâlâ duruyorsa."""
    prev = (have or {}).get("previous") or {}
    if not prev.get("backup"):
        return None
    try:
        backups.path_for(inst, prev["backup"])
    except BackupError:
        return None
    return {"file": prev["backup"], "version": prev.get("version") or ""}


@router.get("/instances/{iid}/pack")
async def pack_page(request: Request, iid: int):
    inst = _inst(iid)
    return templates.TemplateResponse(request, "instance_pack.html", {"inst": inst, "provider": packs.provider(packsvc.ref(inst)[0]).name})


@router.get("/api/instances/{iid}/pack")
async def pack_state(iid: int):
    inst = _inst(iid)
    provider, slug, wanted = packsvc.ref(inst)
    have = packsvc.installed(inst)
    pending = packsvc.needs_install(inst)
    prep = jobs.find_running(f"modpack-dl-{iid}") or jobs.find_running(f"modpack-install-{iid}")
    skipped: dict[str, list] = {}
    for s in (have or {}).get("skipped") or []:
        skipped.setdefault(packcore.reason_text(s.get("reason", "")), []).append(s.get("title", ""))
    return {
        "provider": provider, "slug": slug, "wanted": wanted, "pending": pending, "status": launcher.pm.status(iid), "job_id": prep.id if prep else None,
        "installed": have and {"version_id": have.get("version_id"), "version": have.get("version"), "title": have.get("title"), "icon": have.get("icon") or "",
                               "mc": have.get("mc") or inst.get("mc_version"), "loader": have.get("loader") or inst.get("loader"),
                               "loader_version": have.get("loader_version") or "", "at": have.get("installed_at"), "files": have.get("files"),
                               "warnings": (have.get("warnings") or [])[:100]},
        "manual": [{k: m.get(k) for k in ("title", "path", "page", "size")} for m in packsvc.pending_manual(inst)] if pending else [],
        "skipped": [{"reason": k, "items": sorted(v, key=str.lower)} for k, v in skipped.items()],
        "rollback": _rollback(inst, have),
    }


@router.get("/api/instances/{iid}/pack/versions")
async def pack_versions(iid: int):
    inst = _inst(iid)
    provider, slug, _wanted = packsvc.ref(inst)
    try:
        items = await packs.provider(provider).versions(slug)
        newer = packsvc.newer_version(items, (packsvc.installed(inst) or {}).get("version_id"))
        return {"items": items, "newer": newer["id"] if newer else None}
    except PackError as e:
        raise HTTPException(502, str(e))


@router.get("/api/instances/{iid}/pack/latest")
async def pack_latest(iid: int):
    """Yeni sürüm var mı (sunucu sayfasındaki bildirim). Kaynağa ulaşılamazsa sessizce "yok" der."""
    try:
        return await packs.latest(_inst(iid))
    except PackError:
        return {"newer": False}


@router.get("/api/instances/{iid}/pack/changelog")
async def pack_changelog(iid: int, version: str = Query(pattern=VERSION)):
    inst = _inst(iid)
    provider, slug, _wanted = packsvc.ref(inst)
    try:
        if provider == "vulu":
            since = int(((packsvc.installed(inst) or {}).get("version_id") or "r0").removeprefix("r"))
            return {"notes": await packs.provider("vulu").notes(slug, since)}
        return {"text": (await packs.provider(provider).changelog(slug, version))[:20000]}
    except PackError as e:
        raise HTTPException(502, str(e))


class VersionBody(BaseModel):
    version: str = Field(pattern=VERSION)
    backup: bool = True
    allow_change: bool = False


@router.post("/api/instances/{iid}/pack/preview")
async def pack_preview(iid: int, b: VersionBody):
    inst = _inst(iid)
    running = jobs.find_running(f"packplan-{iid}")
    if running:                                          # başka bir sürümün hesabı sürüyorsa karışmasın
        async for s in running.watch():
            if s["status"] != "running":
                break
    return {"job_id": packs.ensure_preview_job(inst, b.version).id}


@router.post("/api/instances/{iid}/pack/update")
async def pack_update(iid: int, b: VersionBody):
    try:
        return await launcher.update_pack(_inst(iid), b.version, backup=b.backup, allow_change=b.allow_change)
    except PlatformChange as e:
        raise HTTPException(409, str(e))
    except ProcessError as e:
        raise HTTPException(400, str(e))


@router.post("/api/instances/{iid}/pack/cancel")
async def pack_cancel(iid: int):
    try:
        launcher.cancel_pack_update(_inst(iid))
    except ProcessError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


class RollbackBody(BaseModel):
    keep_world: bool = False


@router.post("/api/instances/{iid}/pack/rollback")
async def pack_rollback(iid: int, b: RollbackBody):
    inst = _inst(iid)
    back = _rollback(inst, packsvc.installed(inst))
    if not back:
        raise HTTPException(404, _t("Geri dönülecek yedek bulunamadı."))
    if launcher.pm.status(iid) not in STOPPED:
        raise HTTPException(409, _t("Geri dönmek için önce sunucuyu durdur."))
    if jobs.find_running_for(iid):
        raise HTTPException(409, _t("Bu sunucu için başka bir işlem sürüyor; bitmesini bekle."))
    return {"job_id": backups.ensure_restore_job(inst, back["file"], keep_world=b.keep_world).id}


# ---------- elle yüklenecek dosyalar ----------
@router.post("/api/instances/{iid}/pack/manual/upload")
async def pack_manual_upload(iid: int, file: UploadFile = File(...)):
    """Beklenen dosyalardan biri mi, içeriğinden (sha1) anlaşılır; adı farklı olabilir."""
    inst = _inst(iid)
    wanted = packsvc.pending_manual(inst)
    if not wanted:
        raise HTTPException(409, _t("Bu paket için bekleyen dosya yok."))
    folder = Path(inst["path"])
    (folder / packcore.STAGING).mkdir(parents=True, exist_ok=True)
    tmp = folder / packcore.STAGING / f"{uuid.uuid4().hex}.part"
    try:
        size = 0
        with open(tmp, "wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, _t("Dosya çok büyük."))
                out.write(chunk)
        hit = await asyncio.to_thread(packcore.accept_manual, folder, wanted, tmp)
    except OSError as e:
        raise HTTPException(500, _t('Yüklenemedi: {v0}', v0=e.strerror or e))
    finally:
        tmp.unlink(missing_ok=True)
    if not hit:
        raise HTTPException(422, _t("{name}: beklenen dosyalardan biri değil. Bağlantıdaki sayfadan tam o dosyayı indir.", name=(file.filename or "?")[:80]))
    return {"ok": True, "title": hit["title"], "left": len(packsvc.pending_manual(inst))}


class SkipBody(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=500)


@router.post("/api/instances/{iid}/pack/manual/skip")
async def pack_manual_skip(iid: int, b: SkipBody):
    """Seçilen dosyalar olmadan devam et (kullanıcının kararı; mod gerekiyorsa sunucu açılmayabilir)."""
    inst = _inst(iid)
    keys = {packcore.file_key(m) for m in packsvc.pending_manual(inst) if m["path"] in set(b.paths)}
    packcore.add_user_skips(Path(inst["path"]), packsvc.ref(inst)[2], keys)
    return {"ok": True, "left": len(packsvc.pending_manual(inst))}


@router.post("/api/instances/{iid}/pack/install")
async def pack_install(iid: int):
    """Bekleyen kurulumu sunucuyu başlatmadan tamamlar."""
    try:
        launcher.install_pending(_inst(iid))
    except ProcessError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}
