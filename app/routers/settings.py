import base64
import binascii
import json
import os
import shutil
import stat
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..config import INSTANCES_DIR
from ..db import get_conn, get_instance, update_instance
from ..routers.instances import NAME_RE, JAR_RE, _next_free_port, _pack_server_name, _sys_ram_gb, parse_ram_mb
from ..security import validate_java_path, validate_jvm_args
from ..services.container import cloner, jobs, launcher, minecraft, upgrader
from ..services.jobs import JobError
from ..services.jvm import PRESETS, validate_args_file
from ..services.minecraft import McError
from ..services.upgrade import NAMES as LOADER_NAMES
from ..services.propschema import GROUPS, MANAGED, validate_value
from ..services.properties import read_properties, update_properties
from ..templating import templates
from ..i18n import _t

router = APIRouter()
STOPPED = ("stopped", "crashed")
JAVA_MODES = {"auto", "custom", "8", "11", "17", "21", "25"}


def _inst(iid: int) -> dict:
    inst = get_instance(iid)
    if not inst:
        raise HTTPException(404, _t("Sunucu bulunamadı"))
    return inst


def _stopped(iid: int) -> None:
    if launcher.pm.status(iid) not in STOPPED:
        raise HTTPException(409, _t("Önce sunucuyu durdur (ayarlar çalışırken değiştirilmez)."))


# ---------------- sunucu ayarları ----------------
@router.get("/instances/{iid}/settings")
async def settings_page(request: Request, iid: int):
    inst = _inst(iid)
    mode = "custom" if not inst.get("java_major") else str(inst["java_major"])
    if mode not in JAVA_MODES:
        mode = "auto"
    return templates.TemplateResponse(request, "instance_settings.html", {
        "inst": inst, "presets": PRESETS, "sys_ram_gb": _sys_ram_gb(), "java_mode": mode, "stopped": launcher.pm.status(iid) in STOPPED,
        "loaders": LOADER_NAMES, "clone_name": _pack_server_name(inst["name"]), "clone_port": _next_free_port()})


class SettingsBody(BaseModel):
    port: str = Field(max_length=10)
    ram_gb: str = Field(max_length=5)
    jvm_preset: str = Field(max_length=20)
    jvm_args: str = Field("", max_length=500)
    java_mode: str = Field(max_length=10)
    java_path: str = Field("java", max_length=260)
    launch_type: str = Field(max_length=12)
    jar_file: str = Field("server.jar", max_length=150)
    args_file: str = Field("", max_length=200)


@router.post("/api/instances/{iid}/settings")
async def settings_save(iid: int, b: SettingsBody):
    inst = _inst(iid)
    _stopped(iid)
    errors: list[str] = []
    upd: dict = {}
    try:
        port = int(b.port.strip())
        if not 1024 <= port <= 65535:
            raise ValueError
        with get_conn() as conn:
            taken = conn.execute("SELECT 1 FROM instances WHERE id != ? AND (port = ? OR rcon_port = ?)", (iid, port, port)).fetchone()
        if taken or port == inst.get("rcon_port"):
            errors.append(_t('{port} portunu başka bir sunucu (ya da RCON) kullanıyor.', port=port))
        upd["port"] = port
    except ValueError:
        errors.append(_t("Port 1024-65535 arasında bir sayı olmalı."))
    try:
        ram_mb = parse_ram_mb(b.ram_gb)
        if ram_mb > _sys_ram_gb() * 1024:
            errors.append(_t('Bilgisayarında {v0} GB RAM var; bundan fazlasını veremezsin.', v0=_sys_ram_gb()))
        upd["ram_mb"] = ram_mb
    except ValueError:
        errors.append(_t("RAM 1-128 GB arasında bir sayı olmalı."))
    if b.jvm_preset not in PRESETS:
        errors.append(_t("Geçersiz JVM ayarı."))
    if err := validate_jvm_args(b.jvm_args.strip()):
        errors.append(err)
    if b.launch_type not in ("jar", "args-file"):
        errors.append(_t("Geçersiz başlatma türü."))
    if b.launch_type == "jar" and not JAR_RE.match(b.jar_file.strip()):
        errors.append(_t("Jar dosya adı geçersiz (örn. server.jar)."))
    if err := validate_args_file(b.args_file):
        errors.append(err)
    java_major, java_path = None, "java"
    if b.java_mode not in JAVA_MODES:
        errors.append(_t("Geçersiz Java seçimi."))
    elif b.java_mode == "custom":
        java_path = b.java_path.strip()
        if err := validate_java_path(java_path):
            errors.append(err)
    elif b.java_mode == "auto":
        if not inst.get("mc_version"):
            errors.append(_t("Java'yı otomatik seçmek için sunucunun Minecraft sürümü kayıtlı olmalı."))
        elif not errors:
            try:
                java_major = (await minecraft.java_for(inst["mc_version"], inst.get("loader") or "vanilla"))["major"]
            except McError as e:
                errors.append(str(e))
    else:
        java_major = int(b.java_mode)
    if errors:
        raise HTTPException(400, " ".join(errors))
    upd.update(jvm_preset=b.jvm_preset, jvm_args=b.jvm_args.strip(), launch_type=b.launch_type, java_major=java_major, java_path=java_path,
               args_file=b.args_file.strip() or None)
    if b.launch_type == "jar":
        upd["jar_file"] = b.jar_file.strip()
    update_instance(iid, **upd)
    return {"ok": True}


