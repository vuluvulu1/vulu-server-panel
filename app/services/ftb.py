"""FTB (Feed The Beast) modpack kaynağı. FTB'nin herkese açık API'si; anahtar gerekmez.

  GET {api}/modpack/search/<n>?term=        → {"packs": [kimlik, …]}
  GET {api}/modpack/popular/installs/<n>    → {"packs": [kimlik, …]}
  GET {api}/modpack/<kimlik>                → ad, açıklama, resimler, sürümler (targets: minecraft, yükleyici, java)
  GET {api}/modpack/<kimlik>/<sürüm>        → dosyalar: path, name, url, mirrors, sha1, hashes, clientonly, serveronly
FTB'nin kendi sunucu kurucusu da aynı listeden kurar: `clientonly` olanlar atlanır, gerisi olduğu gibi indirilir.
"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from ..i18n import _t
from . import http
from .jobs import Job, JobError
from .modpack import MC_RE, PACK_LOADERS
from .packcore import CLIENT_ONLY_TOP, PackError, host_ok, is_mod, make_file, safe_rel

HOSTS = {"files.feed-the-beast.com", "cdn.feed-the-beast.com", "edge.forgecdn.net", "mediafilez.forgecdn.net", "dist.creeper.host"}
_ID = re.compile(r"^\d{1,9}$")
DETAIL_TTL, LIST_TTL = 30 * 60, 10 * 60
MAX_RESULTS = 100


class FtbError(PackError):
    pass


def _ver(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


class FtbPacks:
    provider, name = "ftb", "FTB"

    def __init__(self, api_base: str, extra_hosts: set[str] | None = None) -> None:
        self.api, self.hosts = api_base.rstrip("/"), HOSTS | (extra_hosts or set())
        self._memo: dict[str, tuple[float, dict]] = {}
        self._sem = asyncio.Semaphore(6)

    async def _get(self, path: str, params: dict | None = None, ttl: int = DETAIL_TTL) -> dict:
        key = path + repr(params)
        hit = self._memo.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        try:
            async with self._sem, http.new_client() as c:
                r = await c.get(self.api + path, params=params)
        except httpx.HTTPError:
            raise FtbError(_t("FTB'ye ulaşılamadı. İnternet bağlantını kontrol et."))
        if r.status_code == 404:
            raise FtbError(_t("Paket FTB'de bulunamadı."))
        if r.status_code == 429:
            raise FtbError(_t("FTB istek sınırına takıldı. Birkaç dakika sonra tekrar dene."))
        try:
            r.raise_for_status()
            d = r.json()
        except (httpx.HTTPError, ValueError):
            raise FtbError(_t("FTB yanıtı okunamadı."))
        if not isinstance(d, dict) or d.get("status") == "error":
            raise FtbError(_t("Paket FTB'de bulunamadı."))
        if len(self._memo) > 300:
            self._memo.clear()
        self._memo[key] = (time.monotonic(), d)
        return d

    @staticmethod
    def _targets(v: dict) -> dict:
        t = {x.get("type"): x for x in v.get("targets") or [] if isinstance(x, dict)}
        ml, game = t.get("modloader") or {}, t.get("game") or {}
        loader, mc = str(ml.get("name") or "").lower(), str(game.get("version") or "")
        # Forge kurucusu 1.12.2'den eski sürümlerde sunucuyu panelin beklediği biçimde kurmuyor
        ok = loader in PACK_LOADERS and bool(MC_RE.match(mc)) and bool(ml.get("version")) and (loader != "forge" or _ver(mc) >= (1, 12, 2))
        return {"mc": mc, "loader": loader, "loader_version": str(ml.get("version") or ""), "supported": ok}

    @staticmethod
    def _icon(p: dict) -> str:
        art = [a for a in p.get("art") or [] if isinstance(a, dict)]
        a = next((a for a in art if a.get("type") == "square"), art[0] if art else {})
        u = str(a.get("url") or "")
        h = urlparse(u).hostname or ""
        return u if u.startswith("https://") and (h.endswith(".feed-the-beast.com") or h.endswith(".creeper.host")) else ""

    def _sorted(self, p: dict) -> list[dict]:
        vs = [v for v in p.get("versions") or [] if isinstance(v, dict) and not v.get("private") and _ID.match(str(v.get("id")))]
        return sorted(vs, key=lambda v: (v.get("released") or v.get("updated") or 0, v["id"]), reverse=True)

    def _latest(self, p: dict) -> dict | None:
        vs = self._sorted(p)
        return next((v for v in vs if str(v.get("type")).lower() == "release"), vs[0] if vs else None)

    # ---------- arama / sürüm bilgisi ----------
    async def search(self, query: str, offset: int = 0, limit: int = 20) -> dict:
        q = re.sub(r"\s+", " ", query).strip()[:100]
        d = await (self._get(f"/modpack/search/{MAX_RESULTS}", {"term": q}, LIST_TTL) if q else self._get(f"/modpack/popular/installs/{MAX_RESULTS}", None, LIST_TTL))
        ids = [i for i in d.get("packs") or [] if _ID.match(str(i))]
        got = await asyncio.gather(*(self._get(f"/modpack/{i}") for i in ids[offset:offset + limit]), return_exceptions=True)
        if got and all(isinstance(p, Exception) for p in got):
            raise got[0]
        hits = []
        for p in got:
            if isinstance(p, Exception) or p.get("private") or not (v := self._latest(p)):
                continue
            t = self._targets(v)
            if not t["supported"]:
                continue
            hits.append({"slug": str(p["id"]), "title": str(p.get("name") or "")[:100], "description": str(p.get("synopsis") or "")[:300],
                         "downloads": int(p.get("installs") or 0), "author": ", ".join(str(a.get("name")) for a in (p.get("authors") or [])[:2])[:50] or "FTB",
                         "mc": t["mc"], "loaders": [t["loader"]], "icon": self._icon(p),
                         "url": f"https://www.feed-the-beast.com/modpacks/{p['id']}-{p.get('slug') or ''}".rstrip("-")})
        return {"hits": hits, "total": len(ids), "next": offset + limit}

    async def _pack(self, slug: str) -> dict:
        if not _ID.match(slug or ""):
            raise FtbError(_t("Paket FTB'de bulunamadı."))
        p = await self._get(f"/modpack/{slug}")
        if p.get("private") or str(p.get("id")) != slug:
            raise FtbError(_t("Paket FTB'de bulunamadı."))
        return p

    async def versions(self, slug: str) -> list[dict]:
        out = []
        for v in self._sorted(await self._pack(slug)):
            t = self._targets(v)
            ts = v.get("released") or v.get("updated") or 0
            out.append({"id": str(v["id"]), "number": str(v.get("name") or "")[:80], "type": str(v.get("type") or "release").lower(), "mc": t["mc"],
                        "loader": t["loader"], "date": datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else "", "supported": t["supported"]})
        return out

    async def changelog(self, slug: str, version_id: str) -> str:
        return str((await self._get(f"/modpack/{slug}/{version_id}/changelog")).get("content") or "")

    async def info(self, slug: str, version_id: str | None = None) -> dict:
        p = await self._pack(slug)
        v = next((x for x in self._sorted(p) if str(x["id"]) == version_id), None) if version_id else self._latest(p)
        if not v:
            raise FtbError(_t("Modpack sürümü bulunamadı."))
        t = self._targets(v)
        if not t["supported"]:
            raise FtbError(_t("Bu paket panelin kuramadığı bir sürüm kullanıyor ({loader} {mc}).", loader=t["loader"] or "?", mc=t["mc"] or "?"))
        return {"provider": self.provider, "slug": slug, "title": str(p.get("name") or slug)[:100], "version_id": str(v["id"]),
                "version_number": str(v.get("name") or "")[:80], "mc_version": t["mc"], "loader": t["loader"], "loader_version": t["loader_version"],
                "icon": self._icon(p), "ram_mb": int((v.get("specs") or {}).get("recommended") or 0)}

    # ---------- plan ----------
    async def plan(self, job: Job, info: dict) -> dict:
        job.update(10, "read", _t("Dosya listesi alınıyor…"))
        try:
            v = await self._get(f"/modpack/{info['slug']}/{info['version_id']}")
        except FtbError as e:
            raise JobError(str(e))
        files, manual, skipped, seen = [], [], [], set()
        for f in v.get("files") or []:
            folder = str(f.get("path") or "").strip().removeprefix("./").strip("/")
            name = str(f.get("name") or "")
            rel = safe_rel(f"{folder}/{name}" if folder and folder != "." else name)
            cf = f.get("curseforge") or {}
            project = f"cf:{cf['project']}" if cf.get("project") else ""
            if rel is None:
                skipped.append({"title": name[:100], "reason": "path", "project": project})
                continue
            if f.get("clientonly") or rel.split("/")[0].lower() in CLIENT_ONLY_TOP:
                if is_mod(rel):
                    skipped.append({"title": name[:100], "reason": "client", "project": project})
                continue
            if rel.lower() in seen:
                continue
            seen.add(rel.lower())
            h = f.get("hashes") or {}
            all_urls = [u for u in [f.get("url"), *(f.get("mirrors") or [])] if u]
            urls = [u for u in all_urls if host_ok(u, self.hosts)]
            rec = make_file(rel, urls or ["-"], sha1=f.get("sha1") or h.get("sha1"), sha512=h.get("sha512"), size=f.get("size") or 0, project=project)
            if not rec:
                raise JobError(_t('{rel}: doğrulanabilir/izinli indirme adresi yok, kurulum durduruldu.', rel=rel))
            if urls:
                files.append(rec)
            elif project and not all_urls:                      # yapımcısı dağıtıma izin vermeyen CurseForge dosyası
                manual.append({**rec, "urls": [], "page": f"https://www.curseforge.com/projects/{cf['project']}"})
            else:
                raise JobError(_t('{rel}: doğrulanabilir/izinli indirme adresi yok, kurulum durduruldu.', rel=rel))
        if not files:
            raise JobError(_t("FTB bu sürüm için dosya listesi vermedi."))
        return {**{k: info[k] for k in ("provider", "slug", "title", "version_id", "version_number", "mc_version", "loader", "loader_version", "icon")},
                "files": files, "manual": manual, "skipped": skipped, "warnings": [], "overrides": []}
