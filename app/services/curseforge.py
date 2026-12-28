"""CurseForge: arama, tek mod kurulumu ve modpack kaynağı.

CurseForge anahtar ister; anahtar yalnızca vulu-api'de durur ve panel CurseForge'a onun üzerinden ulaşır
(bağlı bir vulu hesabı gerekir). Yapımcısı başka programlara indirtmeyen dosyalar için CurseForge adres vermez;
panel bunu aşmaz, kullanıcıya dosyanın sayfasını gösterir ve yüklenen dosyayı doğrular.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from ..i18n import _t
from . import remotezip, vuluapi
from .download import download_file
from .jobs import Job, JobError
from .modpack import MC_RE, PACK_LOADERS
from .packcore import PackError, file_hash, host_ok, make_file, safe_rel

HOSTS = {"edge.forgecdn.net", "mediafilez.forgecdn.net"}
LOADER_TYPE = {"forge": 1, "fabric": 4, "neoforge": 6}
TYPE_LOADER = {v: k for k, v in LOADER_TYPE.items()}
CLASS_MOD, CLASS_PACK, CLASS_RESOURCE, CLASS_SHADER = 6, 4471, 12, 6552
RELEASE = {1: "release", 2: "beta", 3: "alpha"}
MAX_MANIFEST = 32 * 2**20
CHUNK = 500
_ID = re.compile(r"^\d{1,10}$")
_MC = re.compile(r"^\d+(\.\d+){1,2}$")


class CurseForgeError(PackError):
    pass


def _loader_of(file: dict) -> str:
    names = {str(v).lower() for v in file.get("gameVersions") or []}
    return next((x for x in ("neoforge", "fabric", "forge") if x in names), "")


def _mc_of(file: dict) -> str:
    vs = [str(v) for v in file.get("gameVersions") or [] if _MC.match(str(v))]
    return max(vs, key=lambda v: tuple(int(x) for x in v.split("."))) if vs else ""


def _sha1(file: dict) -> str:
    return next((str(h.get("value") or "").lower() for h in file.get("hashes") or [] if h.get("algo") == 1), "")


def _icon(mod: dict) -> str:
    u = str((mod.get("logo") or {}).get("thumbnailUrl") or "")
    h = urlparse(u).hostname or ""
    return u if u.startswith("https://") and h.endswith(".forgecdn.net") else ""


def _page(mod: dict | None, file: dict | None = None) -> str:
    base = str(((mod or {}).get("links") or {}).get("websiteUrl") or "")
    if urlparse(base).hostname not in ("www.curseforge.com", "curseforge.com") or not base.startswith("https://"):
        base = f"https://www.curseforge.com/projects/{file['modId']}" if file and file.get("modId") else "https://www.curseforge.com/minecraft"
        return base
    return f"{base.rstrip('/')}/download/{file['id']}" if file else base


def _name(file: dict) -> str:
    return re.split(r"[/\\]", str(file.get("fileName") or ""))[-1]


class CurseForge:
    """Katalog istekleri (vulu-api üzerinden)."""

    def __init__(self, extra_hosts: set[str] | None = None) -> None:
        self.hosts = HOSTS | (extra_hosts or set())
        self._memo: dict[str, tuple[float, object]] = {}

    @property
    def ready(self) -> bool:
        return bool(vuluapi.account())

    async def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None, ttl: int = 120):
        key = f"{method} {path} {params} {body}"
        hit = self._memo.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        if not self.ready:
            raise CurseForgeError(_t("CurseForge için panelin bir vulu hesabına bağlı olması gerekiyor (vulu Packs sayfasından bağla)."))
        try:
            d = await vuluapi.request(method, f"/curseforge{path}", params=params, body=body, drop_on_401=False)
        except vuluapi.VuluError as e:
            if e.status == 401:
                raise CurseForgeError(_t("vulu hesap sunucusu bu panelin CurseForge isteğini kabul etmedi. vulu hesabını yeniden bağla; sürerse sunucu henüz güncellenmemiştir."))
            raise CurseForgeError(str(e))
        if not isinstance(d, dict) or "data" not in d:
            raise CurseForgeError(_t("CurseForge yanıtı okunamadı."))
        if len(self._memo) > 200:
            self._memo.clear()
        self._memo[key] = (time.monotonic(), d)
        return d

    async def mod(self, mod_id: str | int) -> dict:
        if not _ID.match(str(mod_id)):
            raise CurseForgeError(_t("CurseForge'da bulunamadı."))
        return (await self._call("GET", f"/mods/{mod_id}"))["data"]

    async def _many(self, path: str, field: str, ids: list[int]) -> dict[int, dict]:
        out = {}
        ids = sorted(set(ids))
        for i in range(0, len(ids), CHUNK):
            for x in (await self._call("POST", path, body={field: ids[i:i + CHUNK]}))["data"]:
                out[int(x["id"])] = x
        return out

    async def mods(self, ids: list[int]) -> dict[int, dict]:
        return await self._many("/mods", "modIds", ids)

    async def files(self, ids: list[int]) -> dict[int, dict]:
        return await self._many("/files", "fileIds", ids)

    async def mod_files(self, mod_id: str | int, mc: str = "", loader: str = "", limit: int = 50) -> list[dict]:
        out, params = [], {"pageSize": 50}
        if mc:
            params["gameVersion"] = mc
        if loader in LOADER_TYPE:
            params["modLoaderType"] = LOADER_TYPE[loader]
        while len(out) < limit:
            d = await self._call("GET", f"/mods/{mod_id}/files", params={**params, "index": len(out)})
            out += d["data"]
            if len(d["data"]) < 50 or len(out) >= int((d.get("pagination") or {}).get("totalCount") or 0):
                break
        return sorted((f for f in out if f.get("isAvailable", True)), key=lambda f: str(f.get("fileDate") or ""), reverse=True)

    def urls(self, file: dict) -> list[str]:
        """Dosyanın izinli indirme adresleri: asıl adres ve CurseForge'un ikinci sunucusu."""
        u = str(file.get("downloadUrl") or "")
        if not u:
            return []
        alt = u.replace("//edge.forgecdn.net/", "//mediafilez.forgecdn.net/")
        return [x for x in dict.fromkeys([u, alt]) if host_ok(x, self.hosts)]

    def record(self, file: dict, mod: dict | None, folder: str = "mods") -> tuple[str, dict | None]:
        """CurseForge dosyası → ("file"|"manual"|neden, plan kaydı)."""
        rel = safe_rel(f"{folder}/{_name(file)}")
        if not rel:
            return "path", None
        urls = self.urls(file)
        rec = make_file(rel, urls or ["-"], sha1=_sha1(file), size=file.get("fileLength") or 0, title=str((mod or {}).get("name") or file.get("displayName") or ""),
                        project=f"cf:{file['modId']}", version=str(file.get("displayName") or "").removesuffix(".jar"))
        if not rec:
            return "hash", None
        if urls:
            return "file", rec
        if file.get("downloadUrl"):
            return "host", None
        return "manual", {**rec, "urls": [], "page": _page(mod, file)}

    async def search(self, class_id: int, query: str, *, mc: str = "", loader: str = "", offset: int = 0, limit: int = 20) -> dict:
        q = query.strip()[:100]
        params = {"classId": class_id, "index": offset, "pageSize": limit, "sortField": 2}
        if q:
            params["searchFilter"] = q
        if _MC.match(mc or ""):
            params["gameVersion"] = mc
            if loader in LOADER_TYPE:
                params["modLoaderType"] = LOADER_TYPE[loader]
        d = await self._call("GET", "/search", params=params)
        hits = []
        for m in d["data"]:
            idx = m.get("latestFilesIndexes") or []
            mcs = sorted({str(x.get("gameVersion")) for x in idx if _MC.match(str(x.get("gameVersion")))}, key=lambda v: tuple(int(x) for x in v.split(".")))
            hits.append({"project_id": str(m["id"]), "slug": str(m["id"]), "name": str(m.get("slug") or ""), "title": str(m.get("name") or "")[:100],
                         "description": str(m.get("summary") or "")[:300], "downloads": int(m.get("downloadCount") or 0),
                         "author": ", ".join(str(a.get("name")) for a in (m.get("authors") or [])[:2])[:50], "icon": _icon(m), "url": _page(m),
                         "manual": m.get("allowModDistribution") is False,
                         "mc": "" if not mcs else mcs[-1] if len(mcs) == 1 else f"{mcs[0]}–{mcs[-1]}",
                         "loaders": sorted({TYPE_LOADER[x["modLoader"]] for x in idx if x.get("modLoader") in TYPE_LOADER})})
        if q:                                             # CurseForge indirilmeye göre sıralar; adı aramaya uyanlar öne gelir
            want = q.casefold()
            hits.sort(key=lambda h: 0 if want in (h["title"].casefold(), h["name"]) else 1 if h["title"].casefold().startswith(want) else 2 if want in h["title"].casefold() else 3)
        total = min(int((d.get("pagination") or {}).get("totalCount") or 0), 10000)
        return {"hits": hits, "total": total, "next": offset + len(d["data"])}

    async def latest(self, mods: dict[int, dict], mc: str, loader: str) -> dict[int, tuple[dict, dict, bool]]:
        """Her modun bu Minecraft sürümü ve yükleyici için en yeni dosyası → {mod: (dosya, kayıt, elle mi)}"""
        want: dict[int, int] = {}
        for mid, m in mods.items():
            idx = [x for x in m.get("latestFilesIndexes") or [] if x.get("gameVersion") == mc and x.get("modLoader") in (LOADER_TYPE.get(loader), None, 0)]
            stable = [x for x in idx if x.get("releaseType") == 1] or idx
            if stable:
                want[mid] = max(int(x["fileId"]) for x in stable)
        files = await self.files(list(want.values())) if want else {}
        out = {}
        for mid, fid in want.items():
            if f := files.get(fid):
                kind, rec = self.record(f, mods[mid])
                if rec:
                    out[mid] = (f, rec, kind == "manual")
        return out

    # ---------- tek mod ----------
    async def resolve_mod(self, mod_id: str, mc: str, loader: str) -> tuple[list[dict], list[dict], list[str]]:
        """Mod ve zorunlu bağımlılıkları → (indirilecekler, elle yüklenecekler, uyarılar). İlk kayıt istenen moddur."""
        files, manual, warnings = [], [], []
        queue, seen = [int(mod_id) if _ID.match(str(mod_id)) else 0], set()
        while queue:
            mid = queue.pop(0)
            if mid in seen:
                continue
            seen.add(mid)
            if len(seen) > 100:
                raise CurseForgeError(_t("Çok fazla bağımlılık."))
            try:
                m = await self.mod(mid)
            except CurseForgeError:
                if len(seen) == 1:
                    raise
                warnings.append(_t("Bir bağımlılık CurseForge'da bulunamadı, atlandı ({id}).", id=mid))
                continue
            title = str(m.get("name") or mid)
            if m.get("classId") != CLASS_MOD:
                if len(seen) == 1:
                    raise CurseForgeError(_t('{title} bir mod değil.', title=title))
                continue
            fs = await self.mod_files(mid, mc, loader)
            f = next((x for x in fs if x.get("releaseType") == 1), fs[0] if fs else None)
            if not f:
                msg = _t('{title} için {mc}/{loader} sürümü yok, atlandı.', title=title, mc=mc, loader=loader)
                if len(seen) == 1:
                    raise CurseForgeError(msg)
                warnings.append(msg)
                continue
            kind, rec = self.record(f, m)
            if not rec:
                raise CurseForgeError(_t("{title}: indirme bilgisi geçersiz.", title=title))
            rec.update(mod_id=mid, file_id=f["id"], slug=str(m.get("slug") or mid))
            (files if kind == "file" else manual).append(rec)
            queue += [int(d["modId"]) for d in f.get("dependencies") or [] if d.get("relationType") == 3 and d.get("modId")]
        return files, manual, warnings


