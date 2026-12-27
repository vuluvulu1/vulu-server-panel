"""vulu Packs kaynağı: vulu Launcher'dan paylaşılan paketlerden sunucu kurulumu.

Paketteki modlar Modrinth'ten de CurseForge'dan da gelebilir. Dosya önce kendi kaynağından, inmezse vulu sunucusundaki
kopyasından (/packs/blob/<sha1>) indirilir. Sunucuya gerekmeyenler atlanır:
  - Modrinth'te server_side=unsupported olan modlar (CurseForge dosyaları içerik özetiyle aranır),
  - kaynak paketleri, gölgelendiriciler ve paket dosyalarındaki istemci klasörleri,
  - kendini yalnızca istemci modu olarak tanımlayan jar'lar (packcore, kurulumda).
`manual` işaretli dosyaları (yapımcısı başka programlara indirtmeyen) kullanıcı yükler.
"""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

from ..config import CACHE_DIR, VULU_API
from ..i18n import _t
from . import http, vuluapi
from .jobs import Job, JobError
from .packcore import PackError, host_ok, make_file, safe_rel
from .vuluapi import VuluError as VuluPackError

LEGACY_MANIFEST = ".vulu-pack.json"           # 0.4.x'in kurulum kaydı; artık .vulu-modpack.json kullanılır
CACHE = CACHE_DIR / "vulupacks"
LOADERS = ("fabric", "forge", "neoforge", "vanilla")
HOSTS = {"cdn.modrinth.com", "edge.forgecdn.net", "mediafilez.forgecdn.net"}
MAX_OVERRIDES = 1024 * 2**20
KEEP_CACHED = 6
_ID = re.compile(r"^[0-9a-f]{24}$")
_VER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,39}$")
_SHA1 = re.compile(r"^[0-9a-f]{40}$")


def valid_id(pack_id: str) -> bool:
    return bool(_ID.match(pack_id or ""))


