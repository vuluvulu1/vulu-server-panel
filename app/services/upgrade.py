"""Minecraft sürümünü ve/veya yükleyiciyi değiştirme.

Sıra: (sunucu kapalı) → zorunlu tam yedek → yeni sürümü yükleyicide doğrula → Java'yı yeniden belirle →
eski yükleyici kaydını/jar'ını kaldır (yenisi ilk başlatmada kurulur) → modları yeni sürüme göre yeniden seç.

Yalnızca sürüm değişince elle eklenen modlara dokunulmaz (uyarı verilir). Yükleyici değişince hiçbir mod dosyası yeni
yükleyicide çalışmayacağı için hepsi `.vulu-old-mods/` içine taşınır; Modrinth/CurseForge'dan eklenmiş olanların yeni
yükleyiciye uygun sürümü varsa kurulur. Paketli sunucularda yapılmaz (sürümü paket belirler).
"""
import re
import shutil
import time
from pathlib import Path

from ..db import update_instance
from .backup import world_dirs
from .jobs import Job, JobError
from .minecraft import McError
from .modrinth import CF_KEY, FILENAME_ANY, LOADER_FILTER, MANIFEST, SLUG, read_mods_info, target_dir
from .modupdate import OLD_DIR
from .packcore import write_json
from .paper import INFO_FILE, PaperError
from .profiles import get_profile
from .properties import read_properties
from ..i18n import _t

NOTE = "auto:surum-oncesi"
NAMES = {"vanilla": "Vanilla", "paper": "Paper", "fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge"}


def vtuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def join_dimensions(folder: Path) -> list[str]:
    """Paper Nether ve End'i ayrı klasörlerde tutar; diğer yükleyiciler dünya klasörünün içinde arar. Boyutları yerine taşır."""
    level = read_properties(folder / "server.properties").get("level-name", "world").strip() or "world"
    moved = []
    if level not in world_dirs(folder):
        return moved
    for suffix, dim in (("_nether", "DIM-1"), ("_the_end", "DIM1")):
        src, dest = folder / f"{level}{suffix}" / dim, folder / level / dim
        if src.is_dir() and not dest.exists():
            shutil.move(str(src), str(dest))
            moved.append(dim)
    return moved


