"""Paket kurulumunun uçtan uca davranışı: dört kaynak, güncelleme, elle yükleme, yedek ve geri alma."""
import asyncio
import json
from pathlib import Path

import pytest

from conftest import jar, make_instance, make_zip, run, sha1, sha512
from app.db import get_instance
from app.services import packcore, packs as packsvc, vuluapi
from app.services.container import backups, jobs, launcher, modupdater, packs, process_manager as pm

PACK = "a" * 24
CDN = "https://cdn.modrinth.com/data"
FORGE = "https://edge.forgecdn.net/files"


@pytest.fixture(autouse=True)
def fresh():
    packs._plans.clear()
    packs.provider("curseforge").cf._memo.clear()
    packs.provider("curseforge")._manifests.clear()
    packs.provider("ftb")._memo.clear()
    for f in (Path(vuluapi.ACCOUNT_FILE).parent / "cache").rglob("*.zip") if (Path(vuluapi.ACCOUNT_FILE).parent / "cache").is_dir() else []:
        f.unlink()
    vuluapi.ACCOUNT_FILE.write_text(json.dumps({"username": "u", "token": "vpt_x"}), encoding="utf-8")


@pytest.fixture
def fabric(net):
    """Fabric'in sürüm servisi ve başlatıcı jar'ı."""
    net.on(r"meta\.fabricmc\.net/v2/versions/game$", [{"version": "1.21.1", "stable": True}, {"version": "1.20.1", "stable": True}])
    net.on(r"meta\.fabricmc\.net/v2/versions/loader$", [{"version": "0.17.0", "stable": True}, {"version": "0.16.9", "stable": True}, {"version": "0.16.5", "stable": True}])
    net.on(r"meta\.fabricmc\.net/v2/versions/installer$", [{"version": "1.0.1", "stable": True}])
    net.on(r"/server/jar$", lambda r: b"PK" + str(r.url).encode() + b"0" * 20000)
    net.on(r"api\.modrinth\.com/v2/version_files$", {}, "POST")
    net.on(r"api\.modrinth\.com/v2/projects", [])
    return net


def mod(name, data, *, source="modrinth", pid=None, **kw):
    pid = pid or name.upper()
    url = f"{CDN}/{pid}/versions/V1/{name}.jar" if source == "modrinth" else f"{FORGE}/{name}.jar"
    m = {"source": source, "projectId": pid, "versionId": "V1", "title": name, "versionNumber": kw.pop("ver", "1"), "type": "mod",
         "file": f"mods/{kw.pop('file', name)}.jar", "url": url, "sha1": sha1(data), "size": len(data), **kw}
    if source == "modrinth":
        m["sha512"] = sha512(data)
    return m


def vulu_pack(net, rev, mods, overrides=None, **kw):
    z = make_zip(overrides or {"config/a.txt": "a"})
    p = {"id": PACK, "name": "Deneme", "author": "u", "mcVersion": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.9", "revision": rev,
         "mods": mods, "overridesSize": len(z), **kw}
    net.on(rf"vulu\.test/api/packs/{PACK}$", p)
    net.on(rf"vulu\.test/api/packs/{PACK}/overrides$", z)
    packs._plans.clear()
    return p


def prepare(inst):
    """Bekleyen kurulumu yapar → (hata mesajı ya da "", konsol)."""
    errors = []
    iid = inst["id"]

    async def go():
        q = pm.subscribe(iid)
        launcher.install_pending(get_instance(iid))
        await launcher._prep[iid]
        while not q.empty():
            m = q.get_nowait()
            if m["type"] == "error":
                errors.append(m["message"])
    run(go())
    return (errors[0] if errors else ""), "\n".join(pm.history(iid))


def update(inst, version, **kw):
    async def go():
        res = await launcher.update_pack(get_instance(inst["id"]), version, **kw)
        if t := launcher._prep.get(inst["id"]):
            await t
        return res
    return run(go())


def names(inst):
    d = Path(inst["path"]) / "mods"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def vulu_instance(rev=1, **kw):
    return make_instance(vulu_pack_id=PACK, vulu_pack_revision=rev, **kw)