class CurseForgePacks:
    provider, name = "curseforge", "CurseForge"

    def __init__(self, cf: CurseForge, cache_dir: Path, mods) -> None:
        self.cf, self.cache, self.mods = cf, cache_dir, mods
        self._manifests: dict[str, dict] = {}

    async def search(self, query: str, offset: int = 0, limit: int = 20) -> dict:
        return await self.cf.search(CLASS_PACK, query, offset=offset, limit=limit)

    async def _project(self, slug: str) -> dict:
        m = await self.cf.mod(slug)
        if m.get("classId") != CLASS_PACK:
            raise CurseForgeError(_t("Bu proje bir modpack değil."))
        return m

    async def versions(self, slug: str) -> list[dict]:
        await self._project(slug)
        return [{"id": str(f["id"]), "number": str(f.get("displayName") or "")[:80], "type": RELEASE.get(f.get("releaseType"), "release"), "mc": _mc_of(f),
                 "loader": _loader_of(f), "date": str(f.get("fileDate") or ""), "supported": bool(f.get("downloadUrl"))}
                for f in await self.cf.mod_files(slug, limit=150)]

    async def changelog(self, slug: str, version_id: str) -> str:
        """Değişiklik notu (CurseForge HTML verir; düz metne çevrilir)."""
        html = str((await self.cf._call("GET", f"/mods/{slug}/files/{version_id}/changelog"))["data"] or "")
        text = re.sub(r"(?i)<li[^>]*>", "- ", re.sub(r"(?i)<br\s*/?>|</(p|li|h\d|div|ul|tr)>", "\n", html))
        import html as _html
        return re.sub(r"\n{3,}", "\n\n", _html.unescape(re.sub(r"<[^>]+>", "", text))).strip()

    @staticmethod
    def _parse(raw: bytes) -> dict:
        try:
            m = json.loads(raw.decode("utf-8-sig"))                     # bazı paketlerde UTF-8 BOM var
            mc = str(m["minecraft"]["version"])
            ls = [x for x in m["minecraft"].get("modLoaders") or [] if isinstance(x, dict)]
            files = m.get("files") or []
        except (ValueError, KeyError, TypeError, AttributeError):
            raise JobError(_t("Paketin manifest.json dosyası okunamadı."))
        lid = str(next((x for x in ls if x.get("primary")), ls[0] if ls else {}).get("id") or "")
        loader, _, ver = lid.partition("-")
        if loader.lower() not in PACK_LOADERS or not ver or not MC_RE.match(mc):
            raise JobError(_t("Bu modpack desteklenmeyen bir yükleyici kullanıyor (Quilt vb.). Fabric / Forge / NeoForge gerekli."))
        return {"mc": mc, "loader": loader.lower(), "loader_version": ver.removeprefix(f"{mc}-"), "files": files,
                "overrides": str(m.get("overrides") or "overrides").strip("/") + "/"}

    async def info(self, slug: str, version_id: str | None = None) -> dict:
        m = await self._project(slug)
        if version_id:
            f = (await self.cf.files([int(version_id)])).get(int(version_id)) if _ID.match(version_id) else None
            if not f or str(f.get("modId")) != str(m["id"]):
                raise CurseForgeError(_t("Modpack sürümü bulunamadı."))
        else:
            fs = await self.cf.mod_files(slug)
            f = next((x for x in fs if x.get("releaseType") == 1), fs[0] if fs else None)
            if not f:
                raise CurseForgeError(_t("Bu modpack'in sürümü yok."))
        urls = self.cf.urls(f)
        if not urls or not _sha1(f):
            raise CurseForgeError(_t("Bu modpack'in yapımcısı başka programların indirmesine izin vermiyor; panelden kurulamaz."))
        fid = str(f["id"])
        if fid not in self._manifests:                                  # tam sürüm bilgisi zip'in içindeki manifest.json'da
            try:
                self._manifests[fid] = self._parse(await asyncio.to_thread(remotezip.read, urls[0], "manifest.json", MAX_MANIFEST))
            except remotezip.RemoteZipError:
                raise CurseForgeError(_t("Paket dosyası okunamadı. Biraz sonra tekrar dene."))
            except JobError as e:
                raise CurseForgeError(str(e))
        man = self._manifests[fid]
        return {"provider": self.provider, "slug": str(m["id"]), "title": str(m.get("name") or slug)[:100], "version_id": fid,
                "version_number": str(f.get("displayName") or "")[:80], "mc_version": man["mc"], "loader": man["loader"], "loader_version": man["loader_version"],
                "icon": _icon(m), "file": f}

    async def _server_pack_jars(self, file: dict) -> set[str]:
        """Yapımcının hazırladığı sunucu paketindeki mod adları (yoksa ya da okunamazsa boş)."""
        sid = file.get("serverPackFileId")
        if not sid:
            return set()
        try:
            urls = self.cf.urls((await self.cf.files([int(sid)])).get(int(sid)) or {})
            names = await asyncio.to_thread(remotezip.names, urls[0]) if urls else []
        except (PackError, remotezip.RemoteZipError):
            return set()
        return {n.rsplit("/", 1)[-1].lower() for n in names if re.search(r"(^|/)mods/[^/]+\.jar$", n, re.I)}

    async def plan(self, job: Job, info: dict) -> dict:
        f = info["file"]
        self.cache.mkdir(parents=True, exist_ok=True)
        path = self.cache / f"cf-{info['version_id']}.zip"
        if not path.is_file() or await asyncio.to_thread(file_hash, path) != _sha1(f):
            part = path.with_name(path.name + ".part")
            try:
                await download_file(job, self.cf.urls(f)[0], part, expected_sha1=_sha1(f), size_hint=int(f.get("fileLength") or 0),
                                    start_pct=2, span_pct=60, label=info["title"])
                part.replace(path)
            finally:
                part.unlink(missing_ok=True)
        job.update(65, "read", _t("Mod listesi CurseForge'dan alınıyor…"))
        try:
            with zipfile.ZipFile(path) as z:
                if z.getinfo("manifest.json").file_size > MAX_MANIFEST:
                    raise JobError(_t("Paketin manifest.json dosyası okunamadı."))
                man = self._parse(z.read("manifest.json"))
        except (KeyError, zipfile.BadZipFile):
            raise JobError(_t("Paketin manifest.json dosyası okunamadı."))
        want = [x for x in man["files"] if isinstance(x, dict) and isinstance(x.get("fileID"), int) and isinstance(x.get("projectID"), int)]
        try:
            fmap = await self.cf.files([x["fileID"] for x in want])
            pmap = await self.cf.mods([x["projectID"] for x in want])
        except CurseForgeError as e:
            raise JobError(str(e))
        job.update(80, "read", _t("Modların sunucu desteği denetleniyor…"))
        client = await self.mods.client_only(sha1s={_sha1(x) for x in fmap.values()})
        server = await self._server_pack_jars(f)
        names = {_name(x).lower() for x in fmap.values() if _name(x).lower().endswith(".jar")}
        if len(server & names) < len(names) * 0.4:                      # sunucu paketi modları içermiyor (yalnızca kurulum betiği)
            server = set()

        files, manual, skipped, seen = [], [], [], set()
        for x in want:
            cf, mod = fmap.get(x["fileID"]), pmap.get(x["projectID"])
            title = str((mod or {}).get("name") or (cf or {}).get("displayName") or x["projectID"])[:100]
            skip = lambda why: skipped.append({"title": title, "reason": why, "project": f"cf:{x['projectID']}"})
            if not cf:
                skip("gone")
                continue
            if (mod or {}).get("classId") in (CLASS_RESOURCE, CLASS_SHADER):
                skip("resource")
                continue
            if x.get("required") is False:
                skip("optional")
                continue
            env = {str(v) for v in cf.get("gameVersions") or []}
            if _sha1(cf) in client or ("Client" in env and "Server" not in env) or (server and _name(cf).lower() not in server):
                skip("client")
                continue
            kind, rec = self.cf.record(cf, mod)
            if not rec:
                skip(kind)
                continue
            if rec["path"].lower() in seen:
                continue
            seen.add(rec["path"].lower())
            (files if kind == "file" else manual).append(rec)
        return {**{k: info[k] for k in ("provider", "slug", "title", "version_id", "version_number", "icon")},
                "mc_version": man["mc"], "loader": man["loader"], "loader_version": man["loader_version"],
                "files": files, "manual": manual, "skipped": skipped, "warnings": [],
                "overrides": [{"zip": str(path), "prefix": man["overrides"], "drop_client": True}]}