class Upgrader:
    def __init__(self, installers: dict, minecraft, backups, mods, jobs, pm) -> None:
        self.installers, self.mc, self.backups, self.mods, self.jobs, self.pm = installers, minecraft, backups, mods, jobs, pm

    def ensure_job(self, inst: dict, new_ver: str, new_loader: str | None = None) -> Job:
        loader = new_loader or inst.get("loader") or "vanilla"
        title = (_t('{name}: Minecraft {new_ver} sürümüne geçiliyor', name=inst['name'], new_ver=new_ver) if loader == (inst.get("loader") or "vanilla")
                 else _t("{name}: {loader} {new_ver} kurulumuna geçiliyor", name=inst["name"], loader=NAMES.get(loader, loader), new_ver=new_ver))
        return self.jobs.start("upgrade", title, f"upgrade-{inst['id']}", lambda j: self._run(j, inst, new_ver, new_loader))

    async def check(self, inst: dict, new_ver: str, new_loader: str | None = None) -> dict:
        """Ön kontrol (hata varsa JobError). Arayüz onay penceresi için özet döndürür."""
        if inst.get("modpack_slug") or inst.get("vulu_pack_id"):
            raise JobError(_t("Bu sunucu bir paketten kuruldu; sürümü paket belirler. Paket penceresinden başka bir paket sürümüne geçebilirsin."))
        old_loader = inst.get("loader") or "vanilla"
        loader = new_loader or old_loader
        mgr = self.installers.get(loader)
        if not mgr:
            raise JobError(_t("Bu yükleyici için sürüm değiştirme desteklenmiyor."))
        if not re.fullmatch(r"[0-9A-Za-z._+-]{1,40}", new_ver or ""):
            raise JobError(_t("Geçersiz sürüm."))
        if new_ver == inst.get("mc_version") and loader == old_loader:
            raise JobError(_t("Sunucu zaten bu sürümde."))
        try:
            known = {v["id"] for v in (await mgr.versions())["versions"]}
        except PaperError as e:
            raise JobError(str(e))
        if new_ver not in known:
            raise JobError(_t('{v0} {new_ver} sürümünü desteklemiyor.', v0=NAMES.get(loader, loader), new_ver=new_ver))
        java_major = inst.get("java_major")
        if java_major:                                       # panelin yönettiği Java: yeni sürüme göre belirle
            try:
                java_major = (await self.mc.java_for(new_ver, loader))["major"]
            except McError as e:
                raise JobError(str(e))
        old = inst.get("mc_version") or ""
        folder = Path(inst["path"])
        mods_dir = folder / target_dir(old_loader)
        info = read_mods_info(folder) or {}
        managed = {m.get("filename") for m in info.get("mods", {}).values()}
        manual = [p.name for p in mods_dir.glob("*.jar")] if mods_dir.is_dir() else []
        manual = [n for n in manual if n not in managed] if old_loader != "vanilla" else []
        return {"old": old, "new": new_ver, "downgrade": bool(old) and vtuple(new_ver) < vtuple(old),
                "loader_old": old_loader, "loader": loader, "loader_change": loader != old_loader,
                "java_major": java_major, "custom_java": not inst.get("java_major"),
                "managed_mods": len(managed), "manual_mods": manual[:50], "manual_count": len(manual)}

    async def _follow(self, job: Job, sub: Job, lo: float, hi: float, prefix: str) -> None:
        async for s in sub.watch():
            job.update(lo + (hi - lo) * (s["percent"] or 0) / 100, s.get("stage") or "", f"{prefix}: {s.get('message') or ''}"[:160])
            if s["status"] != "running":
                break
        if sub.status != "done":
            raise JobError(_t('{prefix} başarısız: {error}', prefix=prefix, error=sub.error))

    @staticmethod
    def _shelve_mods(folder: Path, old_loader: str) -> tuple[int, list[str]]:
        """Yükleyici değişiyor: bütün mod dosyalarını kenara taşır → (sayı, yeniden kurulacak projeler)."""
        src, dest = folder / target_dir(old_loader), folder / OLD_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{old_loader}"
        info = read_mods_info(folder) or {}
        n = 0
        for p in list(src.iterdir()) if src.is_dir() else []:
            if p.is_file() and FILENAME_ANY.match(p.name):
                dest.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), str(dest / p.name))
                n += 1
        (folder / MANIFEST).unlink(missing_ok=True)
        return n, [x for x in dict.fromkeys(info.get("extra", []) + info.get("requested", [])) if SLUG.match(x) or CF_KEY.match(x)]

    async def _run(self, job: Job, inst: dict, new_ver: str, new_loader: str | None) -> dict:
        iid = inst["id"]
        if self.pm.status(iid) not in ("stopped", "crashed"):
            raise JobError(_t("Sürümü değiştirmek için önce sunucuyu durdur."))
        job.update(1, "check", _t("Kontrol ediliyor…"))
        plan = await self.check(inst, new_ver, new_loader)
        folder, loader = Path(inst["path"]), plan["loader"]

        # 1) zorunlu tam yedek (hiç başlatılmamış boş klasörde yedeklenecek şey yoktur)
        backup_file = None
        if any(p.is_file() for p in folder.rglob("*")):
            bj = self.backups.ensure_create_job(inst, "full", NOTE)
            await self._follow(job, bj, 2, 60, _t("Yedek"))
            backup_file = bj.result.get("file")

        # 2) eski yükleyici kaydı/jar'ı → yenisi ilk başlatmada kurulur
        job.update(62, "loader", _t("Eski sunucu dosyası kaldırılıyor…"))
        (folder / INFO_FILE).unlink(missing_ok=True)
        if (inst.get("launch_type") or "jar") == "jar":
            jar = folder / inst["jar_file"]
            if jar.is_file() and jar.parent == folder:
                jar.unlink()
        upd = {"mc_version": new_ver}
        if not plan["custom_java"]:
            upd["java_major"] = plan["java_major"]
        result = {**plan, "backup": backup_file, "mod_warnings": [], "shelved": 0}
        if plan["loader_change"]:
            forge = loader in ("forge", "neoforge")
            upd.update(loader=loader, launch_type="args-file" if forge else "jar", args_file=None, jar_file="server.jar", profile_id=None)
            result["shelved"], again = self._shelve_mods(folder, plan["loader_old"])
            if plan["loader_old"] == "paper":
                join_dimensions(folder)
            if again and loader in LOADER_FILTER:            # eski yükleyicinin kaydı: yeniden seçim "sürüm değişti" yolundan geçer
                write_json(folder / MANIFEST, {"requested": [], "extra": again, "mods": {}, "mc": "", "loader": plan["loader_old"]})
        update_instance(iid, **upd)

        # 3) modlar → yeni sürüme göre
        info = read_mods_info(folder)
        if info and (info.get("mods") or info.get("extra")):
            prof = None if plan["loader_change"] else get_profile(inst.get("profile_id"))
            slugs = list(prof.mods) if prof and prof.mods else []
            mj = self.mods.ensure_install_job(iid, folder, new_ver, loader, slugs)
            await self._follow(job, mj, 65, 98, _t("Modlar"))
            result["mod_warnings"] = (mj.result or {}).get("warnings", [])
        job.update(99, "done", _t("Tamamlandı"))
        return result