# ---------------------------------------------------------------- vulu Packs
def test_vulu_installs_curseforge_and_modrinth_mods(fabric):
    a, b, c = jar("a"), jar("b"), jar("c", client=True)
    mods = [mod("a", a), mod("b", b, source="curseforge", pid="77"), mod("c", c, source="curseforge", pid="78"),
            {**mod("p", b"x"), "type": "resourcepack", "file": "resourcepacks/p.zip"}]
    for n, d in (("a", a), ("b", b), ("c", c)):
        fabric.file(next(m["url"] for m in mods if m["title"] == n), d)
    vulu_pack(fabric, 1, mods, {"config/a.txt": "1", "options.txt": "istemci", "mods/ozel.jar": jar("ozel")})
    inst = vulu_instance()
    err, log = prepare(inst)
    assert err == ""
    assert names(inst) == ["a.jar", "b.jar", "ozel.jar"]
    assert not (Path(inst["path"]) / "options.txt").exists()
    have = packsvc.installed(get_instance(inst["id"]))
    why = {s["title"]: s["reason"] for s in have["skipped"]}
    assert why == {"c": "client", "p": "resource"}
    assert not packsvc.needs_install(get_instance(inst["id"]))
    assert not (Path(inst["path"]) / packcore.STAGING).exists()


def test_modrinth_marks_curseforge_file_as_client_only(fabric):
    a = jar("a")
    fabric.on(r"/version_files$", {sha1(a): {"project_id": "PA"}}, "POST")
    fabric.on(r"/v2/projects", [{"id": "PA", "server_side": "unsupported"}])
    vulu_pack(fabric, 1, [mod("a", a, source="curseforge", pid="5")])
    inst = vulu_instance()
    assert prepare(inst)[0] == ""
    assert names(inst) == [] and packsvc.installed(inst)["skipped"][0]["reason"] == "client"


def test_vulu_mirror_is_used_when_source_fails(fabric):
    a = jar("a")
    m = mod("a", a, mirrored=True)
    fabric.on(r"cdn\.modrinth\.com", 404)
    seen = []
    fabric.on(rf"vulu\.test/api/packs/blob/{sha1(a)}$", lambda r: seen.append(r.headers.get("authorization")) or a)
    vulu_pack(fabric, 1, [m])
    inst = vulu_instance()
    assert prepare(inst)[0] == ""
    assert names(inst) == ["a.jar"] and seen == ["Bearer vpt_x"]


def test_token_is_not_sent_to_other_hosts(fabric):
    a, auth = jar("a"), []
    fabric.on(r"cdn\.modrinth\.com", lambda r: auth.append(r.headers.get("authorization")) or a)
    vulu_pack(fabric, 1, [mod("a", a)])
    prepare(vulu_instance())
    assert auth == [None]


def test_manual_files_wait_for_upload(fabric, tmp_path):
    a, b = jar("a"), jar("b")
    fabric.file(mod("a", a)["url"], a)
    manual = {**mod("b", b, source="curseforge", pid="9"), "manual": True, "url": "https://www.curseforge.com/minecraft/mc-mods/b/download/9"}
    vulu_pack(fabric, 1, [mod("a", a), manual])
    inst = vulu_instance()
    err, log = prepare(inst)
    assert "elle" in err and names(inst) == []                  # sunucuya hiçbir şey yazılmadı
    wait = packsvc.pending_manual(inst)
    assert [m["title"] for m in wait] == ["b"] and wait[0]["page"].startswith("https://www.curseforge.com/")
    bad, good = tmp_path / "x", tmp_path / "farkli-ad.jar"
    bad.write_bytes(b"baska"); good.write_bytes(b)
    assert packcore.accept_manual(Path(inst["path"]), wait, bad) is None
    assert packcore.accept_manual(Path(inst["path"]), wait, good)["title"] == "b"
    assert packsvc.pending_manual(inst) == []
    n = len([c for c in fabric.calls if "cdn.modrinth.com" in c])
    assert prepare(inst)[0] == "" and names(inst) == ["a.jar", "b.jar"]
    assert len([c for c in fabric.calls if "cdn.modrinth.com" in c]) == n      # inen dosya yeniden indirilmedi


