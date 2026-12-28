"""Paketli sunucular: dört kaynağın (Modrinth, CurseForge, FTB, vulu Packs) ortak servisi.

Bir sunucunun hangi paketten kurulduğu veritabanında durur (modpack_provider/slug/version; vulu Packs için
vulu_pack_id/revision), kurulu olan ise sunucu klasöründeki .vulu-modpack.json'da. İkisi farklıysa sunucu bir sonraki
hazırlıkta istenen sürüme geçer (launcher).
"""
from __future__ import annotations

import json
import re
import time
import zipfile
from pathlib import Path

from ..db import update_instance
from ..i18n import _t
from . import packcore
from .jobs import Job, JobError, JobManager
from .packcore import PackError
from .vulupacks import LEGACY_MANIFEST, read_legacy

UPDATE_NOTE = "auto:paket-oncesi"          # güncellemeden önce alınan yedeğin notu
KEEP_UPDATE_BACKUPS = 3
PLAN_TTL = 15 * 60
MANUAL_FILE = "manual.json"


def ref(inst: dict) -> tuple[str, str, str] | None:
    """Sunucunun paketi ve istenen sürümü: (kaynak, paket, sürüm) ya da None."""
    if inst.get("vulu_pack_id"):
        return "vulu", inst["vulu_pack_id"], f"r{inst.get('vulu_pack_revision') or 1}"
    if inst.get("modpack_slug"):
        return inst.get("modpack_provider") or "modrinth", inst["modpack_slug"], inst.get("modpack_version") or ""
    return None


def installed(inst: dict) -> dict | None:
    """Sunucuda kurulu paketin kaydı (başka paketten kalan kayıt sayılmaz)."""
    folder, r = Path(inst["path"]), ref(inst)
    if not r:
        return None
    info = packcore.read_pack_info(folder)
    if info and r[0] == "vulu" and not info.get("v"):            # 0.4.x vulu paketini de .mrpack olarak yazıyordu
        return read_legacy(folder) or info
    return info or (read_legacy(folder) if r[0] == "vulu" else None)


def needs_install(inst: dict) -> bool:
    r = ref(inst)
    return bool(r) and (installed(inst) or {}).get("version_id") != r[2]


