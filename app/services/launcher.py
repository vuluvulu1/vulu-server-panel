"""Bir instance'ı başlatma akışı. Eksik parçaları (Java, yükleyici jar'ı) sırayla kurar,
ilerlemeyi konsola yayınlar, sonra sunucuyu başlatır."""
import asyncio
import logging
from pathlib import Path

import psutil

from ..db import get_instance, update_instance
from . import authlib, packs as packsvc
from .java_manager import JavaManager
from .jobs import Job
from .modcheck import check_mods, summary_lines
from .modrinth import LOADER_FILTER, read_mods_info, target_dir
from .packcore import PackError, clear_staging
from .paper import INFO_FILE, PaperError, read_jar_info
from .process import ProcessBackend, ProcessError
from .profiles import get_profile
from .properties import prepare_runtime, update_properties
from ..i18n import _t

log = logging.getLogger("vulu.launcher")
BUSY = ("preparing", "starting", "running", "stopping")


def blocking_jobs() -> dict[str, str]:
    """Sürerken sunucunun başlatılamayacağı işler (iş anahtarının başı → mesaj)."""
    return {"restore": _t("Geri yükleme sürüyor, bitmesini bekle."), "upgrade": _t("Sürüm değiştirme sürüyor, bitmesini bekle."),
            "mods": _t("Mod kurulumu sürüyor, bitmesini bekle."), "clone": _t("Sunucu kopyalanıyor, bitmesini bekle.")}


class PlatformChange(ProcessError):
    """Paketin yeni sürümü başka bir Minecraft sürümü ya da yükleyici istiyor; kullanıcının onayı gerekir."""