def test_manual_file_already_in_mods_or_skipped(fabric):
    b, c = jar("b"), jar("c")
    ms = [{**mod(n, d, source="curseforge", pid=n), "manual": True} for n, d in (("b", b), ("c", c))]
    vulu_pack(fabric, 1, ms)
    inst = vulu_instance()
    (Path(inst["path"]) / "mods").mkdir()
    (Path(inst["path"]) / "mods" / "elle-koydum.jar").write_bytes(b)
    prepare(inst)
    assert [m["title"] for m in packsvc.pending_manual(inst)] == ["c"]
    packcore.add_user_skips(Path(inst["path"]), "r1", {sha1(c)})
    assert prepare(inst)[0] == ""
    assert names(inst) == ["elle-koydum.jar"]                   # aynı içerik ikinci kez kurulmaz
    assert [s["reason"] for s in packsvc.installed(inst)["skipped"]] == ["user"]


def test_page_link_only_to_curseforge(fabric):
    m = {**mod("b", jar("b"), source="curseforge", pid="9"), "manual": True, "url": "https://kotu.example/b.jar"}
    vulu_pack(fabric, 1, [m])
    inst = vulu_instance()
    prepare(inst)
    assert packsvc.pending_manual(inst)[0]["page"] == "https://www.curseforge.com/minecraft"


def _installed_v1(net):
    a, b, u = jar("a"), jar("b"), jar("benim")
    ms = [mod("a", a), mod("b", b, source="curseforge", pid="77")]
    for m, d in zip(ms, (a, b)):
        net.file(m["url"], d)
    vulu_pack(net, 1, ms, {"config/a.txt": "1", "config/b.txt": "1", "config/c.txt": "1"})
    inst = vulu_instance()
    assert prepare(inst)[0] == ""
    root = Path(inst["path"])
    (root / "mods" / "benim.jar").write_bytes(u)
    (root / "world").mkdir()
    (root / "world" / "level.dat").write_text("dunya1")
    return inst, root, a, b


def test_update_backs_up_removes_only_pack_files_and_rolls_back(fabric):
    inst, root, a, b = _installed_v1(fabric)
    (root / "config" / "b.txt").write_text("benim ayarim")       # paket değiştirmeyecek → kalır
    (root / "config" / "c.txt").write_text("benim ayarim")       # paket değiştirecek → yenilenir, eskisi saklanır
    a2 = jar("a", version="2")
    m2 = mod("a", a2, file="a-2", ver="2"); m2["url"] = f"{CDN}/A/versions/V2/a-2.jar"
    fabric.file(m2["url"], a2)
    vulu_pack(fabric, 2, [m2], {"config/a.txt": "2", "config/b.txt": "1", "config/c.txt": "2"}, loaderVersion="0.17.0")
    res = update(inst, "r2")
    assert res["updated"] and res["preparing"]
    assert names(inst) == ["a-2.jar", "benim.jar"]
    assert (root / "config" / "a.txt").read_text() == "2"
    assert (root / "config" / "b.txt").read_text() == "benim ayarim"
    assert (root / "config" / "c.txt").read_text() == "2"
    saved = list((root / packcore.OLD_CONFIG).rglob("c.txt"))
    assert len(saved) == 1 and saved[0].read_text() == "benim ayarim"
    assert json.loads((root / ".vulu-jar.json").read_text(encoding="utf-8"))["build"] == "0.17.0"     # paketin yükleyici sürümü uygulandı
    now = get_instance(inst["id"])
    assert now["vulu_pack_revision"] == 2 and now["pack_options"] is None
    back = packsvc.installed(now)["previous"]["backup"]
    assert back and "paket-oncesi" in back

    (root / "world" / "level.dat").write_text("dunya2")

    async def rollback():
        job = backups.ensure_restore_job(now, back, keep_world=True)
        async for s in job.watch():
            pass
        assert job.status == "done", job.error
    run(rollback())
    assert names(inst) == ["a.jar", "b.jar", "benim.jar"]
    assert (root / "world" / "level.dat").read_text() == "dunya2"
    assert get_instance(inst["id"])["vulu_pack_revision"] == 1
    assert not packsvc.needs_install(get_instance(inst["id"]))
    assert json.loads((root / ".vulu-jar.json").read_text(encoding="utf-8"))["build"] == "0.16.9"


