"""Modrinth modpack (.mrpack) kaynağı.

.mrpack = zip: modrinth.index.json (sürüm/yükleyici + dosya listesi: yol, SHA-512, indirme adresi, ortam)
+ overrides/ (+ server-overrides/) ayar klasörleri. Kurulumu packcore yapar; burada paket bulunur, okunur ve
sunucuda çalışmayan (env.server=unsupported) dosyalar ayrılır. Hiçbir betik çalıştırılmaz.
"""
import asyncio
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from ..i18n import _t
from .download import download_file
from .jobs import Job, JobError
from .modrinth import ModrinthError, _NotFound
from .packcore import file_hash, host_ok, make_file, safe_rel

DEP_LOADER = {"fabric-loader": "fabric", "forge": "forge", "neoforge": "neoforge"}
PACK_LOADERS = ("fabric", "forge", "neoforge")
PACK_HOSTS_EXTRA = {"github.com", "raw.githubusercontent.com", "gitlab.com"}          # .mrpack şartnamesinin izin verdikleri
MAX_INDEX = 5 * 2**20
_REL_RE = re.compile(r"^\d+(\.\d+){1,3}$")
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
MC_RE = re.compile(r"^[0-9A-Za-z._+-]{1,40}$")


def mc_range(versions) -> str:
    """Arama sonucundaki Minecraft sürümleri → "1.20.1" ya da "1.19.2–1.20.1" (yalnızca kararlı sürümler).
    Not: Modrinth'in `latest_version` alanı bir sürüm kimliğidir (örn. WMsE2fOj), Minecraft sürümü değildir."""
    rel = [str(v) for v in (versions or []) if isinstance(v, str) and _REL_RE.match(v)]
    if not rel:
        return ""
    rel.sort(key=lambda v: tuple(int(x) for x in v.split(".")))
    return rel[-1] if len(rel) == 1 else f"{rel[0]}–{rel[-1]}"


def modrinth_icon(url) -> str:
    url = str(url or "")
    h = urlparse(url).hostname or ""
    return url if url.startswith("https://") and (h == "modrinth.com" or h.endswith(".modrinth.com")) else ""