# ---------------- vulu Launcher'a özel ----------------
# Açıkken sunucu authlib-injector ile başlar ve online-mode=true olur: oyuncular Mojang yerine vulu-api'den
# doğrulanır. Yalnızca vulu Launcher'dan vulu hesabıyla girenler katılabilir, skinleri de görünür.
VULU_PROPS = {"online-mode": "true", "enforce-secure-profile": "false"}
MC_DEFAULTS = {"online-mode": "true", "enforce-secure-profile": "true"}


class VuluBody(BaseModel):
    enabled: bool


@router.post("/api/instances/{iid}/vulu-exclusive")
async def vulu_exclusive(iid: int, b: VuluBody):
    inst = _inst(iid)
    _stopped(iid)
    if b.enabled == bool(inst.get("vulu_exclusive")):
        return {"ok": True, "enabled": b.enabled}
    path = Path(inst["path"]) / "server.properties"
    cur = read_properties(path)
    try:
        if b.enabled:
            # Kapatınca geri dönmek için önceki değerler saklanır
            prev = {k: cur.get(k, MC_DEFAULTS[k]) for k in VULU_PROPS}
            update_properties(path, VULU_PROPS)
            update_instance(iid, vulu_exclusive=1, vulu_prev_props=json.dumps(prev))
        else:
            try:
                prev = json.loads(inst.get("vulu_prev_props") or "{}")
            except ValueError:
                prev = {}
            restore = {k: v for k, v in prev.items() if k in VULU_PROPS and v in ("true", "false")}
            if restore:
                update_properties(path, restore)
            update_instance(iid, vulu_exclusive=0, vulu_prev_props=None)
    except (OSError, ValueError) as e:
        raise HTTPException(500, _t("server.properties güncellenemedi: {e}", e=e))
    return {"ok": True, "enabled": b.enabled}


# ---------------- server.properties ----------------
@router.get("/instances/{iid}/properties")
async def properties_page(request: Request, iid: int):
    inst = _inst(iid)
    path = Path(inst["path"]) / "server.properties"
    cur = read_properties(path)
    known = {f["key"] for _, fs in GROUPS for f in fs}
    others = {k: ("••••••" if "password" in k else v) for k, v in cur.items() if k not in known and k not in MANAGED}
    return templates.TemplateResponse(request, "instance_properties.html", {
        "inst": inst, "groups": GROUPS, "cur": cur, "exists": path.is_file(), "others": others,
        "stopped": launcher.pm.status(iid) in STOPPED})


class PropsBody(BaseModel):
    values: dict[str, str | bool | int] = Field(max_length=100)


@router.post("/api/instances/{iid}/properties")
async def properties_save(iid: int, b: PropsBody):
    inst = _inst(iid)
    _stopped(iid)
    clean, errors = {}, []
    for k, raw in b.values.items():
        v, err = validate_value(k, raw)
        if err:
            errors.append(err)
        else:
            clean[k] = v
    if errors:
        raise HTTPException(400, " ".join(errors))
    try:
        update_properties(Path(inst["path"]) / "server.properties", clean)
    except (OSError, ValueError) as e:
        raise HTTPException(500, _t('Yazılamadı: {e}', e=e))
    return {"ok": True, "changed": len(clean)}


# ---------------- gerçek silme ----------------
class DestroyBody(BaseModel):
    confirm_name: str = Field(max_length=64)


def _force(func, path, exc_info):
    os.chmod(path, stat.S_IWRITE)          # Windows: salt-okunur dosyalar silinemez
    func(path)