def options(inst: dict) -> dict:
    try:
        d = json.loads(inst.get("pack_options") or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def set_target(inst: dict, version_id: str, opts: dict | None = None) -> dict:
    """İstenen paket sürümünü yazar; dosyalar bir sonraki hazırlıkta değişir."""
    upd: dict = {"pack_options": json.dumps(opts) if opts else None}
    if inst.get("vulu_pack_id"):
        upd["vulu_pack_revision"] = int(version_id.removeprefix("r"))
    else:
        upd["modpack_version"] = version_id
    update_instance(inst["id"], **upd)
    return {**inst, **upd}


# ---------------------------------------------------------------- elle yüklenecek dosyalar
def write_manual(folder: Path, version_id: str, items: list[dict]) -> None:
    (folder / packcore.STAGING).mkdir(parents=True, exist_ok=True)
    keep = ("title", "path", "page", "sha1", "sha512", "size", "project", "version")
    packcore.write_json(folder / packcore.STAGING / MANUAL_FILE, {"version_id": version_id, "items": [{k: m.get(k) for k in keep} for m in items]})


def pending_manual(inst: dict) -> list[dict]:
    """Kurulumun beklediği dosyalar (kurulum bittiyse ya da sürüm değiştiyse boş)."""
    folder, r = Path(inst["path"]), ref(inst)
    if not r:
        return []
    try:
        d = json.loads((folder / packcore.STAGING / MANUAL_FILE).read_text(encoding="utf-8"))
        items = d["items"] if d.get("version_id") == r[2] else []
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return packcore.missing_manual(folder, {"manual": items, "version_id": r[2]})


_RANK = {"release": 0, "beta": 1, "alpha": 2}


def _mc_key(mc: str) -> tuple[int, ...]:
    return tuple(int(x) for x in mc.split(".")) if re.fullmatch(r"\d+(\.\d+)+", mc or "") else ()


def newer_version(versions: list[dict], have: str | None) -> dict | None:
    """Listede (yeniden eskiye) kurulu sürümden sonra çıkmış, önerilecek sürüm. Kararlı sürüm kullanana beta önerilmez;
    eski bir Minecraft sürümü için sonradan çıkmış düzeltme de yeni sürüm sayılmaz."""
    i = next((n for n, v in enumerate(versions) if v["id"] == have), None)
    cur = versions[i] if i is not None else None
    level = _RANK.get(cur["type"], 0) if cur else 0
    for v in versions[:i]:
        if not v["supported"] or _RANK.get(v["type"], 3) > level:
            continue
        if cur and _mc_key(v["mc"]) and _mc_key(v["mc"]) < _mc_key(cur["mc"]):
            continue
        return v
    return None


class PackService:
    def __init__(self, jobs: JobManager, providers: dict) -> None:
        self.jobs, self.providers = jobs, providers
        self._plans: dict[tuple, tuple[float, dict]] = {}

    def provider(self, name: str):
        p = self.providers.get(name)
        if not p:
            raise PackError(_t("Paket kaynağı bilinmiyor."))
        return p

    async def info(self, provider: str, slug: str, version_id: str | None = None) -> dict:
        return await self.provider(provider).info(slug, version_id or None)

    # ---------- plan ----------
    async def plan(self, job: Job, info: dict) -> dict:
        """Paketin dosya planı. Önizlemede çıkarılan plan, hemen ardından gelen kurulumda yeniden kullanılır."""
        key = (info["provider"], info["slug"], info["version_id"])
        hit = self._plans.get(key)
        if hit and time.monotonic() - hit[0] < PLAN_TTL and all(Path(o["zip"]).is_file() for o in hit[1]["overrides"]):
            return hit[1]
        try:
            plan = await self.provider(info["provider"]).plan(job, info)
        except PackError as e:
            raise JobError(str(e))
        self._plans = dict(list(self._plans.items())[-3:])
        self._plans[key] = (time.monotonic(), plan)
        return plan

    async def previous(self, job: Job, inst: dict) -> dict | None:
        """Kurulu sürümün kaydı. 0.4.x hangi dosyaları kurduğunu yazmıyordu; o durumda liste paketin kendisinden çıkarılır."""
        old = installed(inst)
        if not old or old.get("owned") is not None:
            return old
        owned: dict[str, dict] = {}
        try:
            r = ref(inst)
            info = await self.info(r[0], r[1], old["version_id"])
            if info["version_id"] == old["version_id"]:
                plan = await self.plan(job, info)
                owned = {f["path"]: {"h": packcore.file_key(f), "p": f["project"], "t": f["title"], "v": f["version"]} for f in plan["files"]}
                for o in plan["overrides"]:
                    with zipfile.ZipFile(o["zip"]) as z:
                        for n in z.namelist():
                            rel = packcore.safe_rel(n[len(o["prefix"]):]) if n.startswith(o["prefix"]) and not n.endswith("/") else None
                            if rel and packcore.is_mod(rel):
                                owned[rel] = {"h": "", "p": "", "t": "", "v": ""}
        except (PackError, JobError, OSError, zipfile.BadZipFile, KeyError):
            pass                                                  # liste çıkarılamadı: hiçbir eski dosya silinmez
        return {**old, "owned": owned}

    def ensure_preview_job(self, inst: dict, version_id: str) -> Job:
        """Güncellemeden önce gösterilecek değişiklik listesi."""
        async def run(job: Job) -> dict:
            r = ref(inst)
            try:
                info = await self.info(r[0], r[1], version_id)
            except PackError as e:
                raise JobError(str(e))
            old = await self.previous(job, inst)
            plan = await self.plan(job, info)
            res = packcore.preview(Path(inst["path"]), plan, old)
            changed = (info["loader"], info["mc_version"]) != (inst.get("loader"), inst.get("mc_version"))
            return {**res, "version_id": info["version_id"], "version": info["version_number"], "from": (old or {}).get("version") or "",
                    "mc": info["mc_version"], "loader": info["loader"], "loader_version": plan["loader_version"],
                    "platform_changes": changed, "mc_from": inst.get("mc_version"), "loader_from": inst.get("loader")}
        return self.jobs.start("packplan", _t("Değişiklikler hesaplanıyor"), f"packplan-{inst['id']}", run)

    def ensure_stage_job(self, inst: dict, info: dict, out: dict) -> Job:
        """Planı çıkarır, elle yüklenecekleri denetler, dosyaları hazırlık klasörüne indirir. Sunucuya dokunmaz.
        Büyük plan işin sonucuna konmaz (tarayıcılara yayınlanır); `out` sözlüğüne yazılır."""
        async def run(job: Job) -> dict:
            folder = Path(inst["path"])
            out["old"] = await self.previous(job, inst)
            plan = out["plan"] = await self.plan(job, info)
            write_manual(folder, plan["version_id"], plan["manual"])
            await packcore.stage(job, folder, plan, 10, 98)
            missing = packcore.missing_manual(folder, plan)
            if missing:
                raise packcore.ManualNeeded(missing)
            return {"files": len(plan["files"]), "skipped": len(plan["skipped"])}
        return self.jobs.start("modpack", _t("Paket indiriliyor: {t}", t=info["title"]), f"modpack-dl-{inst['id']}", run)

    def ensure_apply_job(self, inst: dict, plan: dict, old: dict | None) -> Job:
        import asyncio

        async def run(job: Job) -> dict:
            loop = asyncio.get_running_loop()
            job.update(90, "install", _t("Dosyalar yerleştiriliyor…"))
            folder = Path(inst["path"])
            try:
                res = await asyncio.to_thread(packcore.apply, folder, plan, old,
                                              lambda pct, msg: loop.call_soon_threadsafe(job.update, pct, "install", msg[:140]))
            except OSError as e:
                raise JobError(_t("Dosyalar yazılamadı: {e}", e=e))
            (folder / LEGACY_MANIFEST).unlink(missing_ok=True)
            return res
        return self.jobs.start("modpack", _t("Paket kuruluyor: {t}", t=plan["title"]), f"modpack-install-{inst['id']}", run)

    # ---------- son sürüm ----------
    async def latest(self, inst: dict) -> dict:
        """En yeni kararlı sürüm ve kurulu sürümden yeni olup olmadığı."""
        r = ref(inst)
        info = await self.info(r[0], r[1])
        have = r[2] or (installed(inst) or {}).get("version_id")
        if have and info["version_id"] != have:
            vs = await self.provider(r[0]).versions(r[1])
            if any(v["id"] == have for v in vs):          # kurulu sürüm listede: son kararlı sürüm ondan eski olabilir (beta kuruluysa)
                v = newer_version(vs, have)
                return {**(v and {k: v[k] for k in ("id", "number", "mc", "loader")} or {}), "newer": bool(v)}
        return {"id": info["version_id"], "number": info["version_number"], "mc": info["mc_version"], "loader": info["loader"],
                "newer": info["version_id"] not in (r[2], (installed(inst) or {}).get("version_id"))}