def read_legacy(folder: Path) -> dict | None:
    """0.4.x'in yazdığı kurulum kaydını yeni biçime çevirir."""
    try:
        d = json.loads((folder / LEGACY_MANIFEST).read_text(encoding="utf-8"))
        rev = int(d["revision"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    owned = {rel: {"h": "", "p": "", "t": "", "v": ""} for rel in d.get("mods") or [] if isinstance(rel, str) and safe_rel(rel)}
    return {"provider": "vulu", "slug": d.get("pack_id"), "title": d.get("name", ""), "version_id": f"r{rev}", "version": f"rev {rev}",
            "installed_at": d.get("installed_at"), "owned": owned, "legacy": True}


def manual_page(url: str) -> str:
    """Yalnızca CurseForge sayfası; başka adres pakette yazsa bile bağlantı olarak gösterilmez."""
    u = urlparse(str(url or ""))
    return url if u.scheme == "https" and u.hostname in ("www.curseforge.com", "curseforge.com") else "https://www.curseforge.com/minecraft"


class VuluPacks:
    provider, name = "vulu", "vulu Packs"

    def __init__(self, mods) -> None:
        self.mods = mods
        self.hosts = HOSTS | set(mods.cdn)

    # ---------- hesap ----------
    account = staticmethod(vuluapi.account)
    link = staticmethod(vuluapi.link)
    unlink = staticmethod(vuluapi.unlink)

    # ---------- paketler ----------
    @staticmethod
    def _image(p: dict, kind: str) -> str:
        """Paketin resmi (logo, simge, kapak); adres revizyonla değişir ki tarayıcı eski resmi göstermesin."""
        if not p.get("has" + kind.capitalize()):
            return ""
        return f"{VULU_API}/packs/{p['id']}/{kind}?v={int(p.get('revision') or 1)}"

    def _summary(self, p: dict) -> dict:
        mods = [m for m in p.get("mods") or [] if isinstance(m, dict)]
        return {
            "id": p["id"], "name": p.get("name", ""), "description": p.get("description", ""), "author": p.get("author", ""),
            "mc_version": p.get("mcVersion", ""), "loader": p.get("loader", ""), "loader_version": p.get("loaderVersion"),
            "revision": int(p.get("revision") or 1), "updated_at": p.get("updatedAt"),
            "ram_gb": int(p.get("recommendedRamGb") or 8),
            "mod_count": sum(1 for m in mods if m.get("type", "mod") == "mod"),
            "manual_count": sum(1 for m in mods if m.get("manual") and m.get("type", "mod") == "mod"),
            "includes": p.get("includes") or [],
            "cover_url": self._image(p, "cover") or None, "logo_url": self._image(p, "logo") or None, "icon_url": self._image(p, "icon") or None,
            "supported": p.get("loader") in LOADERS,
        }

    async def list(self) -> list[dict]:
        data = await vuluapi.request("GET", "/packs")
        return [self._summary(p) for p in data if isinstance(p, dict) and valid_id(str(p.get("id", "")))] if isinstance(data, list) else []

    async def get(self, pack_id: str) -> dict:
        if not valid_id(pack_id):
            raise VuluPackError(_t("Paket bulunamadı."))
        p = await vuluapi.request("GET", f"/packs/{pack_id}")
        if not isinstance(p, dict) or p.get("id") != pack_id:
            raise VuluPackError(_t("Paket bulunamadı."))
        if p.get("loader") not in LOADERS:
            raise VuluPackError(_t("Bu paketin yükleyicisi ({l}) panelde desteklenmiyor.", l=p.get("loader")))
        if not _VER.match(str(p.get("mcVersion", ""))) or (p["loader"] != "vanilla" and not _VER.match(str(p.get("loaderVersion") or ""))):
            raise VuluPackError(_t("Paketin sürüm bilgisi geçersiz."))
        return p

    async def info(self, slug: str, version_id: str | None = None) -> dict:
        """vulu Packs yalnızca son revizyonu sunar; istenen revizyon eskiyse yine sonuncusu kurulur."""
        p = await self.get(slug)
        rev = int(p.get("revision") or 1)
        return {"provider": self.provider, "slug": slug, "title": str(p.get("name") or "")[:100], "version_id": f"r{rev}", "version_number": f"rev {rev}",
                "mc_version": p["mcVersion"], "loader": p["loader"], "loader_version": str(p.get("loaderVersion") or ""),
                "icon": self._image(p, "icon") or self._image(p, "logo"), "ram_mb": int(p.get("recommendedRamGb") or 0) * 1024, "pack": p}

    async def versions(self, slug: str) -> list[dict]:
        p = await self.get(slug)
        rev = int(p.get("revision") or 1)
        return [{"id": f"r{rev}", "number": f"rev {rev}", "type": "release", "mc": p["mcVersion"], "loader": p["loader"],
                 "date": str(p.get("updatedAt") or ""), "supported": True}]

    async def notes(self, slug: str, since: int = 0) -> list[dict]:
        """`since` revizyonundan sonraki sürüm notları (yeniden eskiye)."""
        out = []
        for c in (await self.get(slug)).get("changelog") or []:
            rev = c.get("revision") if isinstance(c, dict) else None
            if isinstance(rev, int) and rev > since:
                out.append({"revision": rev, "at": str(c.get("at") or ""), "by": str(c.get("by") or "")[:40], "note": str(c.get("note") or "")[:4000]})
        return sorted(out, key=lambda x: -x["revision"])[:20]

    async def changelog(self, slug: str, version_id: str) -> str:
        return "\n\n".join(f"### rev {n['revision']}\n{n['note']}" for n in await self.notes(slug) if n["note"])

    # ---------- plan ----------
    async def plan(self, job: Job, info: dict) -> dict:
        p = info["pack"]
        job.update(5, "read", _t("Modların sunucu desteği denetleniyor…"))
        mods = [m for m in (p.get("mods") or []) if isinstance(m, dict)]
        real = [m for m in mods if m.get("type", "mod") == "mod"]
        is_mr = lambda m: m.get("source", "modrinth") == "modrinth"
        client = await self.mods.client_only(projects={str(m["projectId"]) for m in real if is_mr(m) and m.get("projectId")},
                                             sha1s={str(m.get("sha1") or "") for m in real if not is_mr(m)})
        files, manual, skipped, seen = [], [], [], set()
        for m in mods:
            title = str(m.get("title") or m.get("file") or "?")[:100]
            project = f"{'mr' if is_mr(m) else 'cf'}:{m['projectId']}" if m.get("projectId") else ""
            rel = safe_rel(str(m.get("file") or ""))
            skip = lambda why: skipped.append({"title": title, "reason": why, "project": project, "path": rel or ""})
            if m.get("type", "mod") != "mod":
                skip("resource")
                continue
            if not rel or not rel.lower().startswith("mods/"):
                skip("path")
                continue
            if str(m.get("projectId")) in client or str(m.get("sha1") or "-") in client:
                skip("client")
                continue
            if rel.lower() in seen:
                continue
            seen.add(rel.lower())
            url, sha1 = str(m.get("url") or ""), str(m.get("sha1") or "").lower()
            urls = [url] if host_ok(url, self.hosts) and not m.get("manual") else []
            if m.get("mirrored") and _SHA1.match(sha1):
                urls.append(f"{VULU_API}/packs/blob/{sha1}")
            rec = make_file(rel, urls or ["-"], sha1=sha1, sha512=m.get("sha512"), size=m.get("size") or 0, title=title, project=project,
                            version=m.get("versionNumber") or "")
            if not rec:
                skip("hash")
            elif m.get("manual") and not urls:
                manual.append({**rec, "urls": [], "page": manual_page(url)})
            elif not urls:
                skip("host")
            else:
                files.append(rec)

        job.update(20, "download", _t("Paket dosyaları indiriliyor…"))
        rev = int(p.get("revision") or 1)
        over = CACHE / f"{p['id']}-r{rev}-overrides.zip"
        if not self._zip_ok(over):
            await self._download_overrides(job, p["id"], over, int(p.get("overridesSize") or 0))
        return {**{k: info[k] for k in ("provider", "slug", "title", "version_id", "version_number", "mc_version", "loader", "loader_version", "icon")},
                "files": files, "manual": manual, "skipped": skipped, "warnings": [],
                "auth": {urlparse(VULU_API).hostname: vuluapi.auth_headers()},
                "overrides": [{"zip": str(over), "prefix": "", "drop_client": True}] if over.is_file() else []}

    @staticmethod
    def _zip_ok(path: Path) -> bool:
        return path.is_file() and zipfile.is_zipfile(path)

    async def _download_overrides(self, job: Job, pack_id: str, dest: Path, size: int) -> None:
        if not vuluapi.account():
            raise JobError(_t("Panel bir vulu hesabına bağlı değil."))
        CACHE.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        try:
            async with http.new_client() as c:
                async with c.stream("GET", f"{VULU_API}/packs/{pack_id}/overrides", headers=vuluapi.auth_headers(),
                                    timeout=httpx.Timeout(120, connect=30)) as r:
                    if r.status_code == 404 and not size:
                        return                                    # yalnızca modlardan oluşan paket
                    if r.status_code != 200:
                        raise JobError(_t("Paket dosyaları indirilemedi (HTTP {s}).", s=r.status_code))
                    n = 0
                    with open(part, "wb") as out:
                        async for chunk in r.aiter_bytes(65536):
                            n += len(chunk)
                            if n > MAX_OVERRIDES:
                                raise JobError(_t("Paket dosyaları çok büyük."))
                            out.write(chunk)
                            if size:
                                job.update(20 + 75 * min(n / size, 1), "download", _t("Paket dosyaları indiriliyor… {a} / {b} MB", a=f"{n / 1048576:.1f}", b=f"{size / 1048576:.1f}"))
            if size and n != size:
                raise JobError(_t("Paket dosyaları eksik indi; tekrar dene."))
            if not self._zip_ok(part):
                raise JobError(_t("Paket dosyaları bozuk."))
            part.replace(dest)
        except httpx.HTTPError:
            raise JobError(_t("Paket dosyaları indirilemedi. İnternet bağlantını kontrol et."))
        finally:
            part.unlink(missing_ok=True)
        old = sorted(CACHE.glob("*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)[KEEP_CACHED:]
        for f in [*old, *CACHE.glob("*.mrpack")]:                  # eski revizyonlar ve 0.4.x'in ara dosyaları
            f.unlink(missing_ok=True)