@router.post("/api/instances/{iid}/destroy")
async def destroy(iid: int, b: DestroyBody):
    inst = _inst(iid)
    _stopped(iid)
    if b.confirm_name != inst["name"]:
        raise HTTPException(400, _t("Yazdığın ad sunucu adıyla eşleşmiyor."))
    if jobs.find_running_for(iid):
        raise HTTPException(409, _t("Bu sunucu için bir kurulum/indirme sürüyor; bitmesini bekle."))
    folder, root = Path(inst["path"]).resolve(), INSTANCES_DIR.resolve()
    if folder.parent != root or not NAME_RE.match(folder.name):      # yalnızca instances/<ad> doğrudan alt klasörü silinir
        raise HTTPException(400, _t("Güvenlik: sunucu klasörü beklenen konumda değil, dosyalar SİLİNMEDİ."))
    try:
        if folder.exists():
            if sys.version_info >= (3, 12):
                shutil.rmtree(folder, onexc=lambda f, p, e: _force(f, p, e))
            else:
                shutil.rmtree(folder, onerror=_force)
    except OSError as e:
        raise HTTPException(500, _t('Klasör silinemedi (açık bir dosya olabilir): {e}', e=e))
    with get_conn() as conn:
        conn.execute("DELETE FROM instances WHERE id = ?", (iid,))
    return {"ok": True}


# ---------------- sunucu simgesi (server-icon.png) ----------------
ICON_NAME = "server-icon.png"
ICON_MAX = 256 * 1024
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _valid_icon(data: bytes) -> bool:
    """Gerçek bir 64x64 PNG mi? (imza + IHDR boyutları + IEND)"""
    return (len(data) <= ICON_MAX and data[:8] == PNG_SIG and data[12:16] == b"IHDR"
            and int.from_bytes(data[16:20], "big") == 64 and int.from_bytes(data[20:24], "big") == 64
            and data.rstrip(b"\x00")[-8:-4] == b"IEND")


@router.get("/api/instances/{iid}/icon")
async def icon_get(iid: int):
    p = Path(_inst(iid)["path"]) / ICON_NAME
    if not p.is_file() or p.stat().st_size > ICON_MAX:
        raise HTTPException(404, _t("Simge yok"))
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


class IconBody(BaseModel):
    data: str = Field(max_length=ICON_MAX * 2)


@router.post("/api/instances/{iid}/icon")
async def icon_set(iid: int, b: IconBody):
    folder = Path(_inst(iid)["path"])
    try:
        raw = base64.b64decode(b.data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, _t("Geçersiz resim verisi."))
    if not _valid_icon(raw):
        raise HTTPException(400, _t("Simge 64x64 piksel PNG olmalı."))
    tmp = folder / (ICON_NAME + ".vulu-tmp")
    try:
        tmp.write_bytes(raw)
        os.replace(tmp, folder / ICON_NAME)
    except OSError as e:
        raise HTTPException(500, _t('Kaydedilemedi: {v0}', v0=e.strerror or e))
    finally:
        tmp.unlink(missing_ok=True)
    return {"ok": True}


@router.post("/api/instances/{iid}/icon/delete")
async def icon_delete(iid: int):
    (Path(_inst(iid)["path"]) / ICON_NAME).unlink(missing_ok=True)
    return {"ok": True}


# ---------------- Minecraft sürümünü değiştir ----------------
class UpgradeBody(BaseModel):
    mc_version: str = Field(max_length=40)
    loader: str | None = Field(None, max_length=20)
    confirm_downgrade: bool = False


@router.post("/api/instances/{iid}/upgrade/check")
async def upgrade_check(iid: int, b: UpgradeBody):
    inst = _inst(iid)
    try:
        return await upgrader.check(inst, b.mc_version, b.loader)
    except JobError as e:
        raise HTTPException(400, str(e))


@router.post("/api/instances/{iid}/upgrade/start")
async def upgrade_start(iid: int, b: UpgradeBody):
    inst = _inst(iid)
    _stopped(iid)
    if jobs.find_running_for(iid):
        raise HTTPException(409, _t("Bu sunucu için başka bir işlem sürüyor; bitmesini bekle."))
    try:
        plan = await upgrader.check(inst, b.mc_version, b.loader)
    except JobError as e:
        raise HTTPException(400, str(e))
    if plan["downgrade"] and not b.confirm_downgrade:
        raise HTTPException(400, _t("Daha eski bir sürüme geçiş dünyayı bozabilir; onaylaman gerekiyor."))
    return {"job_id": upgrader.ensure_job(inst, b.mc_version, b.loader).id}


# ---------------- sunucuyu kopyala ----------------
class CloneBody(BaseModel):
    name: str = Field(max_length=32)
    port: int
    worlds: bool = True


@router.post("/api/instances/{iid}/clone")
async def clone(iid: int, b: CloneBody):
    inst = _inst(iid)
    if launcher.pm.status(iid) not in STOPPED:
        raise HTTPException(409, _t("Kopyalamak için önce sunucuyu durdur."))
    if jobs.find_running_for(iid):
        raise HTTPException(409, _t("Bu sunucu için başka bir işlem sürüyor; bitmesini bekle."))
    try:
        return {"job_id": cloner.ensure_job(inst, b.name.strip(), b.port, b.worlds).id}
    except JobError as e:
        raise HTTPException(400, str(e))
