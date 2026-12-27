"""Mod paketi kurulum motoru: vulu Packs, Modrinth, CurseForge ve FTB paketlerinin ortak yolu.

Kaynak modüller (vulupacks, modpack, curseforge, ftb) bir "plan" üretir; bu modül planı sunucu klasörüne uygular:

  plan = {provider, slug, title, version_id, version_number, mc_version, loader, loader_version, icon,
          files:    [{path, urls, sha1, sha512, size, title, project, version}],
          manual:   [{path, page, sha1, size, title, project}],      # yapımcısı başka programlara indirtmeyen dosyalar
          skipped:  [{title, reason, project}],                      # kurulmayanlar ve nedeni (REASONS)
          overrides:[{zip, prefix}], warnings: [...]}

Uygulama iki aşamalıdır, böylece yarıda kalan indirme çalışan bir sunucuyu bozmaz:
  1. `stage`: bütün dosyalar sağlama toplamıyla doğrulanarak `.vulu-staging/` klasörüne iner. Elle yüklenmesi gereken
     dosyalar da buraya konur (`accept_manual`).
  2. `apply`: her şey hazırsa dosyalar yerlerine taşınır, paketten çıkan modlar kaldırılır, kurulum bilgisi yazılır.

Güncellemede kullanıcının elle eklediği modlara dokunulmaz; elle kapatılmış mod kapalı kalır; kullanıcının değiştirdiği
bir ayar dosyası paket tarafında değişmediyse korunur, değiştiyse kopyası `.vulu-old-config/` içine alınır.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

import httpx

from ..i18n import _t
from . import http
from .jobs import Job, JobError
from .modcheck import jar_is_client_only
from .properties import read_properties, update_properties

MANIFEST = ".vulu-modpack.json"
STAGING = ".vulu-staging"
OLD_CONFIG = ".vulu-old-config"
KEEP_OLD_CONFIG = 3
# Panelin kendi dosyaları ve yükleyicinin klasörleri: paket bunlara yazamaz
DENY_TOP = {".vulu-jar.json", ".vulu-mods.json", ".vulu-modpack.json", ".vulu-pack.json", STAGING, OLD_CONFIG, ".vulu-old-mods",
            "eula.txt", "user_jvm_args.txt", "libraries", "versions", "logs", "crash-reports", ".fabric"}
DENY_EXT = {".exe", ".bat", ".cmd", ".ps1", ".sh", ".dll", ".so", ".dylib", ".msi", ".com", ".scr", ".vbs", ".part"}
# Yalnızca oyuncunun bilgisayarında anlamlı olan klasör ve dosyalar
CLIENT_ONLY_TOP = {"resourcepacks", "shaderpacks", "options.txt", "optionsshaders.txt", "optionsof.txt", "servers.dat", "vulu-pack.json",
                   "instance.json", "fancymenu_data", "screenshots", "saves", "journeymap", "xaero", "schematics", "replay_recordings"}
# Oyuncuların ve sunucu sahibinin verisi: güncellemede paketteki sürüm yazılmaz
KEEP_ON_UPDATE = {"server.properties", "ops.json", "whitelist.json", "banned-players.json", "banned-ips.json", "usercache.json",
                  "server-icon.png"}
BAD_CHARS = re.compile(r'[\x00-\x1f:*?"<>|\\]')
MAX_FILES, MAX_UNZIPPED, MAX_ENTRY, PARALLEL = 30000, 3 * 2**30, 1 * 2**30, 8
_SHA1, _SHA512 = re.compile(r"^[0-9a-f]{40}$"), re.compile(r"^[0-9a-f]{128}$")


class PackError(Exception):
    """Paket kaynağından gelen, kullanıcıya gösterilebilir hata."""


class ManualNeeded(JobError):
    """Paketteki bazı dosyaları kullanıcının yüklemesi gerekiyor."""

    def __init__(self, items: list[dict]) -> None:
        super().__init__(_t("{n} dosyayı elle yüklemen gerekiyor.", n=len(items)))
        self.items = items


def reason_text(reason: str) -> str:
    return {
        "client": _t("Yalnızca oyuncunun bilgisayarında çalışır, sunucuda gerekmez"),
        "resource": _t("Kaynak paketi ya da gölgelendirici; yalnızca oyuncuda kullanılır"),
        "optional": _t("Pakette isteğe bağlı"),
        "host": _t("İndirme adresi izin verilen kaynaklardan değil"),
        "gone": _t("Kaynağından kaldırılmış, indirilemiyor"),
        "hash": _t("Doğrulama bilgisi (sağlama toplamı) yok"),
        "path": _t("Dosya yolu güvenli değil"),
        "user": _t("Sen atladın"),
    }.get(reason, reason)


# ---------------------------------------------------------------- yollar ve özetler
def safe_rel(path: str) -> str | None:
    """Sunucu klasörüne göre güvenli göreli yol ya da None (mutlak, '..', yasaklı klasör/uzantı)."""
    if not isinstance(path, str) or not path or len(path) > 240 or BAD_CHARS.search(path):
        return None
    p = PurePosixPath(path)
    if p.is_absolute() or not p.parts or any(x in ("", ".", "..") for x in p.parts):
        return None
    # Windows adın sonundaki nokta ve boşluğu yok sayar: "eula.txt." aslında eula.txt'dir
    if any(x != x.rstrip(". ") for x in p.parts) or p.parts[0].lower() in DENY_TOP:
        return None
    if p.suffix.lower() in DENY_EXT:
        return None
    return p.as_posix()


def inside(folder: Path, rel: str) -> Path | None:
    dest = (folder / rel).resolve()
    return dest if dest.is_relative_to(folder.resolve()) else None


def is_mod(rel: str) -> bool:
    p = PurePosixPath(rel)
    return p.parts[0].lower() == "mods" and p.suffix.lower() == ".jar"


def host_ok(url: str, hosts: set[str]) -> bool:
    u = urlparse(url if isinstance(url, str) else "")
    return u.scheme in ("http", "https") and (u.hostname or "").lower() in hosts


def file_hash(path: Path, algo: str = "sha1") -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def file_key(f: dict) -> str:
    """Dosyanın içeriğine göre kimliği (hazırlık klasöründeki adı)."""
    return f.get("sha1") or f["sha512"][:64]


def make_file(path: str, urls: list[str], *, sha1: str = "", sha512: str = "", size: int = 0, title: str = "",
              project: str = "", version: str = "") -> dict | None:
    """Doğrulanmış plan kaydı; sağlama toplamı ya da adres yoksa None."""
    sha1, sha512 = str(sha1 or "").lower(), str(sha512 or "").lower()
    sha1, sha512 = sha1 if _SHA1.match(sha1) else "", sha512 if _SHA512.match(sha512) else ""
    if not (sha1 or sha512) or not urls:
        return None
    return {"path": path, "urls": urls, "sha1": sha1, "sha512": sha512, "size": int(size or 0),
            "title": (title or PurePosixPath(path).name)[:100], "project": project, "version": str(version or "")[:80]}


def matches(path: Path, f: dict) -> bool:
    """Diskteki dosya plandaki dosyanın aynısı mı."""
    try:
        if not path.is_file():
            return False
        return file_hash(path, "sha512") == f["sha512"] if f.get("sha512") else file_hash(path) == f["sha1"]
    except OSError:
        return False


# ---------------------------------------------------------------- kurulum bilgisi
def read_pack_info(folder: Path) -> dict | None:
    try:
        d = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def rename_owned(folder: Path, old: str, new: str, version: str | None = None) -> dict | None:
    """Paketin bir modu elle güncellendi: kayıt yeni dosyayı göstermeli, yoksa paket güncellenince eskisi kaldırılamaz ve
    aynı modun iki kopyası kalır. Değişen kaydın eski hâlini döner (geri alma için)."""
    info = read_pack_info(folder) or {}
    owned = info.get("owned") or {}
    key = next((k for k in owned if k.lower() == old.lower()), None)
    if key is None:
        return None
    was = owned.pop(key)
    owned[new] = {**was, "v": was.get("v") or "" if version is None else version}
    write_json(folder / MANIFEST, info)
    return {"path": key, "v": was.get("v") or ""}


def write_json(path: Path, data: dict) -> None:
    """Yarım yazılmış dosya bırakmaz."""
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _skip_file(folder: Path) -> Path:
    return folder / STAGING / "skip.json"


def user_skips(folder: Path, version_id: str) -> set[str]:
    """Kullanıcının bu paket sürümü için "bunlar olmadan devam et" dediği dosyalar."""
    try:
        d = json.loads(_skip_file(folder).read_text(encoding="utf-8"))
        return set(d["keys"]) if d.get("version_id") == version_id else set()
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def add_user_skips(folder: Path, version_id: str, keys: set[str]) -> None:
    (folder / STAGING).mkdir(parents=True, exist_ok=True)
    write_json(_skip_file(folder), {"version_id": version_id, "keys": sorted(user_skips(folder, version_id) | keys)})


def clear_staging(folder: Path) -> None:
    shutil.rmtree(folder / STAGING, ignore_errors=True)


def _key(f: dict) -> str:
    return f.get("project") or f["path"].lower()


class _Present:
    """Sunucudaki jar'lar: aynı içerik başka adla (elle) konmuşsa iki kez kurulmasın."""

    def __init__(self, folder: Path) -> None:
        self.by_hash: dict[str, str] = {}
        self.by_hash512: dict[str, str] = {}
        d = folder / "mods"
        if not d.is_dir():
            return
        for p in sorted(d.iterdir()):
            if not p.is_file() or not p.name.lower().endswith((".jar", ".jar.disabled")):
                continue
            try:
                data = p.read_bytes()
            except OSError:
                continue
            self.by_hash.setdefault(hashlib.sha1(data).hexdigest(), f"mods/{p.name}")
            self.by_hash512.setdefault(hashlib.sha512(data).hexdigest(), f"mods/{p.name}")

    def find(self, f: dict) -> str | None:
        return (self.by_hash512.get(f["sha512"]) if f.get("sha512") else None) or (self.by_hash.get(f["sha1"]) if f.get("sha1") else None)