def test_mod_that_cannot_be_installed_is_not_deleted(fabric):
    inst, root, a, b = _installed_v1(fabric)
    broken = {**mod("b", b, source="curseforge", pid="77"), "url": "https://baska.example/b.jar"}
    vulu_pack(fabric, 2, [mod("a", a), broken])
    update(inst, "r2")
    assert "b.jar" in names(inst)
    assert {"b": "host"} == {s["title"]: s["reason"] for s in packsvc.installed(inst)["skipped"]}


def test_disabled_mod_stays_disabled_after_update(fabric):
    inst, root, a, b = _installed_v1(fabric)
    (root / "mods" / "b.jar").rename(root / "mods" / "b.jar.disabled")
    b2 = jar("b", version="2")
    m = {**mod("b", b2, source="curseforge", pid="77", file="b-2"), "url": f"{FORGE}/b-2.jar"}
    fabric.file(m["url"], b2)
    vulu_pack(fabric, 2, [mod("a", a), m])
    update(inst, "r2")
    assert names(inst) == ["a.jar", "b-2.jar.disabled", "benim.jar"]


def test_failed_download_leaves_server_untouched(fabric, monkeypatch):
    inst, root, a, b = _installed_v1(fabric)

    async def no_sleep(_s):
        return None
    monkeypatch.setattr(packcore.asyncio, "sleep", no_sleep)
    m = mod("yeni", jar("yeni"))
    fabric.on(r"yeni\.jar$", 500)
    vulu_pack(fabric, 2, [m])
    update(inst, "r2")
    assert names(inst) == ["a.jar", "b.jar", "benim.jar"]
    now = get_instance(inst["id"])
    assert packsvc.needs_install(now)
    launcher.cancel_pack_update(now)
    assert not packsvc.needs_install(get_instance(inst["id"]))


def test_tampered_file_is_rejected(fabric, monkeypatch):
    async def no_sleep(_s):
        return None
    monkeypatch.setattr(packcore.asyncio, "sleep", no_sleep)
    m = mod("a", jar("a"), source="curseforge", pid="1")
    fabric.file(m["url"], jar("sahte"))
    vulu_pack(fabric, 1, [m])
    inst = vulu_instance()
    assert "doğrulanamadı" in prepare(inst)[0] and names(inst) == []


def test_platform_change_needs_confirmation(fabric):
    from app.services.launcher import PlatformChange
    inst, root, a, b = _installed_v1(fabric)
    vulu_pack(fabric, 2, [mod("a", a)], mcVersion="1.20.1", loaderVersion="0.16.5")
    with pytest.raises(PlatformChange):
        update(inst, "r2")
    update(inst, "r2", allow_change=True)
    now = get_instance(inst["id"])
    assert now["mc_version"] == "1.20.1" and not packsvc.needs_install(now)
    assert json.loads((root / ".vulu-jar.json").read_text(encoding="utf-8"))["version"] == "1.20.1"


def test_legacy_manifest_is_understood(fabric):
    """0.4.x ile kurulmuş vulu sunucusu: yeniden kurulmaz, güncellenince yalnızca paketin eski modları kalkar."""
    a = jar("a")
    inst = vulu_instance(rev=3)
    root = Path(inst["path"])
    (root / "mods").mkdir()
    for n in ("eski.jar", "a.jar", "elle.jar"):
        (root / "mods" / n).write_bytes(a if n == "a.jar" else jar(n))
    (root / ".vulu-pack.json").write_text(json.dumps({"pack_id": PACK, "name": "Deneme", "revision": 3, "mods": ["mods/eski.jar", "mods/a.jar"]}))
    (root / ".vulu-modpack.json").write_text(json.dumps({"slug": f"vulu:{PACK}", "version_id": "r3"}))
    assert not packsvc.needs_install(inst)
    fabric.file(mod("a", a)["url"], a)
    vulu_pack(fabric, 4, [mod("a", a)])
    update(inst, "r4")
    assert names(inst) == ["a.jar", "elle.jar"]
    assert not (root / ".vulu-pack.json").exists()