class ModrinthPacks:
    provider, name = "modrinth", "Modrinth"

    def __init__(self, cdn_hosts: list[str], cache_dir: Path, mods) -> None:
        self.cdn, self.cache, self.mods = set(cdn_hosts), cache_dir, mods
        self.hosts = self.cdn | PACK_HOSTS_EXTRA

    # ---------- arama / sürüm bilgisi ----------
    async def search(self, query: str, offset: int = 0, limit: int = 20) -> dict:
        facets = [["project_type:modpack"], ["server_side:required", "server_side:optional"],
                  [f"categories:{x}" for x in PACK_LOADERS]]
        data = await self.mods._get("/search", {"query": query[:100], "facets": json.dumps(facets), "limit": limit,
                                                "offset": offset, "index": "relevance" if query.strip() else "downloads"})
        hits = []
        for h in data.get("hits", []):
            slug = str(h.get("slug", ""))
            if not SLUG.match(slug):
                continue
            hits.append({"slug": slug, "title": str(h.get("title", ""))[:100], "description": str(h.get("description", ""))[:300],
                         "downloads": int(h.get("downloads") or 0), "author": str(h.get("author", ""))[:50],
                         "mc": mc_range(h.get("versions")), "loaders": [c for c in h.get("categories", []) if c in PACK_LOADERS],
                         "icon": modrinth_icon(h.get("icon_url")), "url": f"https://modrinth.com/modpack/{slug}"})
        return {"hits": hits, "total": int(data.get("total_hits") or 0), "next": offset + len(data.get("hits", []))}

    async def _project(self, slug: str) -> dict:
        if not SLUG.match(slug or ""):
            raise ModrinthError(_t("Modpack Modrinth'te bulunamadı."))
        try:
            proj = await self.mods._get(f"/project/{slug}")
        except _NotFound:
            raise ModrinthError(_t("Modpack Modrinth'te bulunamadı."))
        if proj.get("project_type") != "modpack":
            raise ModrinthError(_t("Bu proje bir modpack değil."))
        return proj

    async def versions(self, slug: str) -> list[dict]:
        proj = await self._project(slug)
        out = []
        for v in await self.mods._get(f"/project/{proj['id']}/version"):
            loaders = [x for x in v.get("loaders", []) if x in PACK_LOADERS]
            mcs = v.get("game_versions") or [""]
            out.append({"id": v["id"], "number": str(v.get("version_number") or "")[:80], "type": v.get("version_type") or "release",
                        "mc": mcs[0], "loader": loaders[0] if loaders else "", "date": v.get("date_published") or "",
                        "supported": bool(loaders)})
        return out

    async def changelog(self, slug: str, version_id: str) -> str:
        return str((await self.mods._get(f"/version/{version_id}")).get("changelog") or "")

    async def info(self, slug: str, version_id: str | None = None) -> dict:
        """Modpack'in (belirtilmediyse en yeni release) sürümünü ve gereken yükleyici/Minecraft bilgisini döndürür."""
        proj = await self._project(slug)
        if proj.get("server_side") == "unsupported":
            raise ModrinthError(_t("Bu modpack sunucu desteği sunmuyor."))
        if version_id:
            if not re.fullmatch(r"[A-Za-z0-9]{4,20}", version_id):
                raise ModrinthError(_t("Geçersiz modpack sürümü."))
            try:
                v = await self.mods._get(f"/version/{version_id}")
            except _NotFound:
                raise ModrinthError(_t("Modpack sürümü bulunamadı."))
            if v.get("project_id") != proj["id"]:
                raise ModrinthError(_t("Sürüm bu modpack'e ait değil."))
        else:
            vs = await self.mods._get(f"/project/{proj['id']}/version")
            v = next((x for x in vs if x.get("version_type") == "release"), vs[0] if vs else None)
            if not v:
                raise ModrinthError(_t("Bu modpack'in sürümü yok."))
        loaders = [x for x in v.get("loaders", []) if x in PACK_LOADERS]
        if not loaders:
            raise ModrinthError(_t("Bu modpack'in yükleyicisi desteklenmiyor (Fabric / Forge / NeoForge gerekli)."))
        mcs = v.get("game_versions") or []
        if not mcs or not MC_RE.match(mcs[0]):
            raise ModrinthError(_t("Modpack'in Minecraft sürümü okunamadı."))
        files = v.get("files") or []
        f = next((x for x in files if x.get("primary")), files[0] if files else None)
        if not f or not str(f.get("filename", "")).endswith(".mrpack") or not (f.get("hashes") or {}).get("sha512"):
            raise ModrinthError(_t("Modpack dosyası (.mrpack) bulunamadı."))
        if not host_ok(f.get("url", ""), self.cdn):
            raise ModrinthError(_t("Beklenmeyen indirme adresi reddedildi."))
        return {"provider": self.provider, "slug": proj.get("slug", slug), "title": proj.get("title", slug), "version_id": v["id"],
                "version_number": v.get("version_number", ""), "mc_version": mcs[0], "loader": loaders[0], "icon": modrinth_icon(proj.get("icon_url")),
                "file": {"url": f["url"], "sha512": f["hashes"]["sha512"], "size": int(f.get("size") or 0)}}

    # ---------- plan ----------
    async def plan(self, job: Job, info: dict) -> dict:
        self.cache.mkdir(parents=True, exist_ok=True)
        path, f = self.cache / f"{info['version_id']}.mrpack", info["file"]
        if not path.is_file() or await asyncio.to_thread(file_hash, path, "sha512") != f["sha512"].lower():
            part = path.with_name(path.name + ".part")
            try:
                await download_file(job, f["url"], part, expected_sha512=f["sha512"], size_hint=f["size"],
                                    start_pct=2, span_pct=80, label=info["title"])
                part.replace(path)
            finally:
                part.unlink(missing_ok=True)
        job.update(90, "read", _t("Paket okunuyor…"))
        idx = self._read_index(path)
        deps = idx["dependencies"]
        key = next((k for k in deps if k in DEP_LOADER), None)
        if not key:
            raise JobError(_t("Bu modpack desteklenmeyen bir yükleyici kullanıyor (Quilt vb.). Fabric / Forge / NeoForge gerekli."))
        if DEP_LOADER[key] != info["loader"] or deps.get("minecraft") != info["mc_version"]:
            raise JobError(_t("Modpack içeriği Modrinth bilgisiyle uyuşmuyor (sürüm/yükleyici)."))
        files, skipped, warnings, seen = [], [], [], {}
        for x in idx.get("files", []):
            rel = safe_rel(x.get("path"))
            title = str(x.get("path") or "?").rsplit("/", 1)[-1][:100]
            if rel is None:
                skipped.append({"title": title, "reason": "path", "project": ""})
                continue
            if (x.get("env") or {}).get("server") == "unsupported":
                skipped.append({"title": title, "reason": "client", "project": ""})
                continue
            urls = [u for u in x.get("downloads", []) if host_ok(u, self.hosts)]
            # Modrinth adresi projeyi söyler: cdn.modrinth.com/data/<proje>/versions/<sürüm>/ad.jar
            m = re.search(r"/data/([A-Za-z0-9]{4,12})/versions/([A-Za-z0-9]{4,12})/", urls[0]) if urls else None
            h = x.get("hashes") or {}
            rec = make_file(rel, urls, sha1=h.get("sha1"), sha512=h.get("sha512"), size=x.get("fileSize") or 0,
                            project=f"mr:{m[1]}" if m else "")
            if not rec:
                raise JobError(_t('{rel}: doğrulanabilir/izinli indirme adresi yok, kurulum durduruldu.', rel=rel))
            if rel.lower() in seen:                             # aynı yol iki kez listelenmişse tek kez indir
                if seen[rel.lower()] != rec["sha512"]:
                    warnings.append(_t('Aynı yol için farklı dosyalar listelenmiş, ilki kullanıldı: {rel}', rel=rel))
                continue
            seen[rel.lower()] = rec["sha512"]
            files.append(rec)
        return {**{k: info[k] for k in ("provider", "slug", "title", "version_id", "version_number", "mc_version", "loader", "icon")},
                "loader_version": str(deps[key]), "files": files, "manual": [], "skipped": skipped, "warnings": warnings,
                "overrides": [{"zip": str(path), "prefix": p, "drop_client": p == "overrides/"} for p in ("overrides/", "server-overrides/")]}

    @staticmethod
    def _read_index(path: Path) -> dict:
        try:
            with zipfile.ZipFile(path) as zf:
                zi = zf.getinfo("modrinth.index.json")
                if zi.file_size > MAX_INDEX:
                    raise JobError(_t("modrinth.index.json çok büyük."))
                idx = json.loads(zf.read(zi))
        except KeyError:
            raise JobError(_t("Geçersiz .mrpack: modrinth.index.json yok."))
        except (zipfile.BadZipFile, ValueError):
            raise JobError(_t("Geçersiz .mrpack dosyası."))
        if idx.get("formatVersion") != 1 or idx.get("game") != "minecraft" or not isinstance(idx.get("dependencies"), dict) \
                or not isinstance(idx.get("files", []), list):
            raise JobError(_t("Desteklenmeyen .mrpack biçimi."))
        return idx