class InstanceLauncher:
    def __init__(self, pm: ProcessBackend, java: JavaManager, installers: dict, mods, packs: packsvc.PackService, backups, minecraft=None) -> None:
        self.pm, self.java, self.installers, self.mods, self.packs, self.backups = pm, java, installers, mods, packs, backups
        self.minecraft = minecraft
        self._prep: dict[int, asyncio.Task] = {}
        self._starting: set[int] = set()    # başlatma isteği işleniyor (aynı anda gelen ikinci istek geri çevrilir)
        self._notes: dict[int, str] = {}     # hazırlık başlarken konsola yazılacak panel notu
        self._crashes: dict[int, list[float]] = {}   # sunucu → son çökme zamanları (yeniden başlatma sınırı için)
        if hasattr(pm, "on_crash"):
            pm.on_crash = self._on_crash

    # ---------- ne eksik? ----------
    def _needs_java(self, inst: dict) -> bool:
        major = inst.get("java_major")
        return bool(major) and not self.java.find(major)

    @staticmethod
    def _jar_missing(inst: dict) -> bool:
        return not (Path(inst["path"]) / inst["jar_file"]).is_file()

    def _installer(self, inst: dict):
        """Bu sunucuyu kurabilen yükleyici (yoksa None)."""
        if not inst.get("mc_version"):
            return None
        return self.installers.get(inst.get("loader"))

    def _needs_loader(self, inst: dict, force: bool = False, pin: str | None = None) -> bool:
        mgr = self._installer(inst)
        if not mgr:
            return False
        if force:
            return True
        if pin:                                              # paket belirli bir yükleyici sürümü istiyor
            info = read_jar_info(Path(inst["path"])) or {}
            if (info.get("type"), info.get("version")) != (inst["loader"], inst["mc_version"]) or str(info.get("build")) not in (pin, f"{inst['mc_version']}-{pin}"):
                return True
        if getattr(mgr, "kind", "jar") == "installer":       # Forge/NeoForge: kurulu işareti (.vulu-jar.json)
            info = read_jar_info(Path(inst["path"]))
            return not (info and info.get("type") == inst["loader"] and info.get("version") == inst["mc_version"])
        return self._jar_missing(inst)

    @staticmethod
    def _profile_mods(inst: dict):
        """(profil, mod listesi) — yalnızca Modrinth kurulumu desteklenen yükleyicilerde."""
        prof = get_profile(inst.get("profile_id"))
        ok = prof and prof.mods and inst.get("mc_version") and inst.get("loader") in LOADER_FILTER
        return (prof, prof.mods) if ok else (None, [])

    def _needs_mods(self, inst: dict) -> bool:
        _, mods = self._profile_mods(inst)
        if not mods:
            return False
        info = read_mods_info(Path(inst["path"]))
        return not (info and info.get("requested") == sorted(mods) and info.get("mc") == inst["mc_version"]
                    and info.get("loader") == inst["loader"])

    def _with_java(self, inst: dict) -> dict:
        major = inst.get("java_major")
        exe = self.java.find(major) if major else None
        return {**inst, "java_path": str(exe)} if exe else inst

    async def _launch(self, inst: dict) -> None:
        try:
            inst = prepare_runtime(inst)      # server-port + RCON'u server.properties'e yazar
        except (OSError, ValueError) as e:
            raise ProcessError(_t('server.properties hazırlanamadı: {e}', e=e))
        if inst.get("vulu_exclusive"):
            inst = await self._vulu(inst)
        warn: list[str] = []
        if inst.get("loader") in ("fabric", "forge", "neoforge"):     # eksik bağımlılık / istemci modu uyarısı
            try:
                res = await asyncio.to_thread(check_mods, Path(inst["path"]) / target_dir(inst["loader"]))
                warn = summary_lines(res)
            except Exception:
                warn = []                                                       # denetim başlatmayı asla engellemez
        await self.pm.start(self._with_java(inst))
        for line in warn:
            self.pm.log(inst["id"], line)

    async def _vulu(self, inst: dict) -> dict:
        """vulu Launcher'a özel sunucu: authlib-injector ajanı eklenir ve doğrulama açılır (properties
        elle değiştirilmiş olsa bile her başlatmada yeniden yazılır)."""
        iid = inst["id"]
        try:
            update_properties(Path(inst["path"]) / "server.properties", {"online-mode": "true", "enforce-secure-profile": "false"})
        except (OSError, ValueError) as e:
            raise ProcessError(_t('server.properties hazırlanamadı: {e}', e=e))
        try:
            flags = await authlib.agent_flags(lambda line: self.pm.log(iid, line))
        except authlib.AuthlibError as e:
            raise ProcessError(str(e))
        self.pm.log(iid, _t("[panel] vulu Launcher'a özel: oyuncular vulu hesabıyla doğrulanır, skinler etkin."))
        return {**inst, "agent_flags": flags}

    # ---------- çökünce yeniden başlat ----------
    RESTART_DELAY = 15
    RESTART_LIMIT, RESTART_WINDOW = 3, 30 * 60

    def _on_crash(self, iid: int, failed_start: bool) -> None:
        """Çalışırken çöken sunucu 15 sn sonra yeniden başlatılır. Açılırken çöken (ayar hatası, eksik EULA) başlatılmaz;
        30 dakikada 3'ten fazla çökerse de durulur ki bozuk bir kurulum sonsuz döngüye girmesin."""
        if failed_start:
            return
        now = asyncio.get_running_loop().time()
        recent = [t for t in self._crashes.get(iid, []) if now - t < self.RESTART_WINDOW] + [now]
        self._crashes[iid] = recent
        if len(recent) > self.RESTART_LIMIT:
            self.pm.log(iid, _t("[panel] Sunucu 30 dakikada {n} kez çöktü; otomatik yeniden başlatma durduruldu. Konsoldaki hatayı inceleyip elle başlat.", n=len(recent)))
            return
        self.pm.log(iid, _t("[panel] Sunucu çöktü; {s} sn sonra yeniden başlatılacak ({n}/{limit}).", s=self.RESTART_DELAY, n=len(recent), limit=self.RESTART_LIMIT))
        asyncio.get_running_loop().create_task(self._restart_after_crash(iid))

    async def _restart_after_crash(self, iid: int) -> None:
        await asyncio.sleep(self.RESTART_DELAY)
        if self.pm.status(iid) != "crashed":
            return                                   # bu arada elle başlatılmış ya da silinmiş
        inst = get_instance(iid)
        if not inst:
            return
        try:
            await self.start(inst)
        except Exception as e:
            self.pm.log(iid, _t("[panel] Otomatik yeniden başlatma başarısız: {e}", e=e))

    def check_free(self, iid: int) -> None:
        """Dosyalara dokunan bir iş sürüyorsa hata verir."""
        for prefix, msg in blocking_jobs().items():
            if self.mods.jobs.find_running(f"{prefix}-{iid}"):
                raise ProcessError(msg)

    # ---------- paket sürümünü değiştir ----------
    async def update_pack(self, inst: dict, version_id: str, *, backup: bool = True, allow_change: bool = False) -> dict:
        """İstenen paket sürümünü seçer. Sunucu kapalıysa hemen kurulur, açıksa bir sonraki başlatmada."""
        iid, r = inst["id"], packsvc.ref(inst)
        if not r:
            raise ProcessError(_t("Bu sunucu bir paketten kurulmadı."))
        try:
            info = await self.packs.info(r[0], r[1], version_id)
        except PackError as e:
            raise ProcessError(str(e))
        have = packsvc.installed(inst)
        if have and have.get("version_id") == info["version_id"]:
            if r[2] != info["version_id"]:
                packsvc.set_target(inst, info["version_id"])
            return {"updated": False, "message": _t("Bu sürüm zaten kurulu ({v}).", v=info["version_number"])}
        if (info["loader"], info["mc_version"]) != (inst.get("loader"), inst.get("mc_version")) and not allow_change:
            raise PlatformChange(_t("Bu sürüm {loader} {mc} kullanıyor; sunucu şu an {l2} {mc2}.", loader=info["loader"], mc=info["mc_version"],
                                    l2=inst.get("loader"), mc2=inst.get("mc_version")))
        if self.pm.status(iid) in ("stopped", "crashed"):
            self.check_free(iid)
        inst = packsvc.set_target(inst, info["version_id"], {"backup": backup, "change": allow_change})
        if self.pm.status(iid) not in ("stopped", "crashed"):
            return {"updated": True, "preparing": False, "message": _t("{v} sunucu yeniden başlatılınca kurulacak.", v=info["version_number"])}
        self.pm.set_status(iid, "preparing")
        self._prep[iid] = asyncio.create_task(self._prepare(inst, start=False))
        return {"updated": True, "preparing": True, "message": _t("{v} kuruluyor.", v=info["version_number"])}

    def install_pending(self, inst: dict) -> None:
        """Bekleyen paket kurulumunu sunucuyu açmadan yapar."""
        iid = inst["id"]
        if self.pm.status(iid) in BUSY:
            raise ProcessError(_t("Önce sunucuyu durdur."))
        self.check_free(iid)
        self.pm.set_status(iid, "preparing")
        self._prep[iid] = asyncio.create_task(self._prepare(inst, start=False))

    def cancel_pack_update(self, inst: dict) -> None:
        """Bekleyen paket güncellemesinden vazgeçer; sunucu kurulu sürümle devam eder."""
        have = packsvc.installed(inst)
        if self.pm.status(inst["id"]) == "preparing":
            raise ProcessError(_t("Önce sunucuyu durdur."))
        if not have or not have.get("version_id"):
            raise ProcessError(_t("Paket henüz hiç kurulmadı; vazgeçilecek bir güncelleme yok."))
        packsvc.set_target(inst, have["version_id"])
        clear_staging(Path(inst["path"]))

    # ---------- başlat ----------
    async def start(self, inst: dict) -> dict:
        iid = inst["id"]
        if self.pm.status(iid) in BUSY or iid in self._starting:
            raise ProcessError(_t("Sunucu zaten çalışıyor ya da hazırlanıyor."))
        self.check_free(iid)
        self._starting.add(iid)
        try:
            return await self._start(inst)
        finally:
            self._starting.discard(iid)

    async def _start(self, inst: dict) -> dict:
        iid = inst["id"]
        self._check_memory(inst)
        inst = await self._fix_java(inst)
        if iid not in self._notes and not inst.get("vulu_exclusive") and not (self._needs_java(inst) or self._needs_loader(inst) or self._needs_mods(inst) or packsvc.needs_install(inst)):
            await self._launch(inst)
            return {"preparing": False}
        self.pm.set_status(iid, "preparing")
        self._prep[iid] = asyncio.create_task(self._prepare(inst, start=True))
        return {"preparing": True}

    async def _fix_java(self, inst: dict) -> dict:
        """Panelin yönettiği Java, Minecraft sürümünün istediğinden eskiyse sunucu hiç açılmaz
        (UnsupportedClassVersionError). Bu durumda gereken sürüme geçeriz. Özel Java yoluna dokunulmaz."""
        major, ver = inst.get("java_major"), inst.get("mc_version")
        if not (major and ver and self.minecraft):
            return inst
        try:
            need = (await self.minecraft.java_for(ver, inst.get("loader") or "vanilla"))["major"]
        except Exception:
            return inst                                      # belirlenemedi: olduğu gibi dene
        if int(major) >= need:
            return inst
        update_instance(inst["id"], java_major=need)
        self._notes[inst["id"]] = (_t("[panel] Minecraft {ver} en az Java {need} istiyor; sunucu Java {major} ile ayarlıydı. Java {need}'e geçildi.", ver=ver, need=need, major=major))
        return {**inst, "java_major": need}

    @staticmethod
    def _check_memory(inst: dict) -> None:
        """Java, -Xms = -Xmx ve AlwaysPreTouch ile belleğin tamamını başta ister; yetmezse hemen çöker.
        Başlatmadan önce boş belleği denetleyip anlaşılır bir mesaj veririz."""
        # Yığın + Java'nın kendi payı (sınıflar, derlenmiş kod, iş parçacıkları). Pay yığınla büyür: küçük sunucuda
        # ~256 MB yeter (1 GB'lık VDS'te de açılsın), büyükte yığının %15'i kadar.
        ram_mb = int(inst["ram_mb"])
        need_mb = ram_mb + max(256, ram_mb * 15 // 100)
        free_mb = psutil.virtual_memory().available // (1024 * 1024)
        if free_mb < need_mb:
            raise ProcessError(
                _t('Bilgisayarda yeterli boş bellek yok: {v0:.1f} GB boş, bu sunucu en az {v1:.1f} GB istiyor (RAM ayarı {v2:g} GB + Java payı). Diğer programları kapat ya da sunucunun RAM ayarını düşür.', v0=free_mb / 1024, v1=need_mb / 1024, v2=int(inst['ram_mb']) / 1024)
            )

    async def update_jar(self, inst: dict) -> dict:
        """Jar'ı en yeni build'e günceller (Paper/Fabric). Sunucu kapalıyken çalışır."""
        iid = inst["id"]
        if self.pm.status(iid) in BUSY:
            raise ProcessError(_t("Güncellemek için önce sunucuyu durdur."))
        mgr = self._installer(inst)
        if not mgr:
            raise ProcessError(_t("Bu sunucunun jar'ı panel tarafından yönetilmiyor (yalnızca Paper ve Fabric)."))
        self.check_free(iid)
        try:
            latest = await mgr.resolve(inst["mc_version"])
        except PaperError as e:
            raise ProcessError(str(e))
        cur = read_jar_info(Path(inst["path"]))
        if cur and cur.get("build") == latest["build"] and not self._needs_loader(inst):
            return {"updated": False, "message": _t('Zaten güncel ({label}).', label=latest['label'])}
        if self.pm.status(iid) in BUSY or iid in self._starting:       # sürüm sorulurken başlatılmış
            raise ProcessError(_t("Güncellemek için önce sunucuyu durdur."))
        self.pm.set_status(iid, "preparing")
        self._prep[iid] = asyncio.create_task(self._prepare(inst, start=False, force_jar=True))
        return {"updated": True}

    async def update_mods(self, inst: dict) -> dict:
        """Profildeki modları en yeni uyumlu sürümlere günceller. Sunucu kapalıyken çalışır."""
        iid = inst["id"]
        if self.pm.status(iid) in BUSY:
            raise ProcessError(_t("Güncellemek için önce sunucuyu durdur."))
        if not self._profile_mods(inst)[1]:
            raise ProcessError(_t("Bu sunucunun profilinde Modrinth mod listesi yok."))
        self.check_free(iid)
        self.pm.set_status(iid, "preparing")
        self._prep[iid] = asyncio.create_task(self._prepare(inst, start=False, force_mods=True))
        return {"updated": True}

    async def _follow(self, iid: int, job: Job) -> None:
        async for snap in job.watch():
            self.pm.emit(iid, snap)
            if snap["status"] != "running":
                break

    # ---------- paket kurulumunun adımları ----------
    async def _stage_pack(self, inst: dict) -> tuple[dict, dict, dict | None]:
        """Paketi okur ve dosyalarını hazırlık klasörüne indirir → (sunucu, plan, önceki kurulum)."""
        iid, pm, r = inst["id"], self.pm, packsvc.ref(inst)
        pm.log(iid, _t("[panel] Paket bilgisi alınıyor…"))
        try:
            info = await self.packs.info(*r)
        except PackError as e:
            raise ProcessError(str(e))
        if info["version_id"] != r[2]:                         # vulu Packs yalnızca son revizyonu verir
            inst = packsvc.set_target(inst, info["version_id"], packsvc.options(inst))
        pm.log(iid, _t("[panel] Paket indiriliyor: {title} {v}…", title=info["title"], v=info["version_number"]))
        out: dict = {}
        job = self.packs.ensure_stage_job(inst, info, out)
        await self._follow(iid, job)
        if job.status == "error":
            missing = packsvc.pending_manual(inst)
            if missing and out.get("plan"):
                pm.log(iid, _t("[panel] {n} dosya elle yüklenmeli; yapımcıları başka programların indirmesine izin vermiyor: {names}",
                               n=len(missing), names=", ".join(m["title"] for m in missing[:10]) + ("…" if len(missing) > 10 else "")))
                pm.emit(iid, {"type": "pack_manual", "count": len(missing)})
            raise ProcessError(_t("Paket kurulamadı: {error}", error=job.error))
        plan, old = out["plan"], out["old"]
        if (plan["loader"], plan["mc_version"]) != (inst.get("loader"), inst.get("mc_version")) and old and not packsvc.options(inst).get("change"):
            raise ProcessError(_t("Paketin bu sürümü {loader} {mc} kullanıyor; sunucu {l2} {mc2}. Paket penceresinden güncellersen geçiş yapılır.",
                                  loader=plan["loader"], mc=plan["mc_version"], l2=inst.get("loader"), mc2=inst.get("mc_version")))
        if (plan["loader"], plan["mc_version"]) != (inst.get("loader"), inst.get("mc_version")) and inst.get("java_major") and self.minecraft:
            try:
                need = (await self.minecraft.java_for(plan["mc_version"], plan["loader"]))["major"]
                inst = {**inst, "java_major": max(need, int(inst["java_major"]))}
            except Exception:
                pass                                           # belirlenemedi: başlatmada _fix_java yeniden dener
        return inst, plan, old

    async def _before_pack(self, inst: dict, plan: dict, old: dict | None) -> dict:
        iid, folder = inst["id"], Path(inst["path"])
        if old and packsvc.options(inst).get("backup", True):
            self.pm.log(iid, _t("[panel] Güncellemeden önce sunucunun yedeği alınıyor…"))
            job = self.backups.ensure_create_job({**(get_instance(iid) or inst), "installed_pack": old}, "full", packsvc.UPDATE_NOTE)
            await self._follow(iid, job)
            if job.status == "error":
                raise ProcessError(_t("Yedek alınamadığı için güncelleme yapılmadı: {error}", error=job.error))
            plan["backup"] = job.result["file"]
            self.backups.prune(inst, packsvc.UPDATE_NOTE, packsvc.KEEP_UPDATE_BACKUPS)
        else:
            plan["backup"] = None
        upd = {"mc_version": plan["mc_version"], "loader": plan["loader"]}
        if any(inst.get(k) != v for k, v in upd.items()):
            self.pm.log(iid, _t("[panel] {l2} {mc2} → {loader} {mc} geçişi yapılıyor.", l2=inst.get("loader"), mc2=inst.get("mc_version"),
                                loader=plan["loader"], mc=plan["mc_version"]))
            (folder / INFO_FILE).unlink(missing_ok=True)
            if plan["loader"] not in ("forge", "neoforge"):
                upd.update(launch_type="jar", jar_file="server.jar", args_file=None)
            if (inst.get("launch_type") or "jar") == "jar":
                (folder / inst["jar_file"]).unlink(missing_ok=True)
        update_instance(iid, java_major=inst.get("java_major"), **upd)
        return {**inst, **upd}

    async def _apply_pack(self, inst: dict, plan: dict, old: dict | None) -> dict:
        iid, pm = inst["id"], self.pm
        pm.log(iid, _t('[panel] {title} dosyaları kuruluyor…', title=plan['title']))
        job = self.packs.ensure_apply_job(inst, plan, old)
        await self._follow(iid, job)
        if job.status == "error":
            raise ProcessError(_t('Paket kurulamadı: {error}', error=job.error))
        r = job.result
        warnings = r.get("warnings", [])
        for w in warnings[:20]:
            pm.log(iid, _t('[panel] Uyarı: {w}', w=w))
        if len(warnings) > 20:
            pm.log(iid, _t("[panel] {n} uyarı daha var; tamamı Paket penceresinde.", n=len(warnings) - 20))
        pm.log(iid, _t('[panel] {title} {v} kuruldu: {files} dosya, {overrides} ayar dosyası.', title=plan['title'], v=plan["version_number"], files=r['files'], overrides=r['overrides']))
        if r["skipped"]:
            pm.log(iid, _t("[panel] {n} içerik sunucuya kurulmadı; nedenleri Paket penceresinde.", n=r["skipped"]))
        if r["removed"]:
            pm.log(iid, _t("[panel] Pakette artık olmayan {n} mod kaldırıldı: {names}", n=len(r["removed"]), names=", ".join(r["removed"][:8]) + ("…" if len(r["removed"]) > 8 else "")))
        if r["kept_config"]:
            pm.log(iid, _t("[panel] Değiştirdiğin {n} ayar dosyası korundu.", n=r["kept_config"]))
        if r["saved_config"]:
            pm.log(iid, _t("[panel] Paket, değiştirdiğin {n} ayar dosyasını yeniledi; eski halleri {d} klasöründe.", n=r["saved_config"], d=r["old_config"]))
        update_instance(iid, pack_options=None)
        pm.emit(iid, {"type": "pack_installed"})
        return {**inst, "pack_options": None}

    async def _prepare(self, inst: dict, *, start: bool, force_jar: bool = False, force_mods: bool = False) -> None:
        iid, pm = inst["id"], self.pm
        try:
            pm.emit(iid, {"type": "clear"})
            if note := self._notes.pop(iid, None):
                pm.log(iid, note)
                pm.emit(iid, {"type": "meta", "java_major": int(inst["java_major"])})   # sayfa başlığındaki Java bilgisi

            plan, old, pin = None, None, None
            if packsvc.needs_install(inst):                    # 1) paket: dosya listesi + indirme (sunucuya henüz dokunulmaz)
                inst, plan, old = await self._stage_pack(inst)
                pin = plan["loader_version"] or None

            major = inst.get("java_major")
            if major and not self.java.find(major):
                pm.log(iid, _t('[panel] Java {major} kurulu değil, indiriliyor…', major=major))
                job = self.java.ensure_job(major)
                await self._follow(iid, job)
                if job.status == "error":
                    raise ProcessError(_t('Java {major} kurulamadı: {error}', major=major, error=job.error))
                if not self.java.find(major):
                    raise ProcessError(_t('Java {major} kurulumu tamamlandı ama bulunamadı.', major=major))
                pm.log(iid, _t('[panel] Java {major} hazır.', major=major))

            if plan:                                           # 3) güncellemeden önce tam yedek, sonra varsa sürüm geçişi
                inst = await self._before_pack(inst, plan, old)

            mgr = self._installer(inst)
            if mgr and self._needs_loader(inst, force_jar, pin):
                name, v = inst["loader"].capitalize(), inst["mc_version"]
                pm.log(iid, _t('[panel] {name} {v} indiriliyor…', name=name, v=v))
                job = mgr.ensure_cached_job(v, pin)
                await self._follow(iid, job)
                if job.status == "error":
                    raise ProcessError(_t('{name} indirilemedi: {error}', name=name, error=job.error))
                info = job.result
                if getattr(mgr, "kind", "jar") == "installer":
                    pm.log(iid, _t('[panel] {label} kuruluyor (internetten dosyalar iner, birkaç dakika sürebilir)…', label=info['label']))
                    ij = mgr.ensure_install_job(iid, info, Path(inst["path"]), self._with_java(inst)["java_path"])
                    await self._follow(iid, ij)
                    if ij.status == "error":
                        raise ProcessError(_t('{name} kurulamadı: {error}', name=name, error=ij.error))
                    update_instance(iid, **ij.result["db"])
                    inst = {**inst, **ij.result["db"]}
                    pm.log(iid, _t('[panel] {label} kuruldu.', label=info['label']))
                else:
                    await asyncio.to_thread(mgr.install, info, Path(inst["path"]), inst["jar_file"])
                    pm.log(iid, _t('[panel] {label} → {jar_file} hazır.', label=info['label'], jar_file=inst['jar_file']))
                if not info["stable"]:
                    pm.log(iid, _t("[panel] Uyarı: bu sürüm için kararlı (STABLE) build yok; deneysel build kullanıldı."))
                if inst["loader"] == "fabric":
                    pm.log(iid, _t("[panel] Not: Fabric ilk açılışta Minecraft sunucusunu ve kütüphaneleri indirir, bu biraz sürer."))

            if plan:                                           # 5) dosyaları yerine koy
                inst = await self._apply_pack(inst, plan, old)

            _, mod_list = self._profile_mods(inst)
            if mod_list and (force_mods or self._needs_mods(inst)):
                paper = inst["loader"] == "paper"
                pm.log(iid, (_t("[panel] Modrinth'ten {n} eklenti (ve bağımlılıkları) kuruluyor…", n=len(mod_list)) if paper
                             else _t("[panel] Modrinth'ten {n} mod (ve bağımlılıkları) kuruluyor…", n=len(mod_list))))
                job = self.mods.ensure_install_job(iid, Path(inst["path"]), inst["mc_version"], inst["loader"], mod_list)
                await self._follow(iid, job)
                if job.status == "error":
                    raise ProcessError((_t('Eklentiler kurulamadı: {error}', error=job.error) if paper else _t('Modlar kurulamadı: {error}', error=job.error)))
                for w in job.result.get("warnings", []):
                    pm.log(iid, _t('[panel] Uyarı: {w}', w=w))
                pm.log(iid, (_t('[panel] {count} eklenti hazır.', count=job.result['count']) if paper else _t('[panel] {count} mod hazır.', count=job.result['count'])))

            pm.emit(iid, {"type": "progress_end"})
            if start:
                await self._launch(inst)
            else:
                pm.set_status(iid, "stopped")
        except asyncio.CancelledError:
            pm.emit(iid, {"type": "progress_end"})
            pm.log(iid, _t("[panel] Hazırlık iptal edildi."))
            pm.set_status(iid, "stopped")
            raise
        except ProcessError as e:
            pm.emit(iid, {"type": "progress_end"})
            pm.notify_error(iid, str(e))
            pm.set_status(iid, "stopped")
        except Exception as e:                                 # beklenmeyen hata: sunucu "hazırlanıyor"da takılı kalmasın
            log.exception("sunucu %s hazırlanamadı", iid)
            pm.emit(iid, {"type": "progress_end"})
            pm.notify_error(iid, _t('Beklenmeyen hata: {e}', e=e))
            pm.set_status(iid, "stopped")
        finally:
            self._prep.pop(iid, None)

    # ---------- durdur / öldür / yeniden başlat ----------
    async def stop(self, iid: int, timeout: int = 60) -> None:
        task = self._prep.get(iid)
        if task and not task.done() and self.pm.status(iid) == "preparing":        # hazırlık sırasında "Durdur" = iptal
            task.cancel()
            await asyncio.wait({task})
            return
        await self.pm.stop(iid, timeout)

    async def kill(self, iid: int) -> None:
        task = self._prep.get(iid)
        if task and not task.done() and self.pm.status(iid) == "preparing":
            await self.stop(iid)
            return
        await self.pm.kill(iid)

    async def restart(self, inst: dict) -> None:
        iid = inst["id"]
        await self.stop(iid)
        for _ in range(100):                     # süreç bitti ama "durdu" durumu bir an sonra yazılıyor: bekle
            if self.pm.status(iid) in ("stopped", "crashed"):
                break
            await asyncio.sleep(0.1)
        await self.start(inst)

    async def shutdown(self) -> None:
        for iid, t in list(self._prep.items()):
            if self.pm.status(iid) == "preparing":     # süreci açılmakta olan sunucu yarıda bırakılmaz (sahipsiz kalırdı)
                t.cancel()
        if self._prep:
            await asyncio.wait(list(self._prep.values()))
