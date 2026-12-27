"""Mod güncelleme denetleyicisi.

mods/ (Paper'da plugins/) klasöründeki her jar'ın SHA-512'si hesaplanır ve Modrinth'e sorulur:
  POST /version_files          → dosyanın şu anki sürümü (Modrinth'te yoksa listede çıkmaz)
  POST /version_files/update   → bu Minecraft sürümü + yükleyici için en yeni sürüm
Böylece panelin kurduğu, modpack'ten gelen ve elle eklenen (Modrinth'te bulunan) modların hepsi denetlenir.

CurseForge'dan kurulan modlar için panelin kendi kaydına bakılır ve CurseForge'un sürüm listesi sorulur.

Güncelleme: istemci yalnızca dosya adlarını gönderir; sürüm/adres/hash sunucu tarafında yeniden alınır.
Yeni dosya yalnızca Modrinth CDN'inden, SHA-512 doğrulanarak indirilir. Eski dosya silinmez,
.vulu-old-mods/<tarih>/ klasörüne taşınır (son 3 taşıma saklanır) ve son güncelleme tek tıkla geri alınabilir (`undo`).
Kapalı (.disabled) mod kapalı kalır.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import time
from pathlib import Path
from urllib.parse import urlparse

from .download import download_file
from .jobs import Job, JobError
from .modrinth import CF_KEY, FILENAME, FILENAME_ANY, LOADER_FILTER, MANIFEST, ModManager, ModrinthError, read_mods_info, target_dir
from .packcore import PackError, rename_owned, write_json
from ..i18n import _t

OLD_DIR = ".vulu-old-mods"
UNDO = "undo.json"
KEEP_OLD = 3
CHUNK = 100
MAX_FILES = 1000


def _sha512(p: Path) -> str:
    h = hashlib.sha512()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class ModUpdater:
    def __init__(self, mods: ModManager) -> None:
        self.mods = mods
        self._hash_cache: dict[tuple[str, int, int], str] = {}

    def _jars(self, folder: Path, loader: str) -> list[Path]:
        d = folder / target_dir(loader)
        if not d.is_dir():
            return []
        return [p for p in sorted(d.iterdir(), key=lambda x: x.name.lower())
                if p.is_file() and FILENAME_ANY.match(p.name)][:MAX_FILES]

    def _hashes(self, jars: list[Path]) -> dict[str, Path]:
        out = {}
        for p in jars:
            st = p.stat()
            key = (str(p), st.st_size, st.st_mtime_ns)
            h = self._hash_cache.get(key) or _sha512(p)
            self._hash_cache[key] = h
            out[h] = p
        return out

    async def _lookup(self, hashes: list[str], mc: str, loader: str) -> tuple[dict, dict]:
        cur, new = {}, {}
        loaders = LOADER_FILTER[loader]
        for i in range(0, len(hashes), CHUNK):
            part = hashes[i:i + CHUNK]
            c = await self.mods._post("/version_files", {"hashes": part, "algorithm": "sha512"})
            n = await self.mods._post("/version_files/update", {"hashes": part, "algorithm": "sha512",
                                                                "loaders": loaders, "game_versions": [mc]})
            cur.update(c if isinstance(c, dict) else {})
            new.update(n if isinstance(n, dict) else {})
        return cur, new

    @staticmethod
    def _primary(v: dict) -> dict | None:
        files = v.get("files") or []
        return next((f for f in files if f.get("primary")), files[0] if files else None)

    async def check(self, inst: dict, only: set[str] | None = None) -> dict:
        loader, mc = inst.get("loader") or "", inst.get("mc_version") or ""
        if loader not in LOADER_FILTER or not mc:
            raise ModrinthError(_t("Güncelleme denetimi için Minecraft sürümü ve Fabric/Forge/NeoForge/Paper gerekli."))
        folder = Path(inst["path"])
        jars = self._jars(folder, loader)
        if only is not None:
            jars = [p for p in jars if p.name in only]
        total = len(jars)
        items, asked = await self._check_cf(folder, jars, mc, loader)
        by_hash = await asyncio.to_thread(self._hashes, [p for p in jars if p.name not in asked])
        if not by_hash:
            return {"items": items, "checked": total, "unknown": 0}
        cur, new = await self._lookup(list(by_hash), mc, loader)
        pids = list({v.get("project_id") for v in cur.values() if isinstance(v, dict) and v.get("project_id")})
        titles = {}
        for i in range(0, len(pids), CHUNK):
            try:
                for p in await self.mods._get("/projects", {"ids": json.dumps(pids[i:i + CHUNK])}):
                    titles[p.get("id")] = str(p.get("title") or "")[:100]
            except ModrinthError:
                pass
        for h, path in by_hash.items():
            c, n = cur.get(h), new.get(h)
            if not isinstance(c, dict) or not isinstance(n, dict) or n.get("id") == c.get("id"):
                continue
            f = self._primary(n)
            if not f or (f.get("hashes") or {}).get("sha512") == h:
                continue
            items.append({"file": path.name, "title": titles.get(c.get("project_id")) or path.name,
                          "project_id": c.get("project_id"), "current": str(c.get("version_number") or "")[:60],
                          "new": str(n.get("version_number") or "")[:60], "new_type": n.get("version_type") or "release",
                          "new_id": n.get("id"), "new_file": f.get("filename"), "urls": [f.get("url") or ""], "sha1": "", "manual": False, "page": "",
                          "sha512": (f.get("hashes") or {}).get("sha512", ""), "size": int(f.get("size") or 0)})
        items.sort(key=lambda x: x["title"].lower())
        return {"items": items, "checked": total, "unknown": len(by_hash) - len(cur)}

    async def _check_cf(self, folder: Path, jars: list[Path], mc: str, loader: str) -> tuple[list[dict], set[str]]:
        """CurseForge'dan kurulmuş modların güncellemeleri → (güncellemeler, bakılan dosya adları)."""
        cf = self.mods.cf
        by_name = {p.name.removesuffix(".disabled"): p.name for p in jars}
        mine = {int(k[3:]): m for k, m in (read_mods_info(folder) or {}).get("mods", {}).items() if CF_KEY.match(k) and m.get("filename") in by_name}
        if not mine or not cf or not cf.ready:
            return [], set()
        try:
            best = await cf.latest(await cf.mods(list(mine)), mc, loader)
        except PackError as e:
            raise ModrinthError(str(e))
        items = []
        for mid, m in mine.items():
            f, rec, manual = best.get(mid, (None, None, False))
            if not rec or not str(m.get("version_id", "")).isdigit() or f["id"] <= int(m["version_id"]):
                continue
            items.append({"file": by_name[m["filename"]], "title": m["title"], "project_id": f"cf:{mid}", "current": m["version"][:60], "new": rec["version"][:60],
                          "new_type": {1: "release", 2: "beta", 3: "alpha"}.get(f.get("releaseType"), "release"), "new_id": str(f["id"]),
                          "new_file": rec["path"].rsplit("/", 1)[-1], "urls": rec["urls"], "sha1": rec["sha1"], "sha512": "", "size": rec["size"],
                          "manual": manual, "page": rec.get("page", "")})
        return items, {by_name[m["filename"]] for m in mine.values()}

    # ---------- uygula ----------
    def ensure_apply_job(self, inst: dict, files: list[str]) -> Job:
        return self.mods.jobs.start("mods", _t("Modlar güncelleniyor"), f"mods-{inst['id']}", lambda j: self._apply(j, inst, files))

    async def _apply(self, job: Job, inst: dict, files: list[str]) -> dict:
        job.update(1, "resolve", _t("Güncellemeler denetleniyor…"))
        try:
            res = await self.check(inst, set(files))
        except ModrinthError as e:
            raise JobError(str(e))
        todo = [it for it in res["items"] if not it["manual"]]
        if not todo:
            return {"count": 0, "message": _t("Güncellenecek mod bulunamadı (zaten güncel olabilir).")}
        folder = Path(inst["path"])
        target = folder / target_dir(inst["loader"])
        stamp = time.strftime("%Y%m%d-%H%M%S")
        old_dir = folder / OLD_DIR / stamp
        info = read_mods_info(folder)
        done, n = [], len(todo)
        undo = {"files": [], "mods": {}, "pack": []}
        for i, it in enumerate(todo):
            if not FILENAME.match(it["new_file"] or ""):
                raise JobError(_t('{title}: geçersiz dosya adı.', title=it['title']))
            cf = it["project_id"].startswith("cf:")
            ok = all(urlparse(u).scheme in ("https", "http") and (urlparse(u).hostname or "") in (self.mods.cf.hosts if cf else self.mods.cdn) for u in it["urls"])
            if not it["urls"] or not ok or not (it["sha512"] or it["sha1"]):
                raise JobError(_t("{title}: beklenmeyen indirme adresi reddedildi.", title=it["title"]))
            old = target / it["file"]
            disabled = old.name.endswith(".disabled")
            new_name = it["new_file"] + (".disabled" if disabled else "")
            part = target / (it["new_file"] + ".vulu-part")
            try:
                await download_file(job, it["urls"][0], part, expected_sha512=it["sha512"], expected_sha1=it["sha1"], size_hint=it["size"],
                                    start_pct=5 + 90 * i / n, span_pct=90 / n, label=f"[{i + 1}/{n}] {it['title']}")
                old_dir.mkdir(parents=True, exist_ok=True)
                if old.is_file():
                    shutil.move(str(old), str(old_dir / old.name))
                part.replace(target / new_name)
                undo["files"].append({"old": old.name, "new": new_name})
            finally:
                part.unlink(missing_ok=True)
            done.append(it)
            if info:                                         # panelin kaydını da güncelle
                base = it["file"][:-9] if disabled else it["file"]
                for k, m in info.get("mods", {}).items():
                    if m.get("filename") == base:
                        undo["mods"][k] = dict(m)
                        m.update(filename=it["new_file"], version=it["new"], version_id=it["new_id"], sha512=it["sha512"], **({"sha1": it["sha1"]} if cf else {}))
            if target.name == "mods" and (was := rename_owned(folder, f"mods/{it['file'].removesuffix('.disabled')}", f"mods/{it['new_file']}", it["new"])):
                undo["pack"].append({**was, "new": f"mods/{it['new_file']}"})
            write_json(old_dir / UNDO, undo)                 # her dosyadan sonra: yarıda kalan güncelleme de geri alınabilir
            if info:
                write_json(folder / MANIFEST, info)
        olds = sorted((p for p in (folder / OLD_DIR).iterdir() if p.is_dir()), key=lambda p: p.name) if (folder / OLD_DIR).is_dir() else []
        for p in olds[:-KEEP_OLD]:
            shutil.rmtree(p, ignore_errors=True)
        job.update(99, "done", _t("Tamamlandı"))
        return {"count": len(done), "old_dir": f"{OLD_DIR}/{stamp}",
                "message": _t('{n} mod güncellendi. Eski dosyalar {OLD_DIR}/{stamp} klasöründe.', n=len(done), OLD_DIR=OLD_DIR, stamp=stamp)}

    # ---------- son güncellemeyi geri al ----------
    @staticmethod
    def undo_info(folder: Path) -> dict | None:
        """Geri alınabilecek son güncelleme: {"stamp", "count", "names"}"""
        root = folder / OLD_DIR
        for d in sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True) if root.is_dir() else []:
            try:
                data = json.loads((d / UNDO).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            files = [f for f in data.get("files", []) if FILENAME_ANY.match(str(f.get("old", ""))) and FILENAME_ANY.match(str(f.get("new", ""))) and (d / f["old"]).is_file()]
            if files:
                return {"stamp": d.name, "count": len(files), "files": files, "mods": data.get("mods") or {}, "pack": data.get("pack") or []}
        return None

    def undo(self, folder: Path, loader: str) -> int:
        info = self.undo_info(folder)
        if not info:
            raise ModrinthError(_t("Geri alınacak bir güncelleme yok."))
        target, src = folder / target_dir(loader), folder / OLD_DIR / info["stamp"]
        for f in info["files"]:
            base = f["new"].removesuffix(".disabled")
            for name in (base, base + ".disabled"):
                (target / name).unlink(missing_ok=True)
            shutil.move(str(src / f["old"]), str(target / f["old"]))
        cur = read_mods_info(folder)
        if cur:
            for k, m in info["mods"].items():
                if k in cur.get("mods", {}):
                    cur["mods"][k] = m
            write_json(folder / MANIFEST, cur)
        for p in info["pack"]:
            rename_owned(folder, p["new"], p["path"], p["v"])
        shutil.rmtree(src, ignore_errors=True)
        return info["count"]