# ---------------------------------------------------------------- değişiklik özeti
def preview(folder: Path, plan: dict, old: dict | None) -> dict:
    """Güncellemeden önce gösterilecek liste: ne eklenecek, ne kalkacak, ne değişecek."""
    owned = (old or {}).get("owned") or {}
    before = {(v.get("p") or k.lower()): {"path": k, "title": v.get("t") or PurePosixPath(k).name, "version": v.get("v") or "", "h": v.get("h")}
              for k, v in owned.items() if is_mod(k)}
    now = {_key(f): f for f in [*plan["files"], *plan["manual"]] if is_mod(f["path"])}
    keep = {s.get("project") for s in plan["skipped"] if s.get("project") and s["reason"] not in ("client", "resource")}
    added, removed, updated = [], [], []
    for k, f in now.items():
        o = before.get(k)
        if not o:
            added.append(f["title"])
        elif o["h"] != file_key(f) and o["path"] != f["path"]:
            updated.append({"title": f["title"], "from": o["version"] or PurePosixPath(o["path"]).name, "to": f.get("version") or PurePosixPath(f["path"]).name})
        elif o["h"] and o["h"] != file_key(f):
            updated.append({"title": f["title"], "from": o["version"], "to": f.get("version", "")})
    for k, o in before.items():
        if k not in now and k not in keep:
            removed.append(o["title"])
    name = lambda x: (x["title"] if isinstance(x, dict) else x).lower()
    others = sum(1 for f in plan["files"] if not is_mod(f["path"]) and (owned.get(f["path"]) or {}).get("h") != file_key(f))
    return {"added": sorted(added, key=name), "removed": sorted(removed, key=name), "updated": sorted(updated, key=name),
            "other_files": others, "known": bool(owned), "size": sum(f["size"] for f in plan["files"] if (owned.get(f["path"]) or {}).get("h") != file_key(f)),
            "manual": [{"title": m["title"]} for m in plan["manual"]],
            "skipped": [{"title": s["title"], "reason": reason_text(s["reason"])} for s in plan["skipped"]]}