def test_preview_lists_changes(fabric):
    inst, root, a, b = _installed_v1(fabric)
    a2, c = jar("a", version="2"), jar("c")
    m2 = {**mod("a", a2, file="a-2", ver="2"), "url": f"{CDN}/A/versions/V2/a-2.jar"}
    vulu_pack(fabric, 2, [m2, mod("c", c)])

    async def go():
        job = packs.ensure_preview_job(get_instance(inst["id"]), "r2")
        async for _ in job.watch():
            pass
        assert job.status == "done", job.error
        return job.result
    r = run(go())
    assert r["added"] == ["c"] and r["removed"] == ["b"] and r["updated"] == [{"title": "a", "from": "1", "to": "2"}]


# ---------------------------------------------------------------- CurseForge
def cf_file(fid, mid, data, name=None, **kw):
    return {"id": fid, "modId": mid, "displayName": name or f"m{mid}", "fileName": name or f"m{mid}.jar", "fileLength": len(data), "releaseType": 1,
            "downloadUrl": f"{FORGE}/{fid}/{name or f'm{mid}.jar'}", "hashes": [{"algo": 1, "value": sha1(data)}, {"algo": 2, "value": "0" * 32}],
            "gameVersions": ["1.21.1", "Fabric"], "dependencies": [], "fileDate": "2026-01-01", "isAvailable": True, **kw}


def cf_mod(mid, cls=6, **kw):
    return {"id": mid, "name": f"Mod {mid}", "slug": f"mod-{mid}", "classId": cls, "links": {"websiteUrl": f"https://www.curseforge.com/minecraft/mc-mods/mod-{mid}"}, **kw}


def cf_api(net, mods, files):
    mm, ff = {m["id"]: m for m in mods}, {f["id"]: f for f in files}
    body = lambda r: json.loads(r.content)
    net.on(r"/curseforge/mods/(\d+)$", lambda r: {"data": mm[int(str(r.url).rsplit("/", 1)[1])]}, "GET")
    net.on(r"/curseforge/mods/\d+/files", lambda r: {"data": [f for f in files if f"/mods/{f['modId']}/" in str(r.url)], "pagination": {"totalCount": 1}}, "GET")
    net.on(r"/curseforge/mods$", lambda r: {"data": [mm[i] for i in body(r)["modIds"] if i in mm]}, "POST")
    net.on(r"/curseforge/files$", lambda r: {"data": [ff[i] for i in body(r)["fileIds"] if i in ff]}, "POST")


