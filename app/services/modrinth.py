"""Tek tek mod / eklenti kurulumu: Modrinth (API v2, anahtar gerekmez), CurseForge (curseforge.py) ve elle yükleme.

Her istenen proje için: sunucuyu destekliyor mu (client-only ise atlanır) → seçilen Minecraft sürümü ve
yükleyiciye uygun en yeni kararlı sürüm → gerekli (required) bağımlılıklar da aynı şekilde → dosya SHA-512
ile doğrulanarak mods/ (Paper'da plugins/) klasörüne indirilir.
Bulunamayan / uygun sürümü olmayan mod uyarıyla atlanır; indirme veya doğrulama hatası kurulumu durdurur.
Yalnızca panelin kurduğu dosyalar (.vulu-mods.json'da kayıtlı) güncellenir/silinir; senin eklediğin dosyalara dokunulmaz.
"""
import asyncio
import json
import re
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

import httpx

from .download import download_file
from .http import new_client
from .jobs import Job, JobError, JobManager
from .modcheck import jar_ids, jar_index, jar_is_client_only
from .packcore import PackError, file_hash, read_pack_info, write_json
from ..i18n import _t

MANIFEST = ".vulu-mods.json"
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
FILENAME = re.compile(r"^(?!\.)[^\\/:*?\"<>|\x00-\x1f]{1,150}\.jar$")              # klasör ayracı ve Windows'un yasak harfleri yok
FILENAME_ANY = re.compile(r"^(?!\.)[^\\/:*?\"<>|\x00-\x1f]{1,150}\.jar(\.disabled)?$")
CF_KEY = re.compile(r"^cf:\d{1,10}$")                                               # .vulu-mods.json'da CurseForge projeleri
LOADER_FILTER = {"paper": ["paper", "spigot", "bukkit"], "fabric": ["fabric"], "forge": ["forge"], "neoforge": ["neoforge"]}
TARGET_DIR = {"paper": "plugins"}                 # diğerleri: mods
MAX_MODS = 200


class ModrinthError(PackError):
    pass


class _NotFound(ModrinthError):
    pass


def read_mods_info(folder: Path) -> dict | None:
    try:
        return json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def target_dir(loader: str) -> str:
    return TARGET_DIR.get(loader, "mods")