# ---------------------------------------------------------------- 1) hazırlık klasörüne indirme
async def stage(job: Job, folder: Path, plan: dict, lo: float = 2, hi: float = 88) -> None:
    """Plandaki, sunucuda henüz bulunmayan dosyaları doğrulayarak hazırlık klasörüne indirir."""
    if len(plan["files"]) > MAX_FILES:
        raise JobError(_t("Paket çok fazla dosya içeriyor."))
    job.update(lo, "read", _t("Kurulu dosyalar denetleniyor…"))
    root = folder / STAGING
    root.mkdir(parents=True, exist_ok=True)

    def missing() -> list[dict]:
        present, seen, out = _Present(folder), set(), []
        for f in plan["files"]:
            if file_key(f) in seen or matches(folder / f["path"], f) or matches(root / file_key(f), f) or (is_mod(f["path"]) and present.find(f)):
                continue
            seen.add(file_key(f))
            out.append(f)
        return out

    todo = await asyncio.to_thread(missing)
    need = sum(f["size"] for f in todo)
    if need and shutil.disk_usage(folder).free < need * 1.1 + 200 * 2**20:
        raise JobError(_t("Diskte yeterli boş alan yok ({n} MB indirilecek).", n=need // 2**20))
    total, state, sem = max(need, 1), {"n": 0, "bytes": 0}, asyncio.Semaphore(PARALLEL)
    started = time.monotonic()

    def tick(name: str) -> None:
        frac = min(state["bytes"] / total, 1.0) if need else state["n"] / max(len(todo), 1)
        speed = state["bytes"] / max(time.monotonic() - started, 0.001) / 2**20
        job.update(lo + (hi - lo) * frac, "download",
                   _t("[{a}/{b}] {name} — {done} / {total} MB ({speed} MB/sn)", a=state["n"], b=len(todo), name=name,
                      done=f"{state['bytes'] / 2**20:.0f}", total=f"{need / 2**20:.0f}", speed=f"{speed:.1f}"))

    async def one(client: httpx.AsyncClient, f: dict) -> None:
        async with sem:
            name, last = PurePosixPath(f["path"]).name, ""
            part = root / f"{uuid.uuid4().hex}.part"
            try:
                for attempt in range(3):
                    for url in f["urls"]:                       # asıl kaynak, sonra yedek adresler
                        got = 0
                        h1, h5 = hashlib.sha1(), hashlib.sha512()
                        try:
                            headers = plan.get("auth", {}).get(urlparse(url).hostname) if plan.get("auth") else None
                            async with client.stream("GET", url, headers=headers) as r:
                                r.raise_for_status()
                                with open(part, "wb") as out:
                                    async for chunk in r.aiter_bytes(65536):
                                        got += len(chunk)
                                        if got > MAX_ENTRY:
                                            raise JobError(_t('{rel}: dosya çok büyük.', rel=f["path"]))
                                        out.write(chunk); h1.update(chunk); h5.update(chunk)
                                        state["bytes"] += len(chunk)
                                        tick(name)
                        except (httpx.HTTPError, OSError) as e:
                            state["bytes"] -= got
                            last = f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else e.__class__.__name__
                            continue
                        if (not f["sha512"] or h5.hexdigest() == f["sha512"]) and (not f["sha1"] or h1.hexdigest() == f["sha1"]):
                            part.replace(root / file_key(f))
                            state["n"] += 1
                            tick(name)
                            return
                        state["bytes"] -= got
                        last = _t("içerik doğrulanamadı")
                    if attempt < 2:
                        await asyncio.sleep(1.5 * (attempt + 1))
                raise JobError(_t('{title} indirilemedi ({why}). Biraz sonra yeniden dene; inen dosyalar saklandı.', title=f["title"], why=last))
            finally:
                part.unlink(missing_ok=True)

    async with http.new_client() as client:
        tasks = [asyncio.create_task(one(client, f)) for f in todo]
        try:
            for t in asyncio.as_completed(tasks):
                await t
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def missing_manual(folder: Path, plan: dict) -> list[dict]:
    """Kullanıcının hâlâ yüklemesi gereken dosyalar."""
    if not plan["manual"]:
        return []
    skips, present = user_skips(folder, plan["version_id"]), _Present(folder)
    return [m for m in plan["manual"]
            if file_key(m) not in skips and not matches(folder / STAGING / file_key(m), m) and not matches(folder / m["path"], m) and not present.find(m)]


def accept_manual(folder: Path, wanted: list[dict], src: Path) -> dict | None:
    """Yüklenen dosya (adı ne olursa olsun) beklenenlerden biriyse hazırlık klasörüne taşır, eşleşen kaydı döner."""
    m = next((m for m in wanted if matches(src, m)), None)
    if m:
        (folder / STAGING).mkdir(parents=True, exist_ok=True)
        src.replace(folder / STAGING / file_key(m))
    return m


# ---------------------------------------------------------------- 2) yerine koyma
def _world_tops(folder: Path) -> set[str]:
    level = (read_properties(folder / "server.properties").get("level-name", "world").strip() or "world").lower()
    return {level, f"{level}_nether", f"{level}_the_end", "world"}


def _disabled(p: Path) -> Path:
    return p.with_name(p.name + ".disabled")


def apply(folder: Path, plan: dict, old: dict | None, progress=lambda pct, msg: None) -> dict:
    """Hazırlanmış planı sunucuya uygular ve kurulum bilgisini yazar. Yarıda kesilirse yeniden çalıştırılabilir."""
    staging, warnings = folder / STAGING, list(plan.get("warnings") or [])
    prev = (old or {}).get("owned") or {}
    update = bool(old)
    worlds = _world_tops(folder) if update else set()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    skipped = list(plan["skipped"])
    present = _Present(folder)
    owned: dict[str, dict] = {}
    counts = {"files": 0, "overrides": 0, "kept_config": 0, "saved_config": 0}
    skips = user_skips(folder, plan["version_id"])
    prev_by_project = {v["p"]: k for k, v in prev.items() if v.get("p")}

    def protected(rel: str) -> bool:
        top = PurePosixPath(rel).parts[0].lower()
        return update and (rel.lower() in KEEP_ON_UPDATE or (top in worlds and (folder / PurePosixPath(rel).parts[0]).exists()))

    def put(rel: str, digest: str, write) -> bool:
        """Ayar vb. dosyayı yazar; kullanıcının değişikliğini korur. Yazıldıysa True."""
        dest = inside(folder, rel)
        if dest is None:
            warnings.append(_t('Klasör dışına çıkan yol atlandı: {rel}', rel=rel))
            return False
        if protected(rel):
            return False
        if rel == "server.properties" and dest.is_file():       # ilk kurulum: panelin yazdığı ayarlar kalır, paketinkiler eklenir
            tmp = dest.with_name("server.properties.pack")
            try:
                write(tmp)
                have = read_properties(dest)
                update_properties(dest, {k: v for k, v in read_properties(tmp).items() if k not in have})
            except (OSError, ValueError):
                warnings.append(_t("Paketin server.properties ayarları okunamadı, atlandı."))
            finally:
                tmp.unlink(missing_ok=True)
            return True
        was = prev.get(rel) or {}
        if dest.is_file():
            cur = file_hash(dest)
            if cur == digest:
                return False
            if update and was.get("h") and cur != was["h"]:
                if was["h"] == digest:                          # paket bu dosyayı değiştirmemiş: kullanıcınınki kalır
                    counts["kept_config"] += 1
                    return False
            if update and cur != was.get("h"):
                keep = folder / OLD_CONFIG / stamp / rel
                keep.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest, keep)
                counts["saved_config"] += 1
        elif dest.exists():
            warnings.append(_t("{rel}: aynı adlı bir klasör var, atlandı.", rel=rel))
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        try:
            write(tmp)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
        return True

    # --- indirilen ve elle yüklenen dosyalar
    entries = [*plan["files"], *plan["manual"]]
    for i, f in enumerate(entries):
        rel, key = f["path"], file_key(f)
        src, dest = staging / key, inside(folder, rel)
        if dest is None:
            warnings.append(_t('Klasör dışına çıkan yol atlandı: {rel}', rel=rel))
            continue
        if not is_mod(rel):
            if src.is_file():
                digest = file_hash(src)
                put(rel, digest, lambda tmp, s=src: shutil.copyfile(s, tmp))
            elif not dest.is_file():
                raise JobError(_t("{rel}: hazırlanan dosya bulunamadı; kurulumu yeniden başlat.", rel=rel))
            else:
                digest = file_hash(dest)
            owned[rel] = {"h": digest, "p": f.get("project") or ""}
            counts["files"] += 1
            continue
        meta = {"h": key, "p": f.get("project") or "", "t": f["title"], "v": f.get("version") or ""}
        elsewhere = present.find(f) or (rel if matches(dest, f) else None)
        if src.is_file() and jar_is_client_only(src):
            skipped.append({"title": f["title"], "reason": "client", "project": f.get("project") or ""})
            continue
        if elsewhere and not src.is_file():                     # zaten kurulu (belki başka adla ya da kapalı)
            real = elsewhere[:-9] if elsewhere.endswith(".disabled") else elsewhere
            owned[real] = meta
            counts["files"] += 1
            continue
        if not src.is_file():
            if key in skips:
                skipped.append({"title": f["title"], "reason": "user", "project": f.get("project") or ""})
                continue
            raise JobError(_t("{rel}: hazırlanan dosya bulunamadı; kurulumu yeniden başlat.", rel=rel))
        before = prev_by_project.get(f.get("project") or "", rel)
        off = _disabled(folder / before).is_file() or _disabled(dest).is_file()        # kullanıcı bu modu kapatmıştı
        target = _disabled(dest) if off else dest
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target.with_name(target.name + ".part"))
        target.with_name(target.name + ".part").replace(target)
        owned[rel] = meta
        counts["files"] += 1
        if i % 20 == 0:
            progress(90 + 5 * i / max(len(entries), 1), f["title"])

    # --- paketin ayar dosyaları (overrides)
    progress(95, _t("Ayar dosyaları açılıyor…"))
    listed = {f["path"].lower() for f in entries}
    total = n = 0
    for src in plan.get("overrides") or []:
        with zipfile.ZipFile(src["zip"]) as zf:
            for zi in zf.infolist():
                if zi.is_dir() or not zi.filename.startswith(src["prefix"]):
                    continue
                name = zi.filename[len(src["prefix"]):]
                parts = PurePosixPath(name).parts
                if not parts or (src.get("drop_client") and parts[0].lower() in CLIENT_ONLY_TOP):
                    continue
                rel = safe_rel(name)
                if rel is None:
                    warnings.append(_t('Yasaklı/güvensiz ayar dosyası atlandı: {v0}', v0=name[:80]))
                    continue
                total, n = total + zi.file_size, n + 1
                if zi.file_size > MAX_ENTRY or total > MAX_UNZIPPED or n > 50000:
                    raise JobError(_t("Paketin ayar dosyaları çok büyük."))
                data = zf.read(zi)
                digest = hashlib.sha1(data).hexdigest()
                if is_mod(rel):
                    if jar_is_client_only(data):
                        skipped.append({"title": PurePosixPath(rel).name, "reason": "client", "project": ""})
                        continue
                    if rel.lower() in listed or _disabled(folder / rel).is_file():
                        if rel.lower() not in listed:
                            owned[rel] = {"h": digest, "p": ""}
                        continue
                put(rel, digest, lambda tmp, d=data: tmp.write_bytes(d))
                owned[rel] = {"h": digest, "p": ""}
                counts["overrides"] += 1

    # --- paketten çıkanlar. Kurulamadığı için listede olmayan bir mod silinmez.
    progress(98, _t("Paketten çıkan dosyalar kaldırılıyor…"))
    keep = [s for s in skipped if s["reason"] not in ("client", "resource")]
    keep_projects = {s["project"] for s in keep if s.get("project")}
    now, removed = {p.lower() for p in owned} | {s["path"].lower() for s in keep if s.get("path")}, []
    for rel, meta in prev.items():
        if rel.lower() in now or meta.get("p") in keep_projects or safe_rel(rel) is None or protected(rel):
            continue
        path = inside(folder, rel)
        if path is None:
            continue
        if is_mod(rel):
            hit = [p for p in (path, _disabled(path)) if p.is_file()]
            for p in hit:
                p.unlink()
            if hit:
                removed.append(PurePosixPath(rel).name)
        elif path.is_file() and meta.get("h") and file_hash(path) == meta["h"]:
            path.unlink()                                       # kullanıcının değiştirdiği dosya bırakılır

    olds = sorted(p for p in (folder / OLD_CONFIG).iterdir() if p.is_dir()) if (folder / OLD_CONFIG).is_dir() else []
    for p in olds[:-KEEP_OLD_CONFIG]:
        shutil.rmtree(p, ignore_errors=True)
    info = {"v": 2, **{k: plan.get(k) or "" for k in ("provider", "slug", "title", "version_id", "mc_version", "loader", "loader_version", "icon")},
            "version": plan["version_number"], "mc": plan["mc_version"], "files": counts["files"], "overrides": counts["overrides"],
            "skipped": skipped, "warnings": warnings, "owned": owned, "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "previous": {"version": (old or {}).get("version"), "backup": plan.get("backup")} if update else None}
    write_json(folder / MANIFEST, info)
    clear_staging(folder)
    return {"files": counts["files"], "overrides": counts["overrides"], "skipped": len(skipped), "removed": removed, "warnings": warnings,
            "kept_config": counts["kept_config"], "saved_config": counts["saved_config"],
            "old_config": f"{OLD_CONFIG}/{stamp}" if counts["saved_config"] else ""}