def test_curseforge_pack(fabric):
    d = {i: jar(f"m{i}") for i in range(1, 8)}
    man = {"minecraft": {"version": "1.21.1", "modLoaders": [{"id": "fabric-0.16.5", "primary": True}]}, "name": "P", "version": "1", "overrides": "overrides",
           "files": [{"projectID": i, "fileID": 100 + i, "required": i != 5} for i in range(1, 8)]}
    z = make_zip({"manifest.json": b"\xef\xbb\xbf" + json.dumps(man).encode(), "overrides/config/x.txt": "x", "overrides/options.txt": "o",
                  "overrides/kotu.bat": "x"})
    server = make_zip({f"paket/mods/m{i}.jar": b"" for i in (1, 3, 4)})
    pack_file = cf_file(900, 500, z, "paket.zip", serverPackFileId=901)
    files = [cf_file(100 + i, i, d[i]) for i in (1, 2, 4, 5)] + [cf_file(103, 3, d[3], downloadUrl=None), cf_file(107, 7, d[7]), pack_file, cf_file(901, 500, server, "server.zip")]
    cf_api(fabric, [cf_mod(i) for i in (1, 2, 3, 4, 5, 6)] + [cf_mod(7, 12), cf_mod(500, 4471)], files)
    for f, data in [(f, d[f["modId"]]) for f in files if f["modId"] < 10 and f["downloadUrl"]] + [(files[-2], z), (files[-1], server)]:
        fabric.file(f["downloadUrl"], data)
    info = run(packs.info("curseforge", "500"))
    assert (info["mc_version"], info["loader"], info["loader_version"]) == ("1.21.1", "fabric", "0.16.5")
    inst = make_instance(modpack_provider="curseforge", modpack_slug="500", modpack_version="900")
    err, log = prepare(inst)
    assert "elle" in err
    wait = packsvc.pending_manual(inst)
    assert [m["page"] for m in wait] == ["https://www.curseforge.com/minecraft/mc-mods/mod-3/download/103"]
    src = Path(inst["path"]) / "yuklenen"
    src.write_bytes(d[3])
    packcore.accept_manual(Path(inst["path"]), wait, src)
    assert prepare(inst)[0] == ""
    assert names(inst) == ["m1.jar", "m3.jar", "m4.jar"]
    why = {s["title"]: s["reason"] for s in packsvc.installed(inst)["skipped"]}
    assert why == {"Mod 2": "client", "Mod 5": "optional", "Mod 6": "gone", "Mod 7": "resource"}
    assert (Path(inst["path"]) / "config" / "x.txt").read_text() == "x"
    assert not (Path(inst["path"]) / "kotu.bat").exists()


def test_curseforge_needs_account(net):
    vuluapi.ACCOUNT_FILE.unlink()
    with pytest.raises(packcore.PackError, match="vulu hesab"):
        run(packs.provider("curseforge").search("x"))


def test_curseforge_401_keeps_account(net):
    net.on(r"/curseforge/search", 401)
    with pytest.raises(packcore.PackError):
        run(packs.provider("curseforge").search("x"))
    assert vuluapi.account()


# ---------------------------------------------------------------- FTB
def ftb_version(vid, files, **kw):
    return {"id": vid, "name": f"1.{vid}", "type": "release", "updated": vid, "targets": [
        {"type": "game", "name": "minecraft", "version": "1.21.1"}, {"type": "modloader", "name": "fabric", "version": "0.16.5"}], "files": files, **kw}


def ftb_file(name, data, path="./mods", **kw):
    return {"name": name, "path": path, "url": f"https://files.feed-the-beast.com/{sha1(data)}", "mirrors": [], "sha1": sha1(data),
            "hashes": {"sha1": sha1(data), "sha512": sha512(data)}, "size": len(data), "clientonly": False, "serveronly": False, "type": "mod", **kw}


def test_ftb_pack_install_and_update(fabric):
    a, b, c, cfg = jar("a"), jar("b"), jar("c"), b"ayar"
    v1 = ftb_version(1, [ftb_file("a.jar", a), ftb_file("b.jar", b, curseforge={"project": 5, "file": 6}), ftb_file("c.jar", c, clientonly=True),
                         ftb_file("x.toml", cfg, "./config", type="config"), ftb_file("server.properties", b"motd=FTB\nlevel-type=x\n", "./", type="config")])
    v2 = ftb_version(2, [ftb_file("a.jar", a), ftb_file("kotu.jar", b, "../../dis")])
    pack = {"id": 7, "name": "FTB Deneme", "status": "success", "versions": [{k: v for k, v in x.items() if k != "files"} for x in (v1, v2)]}
    fabric.on(r"feed-the-beast\.com/v1/modpacks/public/modpack/7$", pack)
    fabric.on(r"/modpack/7/1$", v1); fabric.on(r"/modpack/7/2$", v2)
    for d in (a, b, c, cfg, b"motd=FTB\nlevel-type=x\n"):
        fabric.file(f"https://files.feed-the-beast.com/{sha1(d)}", d)
    inst = make_instance(modpack_provider="ftb", modpack_slug="7", modpack_version="1")
    root = Path(inst["path"])
    (root / "server.properties").write_text("motd=Benim\n")
    assert prepare(inst)[0] == ""
    assert names(inst) == ["a.jar", "b.jar"] and (root / "config" / "x.toml").read_bytes() == cfg
    assert "motd=Benim" in (root / "server.properties").read_text() and "level-type=x" in (root / "server.properties").read_text()
    assert run(packs.latest(get_instance(inst["id"])))["newer"]
    update(inst, "2")
    assert names(inst) == ["a.jar"] and not (root / "config" / "x.toml").exists()
    assert (root / "server.properties").exists()
    assert not (root.parent.parent / "dis").exists()