class ModManager:
    def __init__(self, api_base: str, cdn_hosts: list[str], jobs: JobManager, cf=None) -> None:
        self.api, self.cdn, self.jobs = api_base.rstrip("/"), set(cdn_hosts), jobs
        self.cf = cf                                                                  # CurseForge (curseforge.py)

    async def _get(self, path: str, params: dict | None = None):
        try:
            async with new_client() as c:
                r = await c.get(self.api + path, params=params)
        except httpx.HTTPError:
            raise ModrinthError(_t("Modrinth'e ulaşılamadı. İnternet bağlantını kontrol et."))
        if r.status_code == 404:
            raise _NotFound(_t("bulunamadı"))
        if r.status_code == 429:
            raise ModrinthError(_t("Modrinth istek sınırına takıldı. Birkaç dakika sonra tekrar dene."))
        try:
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            raise ModrinthError(_t("Modrinth yanıtı okunamadı."))

    async def _post(self, path: str, body: dict):
        try:
            async with new_client() as c:
                r = await c.post(self.api + path, json=body)
        except httpx.HTTPError:
            raise ModrinthError(_t("Modrinth'e ulaşılamadı. İnternet bağlantını kontrol et."))
        if r.status_code == 429:
            raise ModrinthError(_t("Modrinth istek sınırına takıldı. Birkaç dakika sonra tekrar dene."))
        try:
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            raise ModrinthError(_t("Modrinth yanıtı okunamadı."))

    async def client_only(self, projects: set[str] = frozenset(), sha1s: set[str] = frozenset()) -> set[str]:
        """Verilenlerden sunucuda çalışmayanlar (server_side=unsupported): proje kimlikleri ve dosya sha1'leri.
        Modrinth'e ulaşılamazsa boş döner: bilinmeyen mod kurulur, jar'ın kendi bildirimi ayrıca denetlenir."""
        ids, by_sha = {p for p in projects if p}, {}
        hashes = sorted(h for h in sha1s if len(h) == 40)
        try:
            for i in range(0, len(hashes), 200):
                d = await self._post("/version_files", {"hashes": hashes[i:i + 200], "algorithm": "sha1"})
                by_sha.update({h: str(v["project_id"]) for h, v in d.items() if isinstance(v, dict) and v.get("project_id")})
            unsupported, todo = set(), sorted(ids | set(by_sha.values()))
            for i in range(0, len(todo), 100):
                unsupported |= {p["id"] for p in await self._get("/projects", {"ids": json.dumps(todo[i:i + 100])}) if p.get("server_side") == "unsupported"}
        except (ModrinthError, AttributeError, KeyError, TypeError):
            return set()
        return (ids & unsupported) | {h for h, p in by_sha.items() if p in unsupported}

    async def resolve(self, slugs: list[str], mc: str, loader: str) -> tuple[list[dict], list[str]]:
        loaders = LOADER_FILTER.get(loader)
        if not loaders:
            raise ModrinthError(_t("Bu yükleyici için Modrinth kurulumu desteklenmiyor."))
        resolved: dict[str, dict] = {}
        skipped: set[str] = set()
        warnings: list[str] = []
        queue: list[tuple[str, str | None]] = [(s, None) for s in slugs]
        while queue:
            key, pinned = queue.pop(0)
            if len(resolved) >= MAX_MODS:
                raise ModrinthError(_t('Çok fazla mod (en fazla {MAX_MODS}).', MAX_MODS=MAX_MODS))
            try:
                proj = await self._get(f"/project/{key}")
            except _NotFound:
                warnings.append(_t("'{key}' Modrinth'te bulunamadı, atlandı.", key=key))
                continue
            pid, title = proj["id"], proj.get("title", key)
            if pid in resolved or pid in skipped:
                continue
            if proj.get("project_type") not in ("mod", "plugin"):
                skipped.add(pid)
                warnings.append(_t('{title} bir mod/eklenti değil, atlandı.', title=title))
                continue
            if proj.get("server_side") == "unsupported":
                skipped.add(pid)
                warnings.append(_t('{title} yalnızca istemci modu, sunucuya kurulmadı.', title=title))
                continue
            ver = None
            if pinned:                                     # bağımlılık belirli bir sürüm istiyorsa onu dene
                try:
                    v = await self._get(f"/version/{pinned}")
                    if mc in v.get("game_versions", []) and set(loaders) & set(v.get("loaders", [])):
                        ver = v
                except _NotFound:
                    pass
            if ver is None:
                vs = await self._get(f"/project/{pid}/version",
                                     {"loaders": json.dumps(loaders), "game_versions": json.dumps([mc])})
                if not vs:
                    skipped.add(pid)
                    warnings.append(_t('{title} için {mc}/{loader} sürümü yok, atlandı.', title=title, mc=mc, loader=loader))
                    continue
                ver = next((v for v in vs if v.get("version_type") == "release"), vs[0])
            files = ver.get("files") or []
            f = next((x for x in files if x.get("primary")), files[0] if files else None)
            if not f or not FILENAME.match(f.get("filename", "")):
                raise ModrinthError(_t('{title}: geçersiz dosya adı.', title=title))
            url = f.get("url", "")
            if urlparse(url).scheme not in ("https", "http") or (urlparse(url).hostname or "") not in self.cdn:
                raise ModrinthError(_t("{title}: beklenmeyen indirme adresi reddedildi.", title=title))
            resolved[pid] = {
                "slug": proj.get("slug", key), "title": title, "project_id": pid, "version_id": ver["id"],
                "version": ver.get("version_number", ""), "filename": f["filename"], "url": url,
                "sha512": (f.get("hashes") or {}).get("sha512", ""), "sha1": (f.get("hashes") or {}).get("sha1", ""),
                "size": int(f.get("size") or 0),
            }
            for d in ver.get("dependencies", []):
                if d.get("dependency_type") == "required" and d.get("project_id") and d["project_id"] not in resolved:
                    queue.append((d["project_id"], d.get("version_id")))
        return list(resolved.values()), warnings

    def ensure_install_job(self, iid: int, folder: Path, mc: str, loader: str, slugs: list[str]) -> Job:
        return self.jobs.start("mods", _t("Modrinth eklentileri kuruluyor") if loader == "paper" else _t("Modrinth modları kuruluyor"), f"mods-{iid}",
                               lambda j: self._install(j, folder, mc, loader, slugs))

    # ---------- ortak yardımcılar ----------
    @staticmethod
    def _unlink(target: Path, fn: str) -> None:
        if FILENAME.match(fn):
            for name in (fn, fn + ".disabled"):
                (target / name).unlink(missing_ok=True)

    @staticmethod
    def _cf_entry(r: dict) -> dict:
        """CurseForge kaydı → bu modülün kurulum kaydı."""
        return {"slug": r["slug"], "title": r["title"], "project_id": f"cf:{r['mod_id']}", "version_id": str(r["file_id"]), "version": r["version"],
                "filename": PurePosixPath(r["path"]).name, "urls": r["urls"], "sha512": r["sha512"], "sha1": r["sha1"], "size": r["size"],
                "source": "curseforge", "page": r.get("page", "")}

    async def _fetch(self, job: Job, target: Path, entries: list[dict], old_mods: dict, guard: bool = False, root: bool = True) -> tuple[list[dict], list[str]]:
        """Dosyaları indirir → (kurulan kayıtlar, uyarılar). `guard`: aynı mod başka bir dosyayla zaten kuruluysa ikinci kez
        konmaz (iki kopya sunucuyu açtırmaz) ve yalnızca istemcide çalışan jar kurulmaz. `root`: ilk kayıt istenen modun kendisi."""
        n, done, notes = max(len(entries), 1), [], []
        have = await asyncio.to_thread(jar_index, target) if guard else {}
        for i, e in enumerate(entries):
            dest, dis = target / e["filename"], target / (e["filename"] + ".disabled")
            prev = old_mods.get(e["project_id"], {})
            if prev.get("version_id") == e["version_id"] and (dest.is_file() or dis.is_file()):
                job.update(5 + 90 * (i + 1) / n, "download", f"[{i + 1}/{len(entries)}] " + _t("{title} zaten kurulu", title=e['title']))
                done.append(e)
                continue
            part = target / f".{uuid.uuid4().hex}.part"
            try:
                urls = e.get("urls") or [e["url"]]
                for k, url in enumerate(urls):
                    try:
                        await download_file(job, url, part, expected_sha512=e["sha512"], expected_sha1="" if e["sha512"] else e["sha1"],
                                            size_hint=e["size"], start_pct=5 + 90 * i / n, span_pct=90 / n, label=f"[{i + 1}/{len(entries)}] {e['title']}")
                        break
                    except JobError:
                        if k == len(urls) - 1:
                            raise
                if guard:
                    mine = {e["filename"], prev.get("filename")}
                    twin = next((f for mid in await asyncio.to_thread(jar_ids, part) for f in have.get(mid, []) if f.removesuffix(".disabled") not in mine), None)
                    client = await asyncio.to_thread(jar_is_client_only, part)
                    if twin or client:
                        msg = (_t("{title} zaten kurulu ({file}).", title=e["title"], file=twin) if twin
                               else _t('{title} yalnızca istemci modu, sunucuya kurulmadı.', title=e["title"]))
                        if root and i == 0:
                            raise JobError(msg)
                        notes += [] if twin else [msg]
                        continue
                part.replace(dest)
                dis.unlink(missing_ok=True)
            finally:
                part.unlink(missing_ok=True)
            if prev.get("filename") and prev["filename"] != e["filename"]:     # eski sürümü (panel kurmuşsa) kaldır
                self._unlink(target, prev["filename"])
            done.append(e)
        return done, notes

    @staticmethod
    def _entry_meta(e: dict) -> dict:
        m = {k: e[k] for k in ("slug", "title", "version_id", "version", "filename", "sha512")}
        return {**m, "sha1": e["sha1"], "source": "curseforge"} if e.get("source") == "curseforge" else m

    @staticmethod
    def _pending(manual: list[dict], roots: set[str]) -> list[dict]:
        """Yapımcısı başka programlara indirtmeyen dosyalar: kullanıcı yükleyene kadar .vulu-mods.json'da bekler."""
        out = [{**ModManager._cf_entry(r), "page": r["page"]} for r in manual]
        for e in out:
            e.pop("urls")
            e["root"] = e["project_id"] in roots
        return out

    # ---------- profil modlarını kur / güncelle ----------
    async def _install(self, job: Job, folder: Path, mc: str, loader: str, slugs: list[str]) -> dict:
        job.update(1, "resolve", _t("Mod sürümleri aranıyor…"))
        old = read_mods_info(folder) or {}
        old_mods = old.get("mods", {})
        extra = [x for x in old.get("extra", []) if SLUG.match(x)]            # tarayıcıdan eklenenler korunur
        cf_roots = [x for x in old.get("extra", []) if CF_KEY.match(x)]
        try:
            entries, warnings = await self.resolve(list(dict.fromkeys(slugs + extra)), mc, loader)
        except ModrinthError as e:
            raise JobError(str(e))
        cf_old = {k: m for k, m in old_mods.items() if CF_KEY.match(k)}
        cf_keep, pending = dict(cf_old), old.get("manual", [])
        if cf_roots and (old.get("mc"), old.get("loader")) != (mc, loader):  # sürüm değişti: CurseForge modları da yeniden seçilir
            if self.cf and self.cf.ready:
                files, manual, notes = await self._resolve_cf(cf_roots, mc, loader, old_mods)
                entries += [self._cf_entry(f) for f in files]
                cf_keep, pending = {}, self._pending(manual, set(cf_roots))
                warnings += notes
            else:
                warnings.append(_t("CurseForge modları güncellenemedi: panel bir vulu hesabına bağlı değil. Dosyalar olduğu gibi bırakıldı."))
        target = folder / target_dir(loader)
        target.mkdir(parents=True, exist_ok=True)
        await self._fetch(job, target, entries, old_mods)
        keep = {e["filename"] for e in entries} | {m.get("filename") for m in cf_keep.values()}
        for m in old_mods.values():                      # yalnızca panelin eskiden kurduğu, artık gerekmeyen dosyalar
            if m.get("filename") not in keep:
                self._unlink(target, m.get("filename", ""))
        write_json(folder / MANIFEST, {
            "requested": sorted(slugs), "extra": extra + cf_roots, "mc": mc, "loader": loader, "warnings": warnings,
            "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"), "manual": pending,
            "mods": {**cf_keep, **{e["project_id"]: self._entry_meta(e) for e in entries}},
        })
        return {"count": len(entries), "warnings": warnings}

    async def _resolve_cf(self, roots: list[str], mc: str, loader: str, old_mods: dict) -> tuple[list[dict], list[dict], list[str]]:
        files, manual, notes = {}, {}, []
        for key in roots:
            try:
                f, m, w = await self.cf.resolve_mod(key[3:], mc, loader)
            except PackError as e:
                notes.append(f"{old_mods.get(key, {}).get('title', key)}: {e}")
                continue
            files.update({x["mod_id"]: x for x in f})
            manual.update({x["mod_id"]: x for x in m})
            notes += w
        return list(files.values()), list(manual.values()), notes

    # ---------- mod tarayıcı: arama ----------
    async def search(self, query: str, mc: str, loader: str, offset: int = 0, limit: int = 20) -> dict:
        cat = LOADER_FILTER.get(loader)
        if not cat:
            raise ModrinthError(_t("Bu yükleyici için mod araması desteklenmiyor."))
        ptype = ["project_type:mod", "project_type:plugin"] if loader == "paper" else ["project_type:mod"]
        facets = [ptype, [f"versions:{mc}"], [f"categories:{loader}"], ["server_side:required", "server_side:optional"]]
        data = await self._get("/search", {"query": query[:100], "facets": json.dumps(facets), "limit": limit, "offset": offset,
                                           "index": "relevance" if query.strip() else "downloads"})
        hits = []
        for h in data.get("hits", []):
            if not SLUG.match(str(h.get("slug", ""))):
                continue
            icon = str(h.get("icon_url") or "")
            ih = urlparse(icon).hostname or ""
            hits.append({
                "project_id": str(h.get("project_id", "")), "slug": h["slug"], "title": str(h.get("title", ""))[:100],
                "description": str(h.get("description", ""))[:300], "downloads": int(h.get("downloads") or 0),
                "server_side": h.get("server_side"), "author": str(h.get("author", ""))[:50],
                "icon": icon if icon.startswith("https://") and (ih == "modrinth.com" or ih.endswith(".modrinth.com")) else "",
                "url": f"https://modrinth.com/{h.get('project_type', 'mod')}/{h['slug']}",
            })
        return {"hits": hits, "total": int(data.get("total_hits") or 0), "next": offset + len(data.get("hits", []))}

    # ---------- mod tarayıcı: tek mod ekle ----------
    def ensure_add_job(self, iid: int, folder: Path, mc: str, loader: str, slug: str, source: str = "modrinth", title: str = "") -> Job:
        return self.jobs.start("mods", _t('{title} kuruluyor', title=title or slug), f"mods-{iid}",
                               lambda j: self._add(j, folder, mc, loader, slug, source))

    async def _add(self, job: Job, folder: Path, mc: str, loader: str, slug: str, source: str) -> dict:
        job.update(1, "resolve", _t("Sürüm aranıyor…"))
        manual: list[dict] = []
        try:
            if source == "curseforge":
                files, manual, warnings = await self.cf.resolve_mod(slug, mc, loader)
                root = f"cf:{slug}"
                client = await self.client_only(sha1s={f["sha1"] for f in files + manual})
                if any(f"cf:{f['mod_id']}" == root and f["sha1"] in client for f in files + manual):
                    raise JobError(_t('{title} yalnızca istemci modu, sunucuya kurulmadı.', title=(files + manual)[0]["title"]))
                entries = [self._cf_entry(f) for f in files if f["sha1"] not in client]
                manual = [f for f in manual if f["sha1"] not in client]
            else:
                entries, warnings = await self.resolve([slug], mc, loader)
                root = entries[0]["slug"] if entries else ""
        except PackError as e:
            raise JobError(str(e))
        if not entries and not manual:
            raise JobError(warnings[0] if warnings else _t("Uygun sürüm bulunamadı."))
        target = folder / target_dir(loader)
        target.mkdir(parents=True, exist_ok=True)
        info = read_mods_info(folder) or {"requested": [], "extra": [], "mods": {}}
        waiting = self._pending(manual, {root})
        waiting = [m for m in waiting if not self._have_sha1(target, m)]
        by_hand = any(m["root"] for m in waiting)                   # istenen mod elle yüklenecek: indirilenlerin hepsi bağımlılık
        done, notes = await self._fetch(job, target, entries, info.get("mods", {}), guard=True, root=not by_hand)
        for e in done:
            info.setdefault("mods", {})[e["project_id"]] = self._entry_meta(e)
        if root not in info.setdefault("extra", []) and not by_hand:
            info["extra"].append(root)
        ids = {m["project_id"] for m in waiting}
        info["manual"] = [m for m in info.get("manual", []) if m["project_id"] not in ids] + waiting
        info.update(mc=mc, loader=loader, installed_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        write_json(folder / MANIFEST, info)
        return {"count": len(done), "warnings": warnings + notes, "title": done[0]["title"] if done else waiting[0]["title"] if waiting else "",
                "manual": len(waiting)}

    @staticmethod
    def _have_sha1(target: Path, e: dict) -> bool:
        return any(p.is_file() and p.stat().st_size == e["size"] and file_hash(p) == e["sha1"] for p in target.iterdir()) if e.get("size") else False

    # ---------- elle yükleme ----------
    def accept_upload(self, folder: Path, loader: str, tmp: Path, filename: str) -> dict:
        """Yüklenen jar'ı modlar klasörüne koyar. CurseForge'dan elle indirilmesi beklenen bir dosyaysa kaydı da tamamlanır."""
        if not zipfile.is_zipfile(tmp):
            raise ModrinthError(_t("{name}: geçerli bir jar dosyası değil.", name=filename[:80]))
        target = folder / target_dir(loader)
        target.mkdir(parents=True, exist_ok=True)
        info = read_mods_info(folder) or {"requested": [], "extra": [], "mods": {}}
        sha1 = file_hash(tmp)
        want = next((m for m in info.get("manual", []) if m["sha1"] == sha1), None)
        name = want["filename"] if want else filename
        if not FILENAME.match(name):
            raise ModrinthError(_t("Geçersiz dosya adı."))
        old = info.get("mods", {}).get(want["project_id"], {}).get("filename") if want else None
        if name != old and ((target / name).exists() or (target / f"{name}.disabled").exists()):
            raise ModrinthError(_t("{name}: aynı adlı bir dosya zaten var.", name=name))
        have, twins = jar_index(target), []
        for mid in jar_ids(tmp):
            twins += [f for f in have.get(mid, []) if f.removesuffix(".disabled") != old and f not in twins]
        tmp.replace(target / name)
        if want:
            if old and old != name:
                self._unlink(target, old)
            info["manual"] = [m for m in info["manual"] if m is not want]
            info.setdefault("mods", {})[want["project_id"]] = self._entry_meta(want)
            if want.get("root") and want["project_id"] not in info.setdefault("extra", []):
                info["extra"].append(want["project_id"])
            write_json(folder / MANIFEST, info)
        return {"file": name, "title": want["title"] if want else name, "matched": bool(want), "same_mod": twins[:3], "client_only": jar_is_client_only(target / name)}

    def drop_manual(self, folder: Path) -> None:
        info = read_mods_info(folder)
        if info and info.pop("manual", None):
            write_json(folder / MANIFEST, info)

    # ---------- kurulu modlar ----------
    def installed_list(self, folder: Path, loader: str) -> list[dict]:
        target = folder / target_dir(loader)
        info = read_mods_info(folder) or {}
        by_file = {m["filename"]: (k, m) for k, m in info.get("mods", {}).items()}
        extra, req = set(info.get("extra", [])), set(info.get("requested", []))
        owned = {k.lower(): v for k, v in ((read_pack_info(folder) or {}).get("owned") or {}).items()} if target.name == "mods" else {}
        out = []
        if target.is_dir():
            for p in sorted(target.iterdir(), key=lambda x: x.name.lower()):
                if not p.is_file() or not FILENAME_ANY.match(p.name):
                    continue
                enabled = not p.name.endswith(".disabled")
                base = p.name if enabled else p.name[:-9]
                key, m = by_file.get(base, ("", None))
                pk = None if m else owned.get(f"mods/{base}".lower())
                kind = ("manual" if not m and pk is None else "pack" if not m else "added" if m["slug"] in extra or key in extra
                        else "profile" if m["slug"] in req else "dependency")
                source = {"manual": _t("elle"), "pack": _t("paket"), "added": _t("eklenen"), "profile": _t("profil"), "dependency": _t("bağımlılık")}[kind]
                out.append({"file": p.name, "enabled": enabled, "title": m["title"] if m else (pk or {}).get("t") or base,
                            "version": m["version"] if m else (pk or {}).get("v") or "", "source": source, "kind": kind, "size": p.stat().st_size,
                            "origin": "CurseForge" if CF_KEY.match(key) else "Modrinth" if m else ""})
        return sorted(out, key=lambda x: x["title"].lower())

    @staticmethod
    def _checked(folder: Path, loader: str, filename: str) -> tuple[Path, Path]:
        if not FILENAME_ANY.match(filename):
            raise ModrinthError(_t("Geçersiz dosya adı."))
        target = folder / target_dir(loader)
        p = target / filename
        if p.resolve().parent != target.resolve() or not p.is_file():
            raise ModrinthError(_t("Dosya bulunamadı."))
        return target, p

    def set_enabled(self, folder: Path, loader: str, filename: str, enabled: bool) -> None:
        target, p = self._checked(folder, loader, filename)
        base = filename[:-9] if filename.endswith(".disabled") else filename
        dest = target / (base if enabled else base + ".disabled")
        if dest == p:
            return
        if dest.exists():
            raise ModrinthError(_t("Aynı adlı bir dosya zaten var."))
        p.rename(dest)

    def remove(self, folder: Path, loader: str, filename: str) -> None:
        target, p = self._checked(folder, loader, filename)
        base = filename[:-9] if filename.endswith(".disabled") else filename
        p.unlink()
        info = read_mods_info(folder)
        if info:
            for pid, m in list(info.get("mods", {}).items()):
                if m.get("filename") == base:
                    del info["mods"][pid]
                    info["extra"] = [x for x in info.get("extra", []) if x not in (m.get("slug"), pid)]
            write_json(folder / MANIFEST, info)