def test_ftb_search_hides_unsupported(fabric):
    old = ftb_version(1, [])
    old["targets"] = [{"type": "game", "name": "minecraft", "version": "1.7.10"}, {"type": "modloader", "name": "forge", "version": "10"}]
    fabric.on(r"/modpack/popular/installs/", {"packs": [1, 2]})
    fabric.on(r"/modpack/1$", {"id": 1, "name": "Eski", "versions": [old]})
    fabric.on(r"/modpack/2$", {"id": 2, "name": "Yeni", "versions": [ftb_version(3, [])], "installs": 5})
    r = run(packs.provider("ftb").search(""))
    assert [h["title"] for h in r["hits"]] == ["Yeni"]


# ---------------------------------------------------------------- Modrinth
def mrpack(net, vid, files, overrides=None, loader="0.16.5"):
    idx = {"formatVersion": 1, "game": "minecraft", "dependencies": {"minecraft": "1.21.1", "fabric-loader": loader}, "files": [
        {"path": f"mods/{n}.jar", "hashes": {"sha512": sha512(d), "sha1": sha1(d)}, "downloads": [f"{CDN}/{n.upper()}1/versions/V{vid}/{n}.jar"],
         "fileSize": len(d), "env": {"client": "required", "server": e}} for n, d, e in files]}
    z = make_zip({"modrinth.index.json": json.dumps(idx), **{f"overrides/{k}": v for k, v in (overrides or {}).items()}})
    url = f"{CDN}/PROJ/versions/{vid}/p.mrpack"
    net.file(url, z)
    for n, d, _e in files:
        net.file(f"{CDN}/{n.upper()}1/versions/V{vid}/{n}.jar", d)
    return {"id": vid, "project_id": "PROJ", "version_number": vid, "version_type": "release", "loaders": ["fabric"], "game_versions": ["1.21.1"],
            "files": [{"primary": True, "filename": "p.mrpack", "url": url, "size": len(z), "hashes": {"sha512": sha512(z)}}]}


def test_modrinth_pack_update_from_old_panel_record(fabric):
    """0.4.x'in kaydında dosya listesi yok: eski sürümün listesi paketten çıkarılıp yalnızca o dosyalar kaldırılır."""
    aaa, bbb, ccc = jar("aaa"), jar("bbb"), jar("ccc")
    v1 = mrpack(fabric, "VER1", [("aaa", aaa, "required"), ("bbb", bbb, "required"), ("ccc", ccc, "unsupported")], {"mods/ek.jar": jar("ek")})
    v2 = mrpack(fabric, "VER2", [("aaa", aaa, "required")])
    fabric.on(r"/v2/project/paket$", {"id": "PROJ", "slug": "paket", "title": "Paket", "project_type": "modpack", "server_side": "required"})
    fabric.on(r"/v2/version/VER1$", v1); fabric.on(r"/v2/version/VER2$", v2)
    fabric.on(r"/v2/project/PROJ/version$", [v2, v1])
    inst = make_instance(modpack_slug="paket", modpack_version="VER1")
    root = Path(inst["path"])
    (root / "mods").mkdir()
    for n, d in (("aaa", aaa), ("bbb", bbb), ("ek", jar("ek")), ("elle", jar("elle"))):
        (root / "mods" / f"{n}.jar").write_bytes(d)
    (root / ".vulu-modpack.json").write_text(json.dumps({"slug": "paket", "title": "Paket", "version_id": "VER1", "version": "VER1", "mc": "1.21.1"}))
    update(inst, "VER2")
    assert names(inst) == ["aaa.jar", "elle.jar"]


@pytest.mark.parametrize("path,ok", [
    ("mods/a.jar", True), ("config/x/y.toml", True), ("../a", False), ("/etc/passwd", False), ("a/../b", False), ("eula.txt", False), ("eula.txt.", False),
    ("mods/a.exe", False), ("run.sh", False), ("C:/x", False), ("a\\b", False), ("libraries/x.jar", False), (".vulu-modpack.json", False), ("", False),
    ("mods/ad\n.jar", False), (".vulu-staging/x", False), ("LOGS/x", False),
])
def test_safe_rel(path, ok):
    assert bool(packcore.safe_rel(path)) is ok


# ---------------------------------------------------------------- tek tek güncellenmiş paket modu
def test_individually_updated_pack_mod_is_not_duplicated(fabric):
    inst, root, a, _b = _installed_v1(fabric)
    a15 = jar("a", version="1.5")
    v = lambda i, d, n: {"id": i, "project_id": "A", "version_number": i, "version_type": "release",
                         "files": [{"primary": True, "filename": n, "url": f"{CDN}/A/versions/{i}/{n}", "size": len(d), "hashes": {"sha512": sha512(d)}}]}
    fabric.on(r"/version_files$", {sha512(a): v("1", a, "a.jar")}, "POST")
    fabric.on(r"/version_files/update$", {sha512(a): v("15", a15, "a-1.5.jar")}, "POST")
    fabric.file(f"{CDN}/A/versions/15/a-1.5.jar", a15)

    def apply():
        async def go():
            j = modupdater.ensure_apply_job(get_instance(inst["id"]), ["a.jar"])
            async for _ in j.watch():
                pass
            assert j.status == "done", j.error
        run(go())
    owned = lambda: packcore.read_pack_info(root)["owned"]
    apply()
    assert names(inst) == ["a-1.5.jar", "b.jar", "benim.jar"] and owned()["mods/a-1.5.jar"]["v"] == "15" and "mods/a.jar" not in owned()
    modupdater.undo(root, "fabric")
    assert names(inst) == ["a.jar", "b.jar", "benim.jar"] and owned()["mods/a.jar"]["v"] == "1" and "mods/a-1.5.jar" not in owned()
    apply()
    a2 = jar("a", version="2")
    m2 = mod("a", a2, file="a-2", ver="2"); m2["url"] = f"{CDN}/A/versions/V2/a-2.jar"
    fabric.file(m2["url"], a2)
    vulu_pack(fabric, 2, [m2], {"config/a.txt": "2"})
    assert update(inst, "r2")["updated"]
    assert names(inst) == ["a-2.jar", "benim.jar"]


# ---------------------------------------------------------------- hazırlık sırasında beklenmeyen durumlar
def test_unexpected_error_does_not_leave_server_preparing(fabric, monkeypatch):
    inst, _root, _a, _b = _installed_v1(fabric)
    vulu_pack(fabric, 2, [])

    async def boom(*_a, **_k):
        raise PermissionError("dosya kilitli")
    monkeypatch.setattr(launcher, "_before_pack", boom)
    update(inst, "r2")
    assert pm.status(inst["id"]) == "stopped" and not launcher._prep
    assert get_instance(inst["id"])["status"] == "stopped"


# ---------------------------------------------------------------- "yeni sürüm var" kuralı
def test_newer_version_rule():
    v = lambda i, typ="release", mc="1.21.1", ok=True: {"id": i, "type": typ, "mc": mc, "supported": ok}
    pick = lambda vs, have: (packsvc.newer_version(vs, have) or {}).get("id")
    beta = [v("b2", "beta", "26.4.1"), v("b1", "beta", "26.4.1"), v("r1", mc="26.1.2")]
    assert pick(beta, "b2") is None                                           # kararlı ama daha eski sürüm "yeni" değildir
    assert pick(beta, "b1") == "b2" and pick(beta, "r1") is None              # beta yalnızca beta kullanana önerilir
    late = [v("eski-duzeltme", mc="1.20.1"), v("c", ok=False), v("b"), v("a")]
    assert pick(late, "a") == "b" and pick(late, "b") is None
    assert pick(late, "listede-yok") == "eski-duzeltme"
