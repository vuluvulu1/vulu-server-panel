"""Tek tek mod kurulumu (Modrinth / CurseForge / elle), toplu işlemler, güncelleme ve geri alma, çökme analizi."""
import json
import time
from pathlib import Path

import pytest

from conftest import jar, make_instance, run, sha1, sha512
from test_packs import CDN, FORGE, cf_api, cf_file, cf_mod
from app.services import vuluapi
from app.services.container import curseforge, mods, modupdater
from app.services.crash import analyze
from app.services.modrinth import MANIFEST, ModrinthError, read_mods_info


@pytest.fixture(autouse=True)
def fresh():
    curseforge._memo.clear()
    vuluapi.ACCOUNT_FILE.write_text(json.dumps({"username": "u", "token": "vpt_x"}), encoding="utf-8")


def wait(job):
    async def go():
        j = job()
        async for _ in j.watch():
            pass
        return j
    return run(go())


def folder(inst):
    d = Path(inst["path"])
    (d / "mods").mkdir(exist_ok=True)
    return d


def names(inst):
    return sorted(p.name for p in (Path(inst["path"]) / "mods").iterdir())


def add(inst, slug, source="curseforge"):
    return wait(lambda: mods.ensure_add_job(inst["id"], Path(inst["path"]), "1.21.1", "fabric", slug, source))


def cf_setup(net, *specs):
    """specs: (mod kimliği, jar, ek dosya alanları)"""
    files = [cf_file(100 + i, i, d, **kw) for i, d, kw in specs]
    cf_api(net, [cf_mod(i) for i, _d, _kw in specs], files)
    for f, (_i, d, _kw) in zip(files, specs):
        if f["downloadUrl"]:
            net.file(f["downloadUrl"], d)
    net.on(r"/v2/version_files$", {}, "POST")
    return files


def test_curseforge_mod_with_dependency(net):
    cf_setup(net, (1, jar("a"), {"dependencies": [{"modId": 2, "relationType": 3}, {"modId": 9, "relationType": 2}]}), (2, jar("b"), {}))
    inst = make_instance()
    j = add(inst, "1")
    assert j.status == "done", j.error
    assert names(inst) == ["m1.jar", "m2.jar"]
    items = {x["file"]: x for x in mods.installed_list(folder(inst), "fabric")}
    assert (items["m1.jar"]["kind"], items["m1.jar"]["origin"], items["m2.jar"]["kind"]) == ("added", "CurseForge", "dependency")


def test_dependency_already_there_is_not_duplicated(net):
    cf_setup(net, (1, jar("a"), {"dependencies": [{"modId": 2, "relationType": 3}]}), (2, jar("fabric-api"), {}))
    inst = make_instance()
    (folder(inst) / "mods" / "fabric-api-9.jar").write_bytes(jar("fabric-api", version="9"))
    assert add(inst, "1").status == "done"
    assert names(inst) == ["fabric-api-9.jar", "m1.jar"]
    j = add(inst, "2")
    assert j.status == "error" and "zaten kurulu" in j.error


def test_client_mod_is_refused(net):
    cf_setup(net, (1, jar("a", client=True), {}))
    inst = make_instance()
    j = add(inst, "1")
    assert j.status == "error" and "istemci" in j.error and names(inst) == []


def test_manual_mod_waits_for_upload(net, tmp_path):
    a = jar("a")
    cf_setup(net, (1, a, {"downloadUrl": None, "dependencies": [{"modId": 2, "relationType": 3}]}), (2, jar("b"), {}))
    inst = make_instance()
    d = folder(inst)
    j = add(inst, "1")
    assert j.status == "done" and j.result["manual"] == 1 and names(inst) == ["m2.jar"]
    wait_list = read_mods_info(d)["manual"]
    assert wait_list[0]["page"] == "https://www.curseforge.com/minecraft/mc-mods/mod-1/download/101"
    tmp = tmp_path / "x"
    tmp.write_bytes(a)
    r = mods.accept_upload(d, "fabric", tmp, "tarayici (1).jar")
    assert r["matched"] and names(inst) == ["m1.jar", "m2.jar"]
    info = read_mods_info(d)
    assert info["manual"] == [] and "cf:1" in info["extra"]


def test_plain_upload_rules(tmp_path):
    inst = make_instance()
    d = folder(inst)

    def up(data, name):
        t = tmp_path / "x"
        t.write_bytes(data)
        return mods.accept_upload(d, "fabric", t, name)
    assert up(jar("a"), "Güzel Mod's & Co.jar")["same_mod"] == []
    assert up(jar("a", version="2"), "a-2.jar")["same_mod"] == ["Güzel Mod's & Co.jar"]
    for data, name in ((b"zip degil", "b.jar"), (jar("a"), "a-2.jar"), (jar("a"), "..\\x.jar"), (jar("a"), ".gizli.jar")):
        with pytest.raises(ModrinthError):
            up(data, name)


def test_curseforge_update_and_undo(net):
    old, new = jar("a"), jar("a", version="2")
    f_old, f_new = cf_file(101, 1, old), cf_file(105, 1, new, "m1-2.jar")
    idx = [{"gameVersion": "1.21.1", "fileId": 105, "releaseType": 1, "modLoader": 4}, {"gameVersion": "1.21.1", "fileId": 109, "releaseType": 2, "modLoader": 4},
           {"gameVersion": "1.20.1", "fileId": 120, "releaseType": 1, "modLoader": 4}]
    cf_api(net, [cf_mod(1, latestFilesIndexes=idx)], [f_old, f_new])
    net.on(r"/v2/version_files", {}, "POST")
    net.file(f_new["downloadUrl"], new)
    inst = make_instance()
    d = folder(inst)
    (d / "mods" / "m1.jar.disabled").write_bytes(old)
    rec = {"slug": "mod-1", "title": "Mod 1", "version_id": "101", "version": "m1.jar", "filename": "m1.jar", "sha512": "", "sha1": sha1(old), "source": "curseforge"}
    (d / MANIFEST).write_text(json.dumps({"requested": [], "extra": ["cf:1"], "mods": {"cf:1": rec}}))
    r = run(modupdater.check(inst))
    assert [(i["file"], i["new_id"]) for i in r["items"]] == [("m1.jar.disabled", "105")]
    j = wait(lambda: modupdater.ensure_apply_job(inst, ["m1.jar.disabled"]))
    assert j.status == "done", j.error
    assert names(inst) == ["m1-2.jar.disabled"] and read_mods_info(d)["mods"]["cf:1"]["version_id"] == "105"
    assert modupdater.undo_info(d)["count"] == 1
    assert modupdater.undo(d, "fabric") == 1
    assert names(inst) == ["m1.jar.disabled"] and read_mods_info(d)["mods"]["cf:1"]["version_id"] == "101"
    assert modupdater.undo_info(d) is None


def test_modrinth_update_rejects_foreign_host(net):
    a, b = jar("a"), jar("a", version="2")
    inst = make_instance()
    (folder(inst) / "mods" / "a.jar").write_bytes(a)
    v = lambda i, d, url: {"id": i, "project_id": "P", "version_number": i, "version_type": "release",
                           "files": [{"primary": True, "filename": "a-2.jar", "url": url, "size": len(d), "hashes": {"sha512": sha512(d)}}]}
    net.on(r"/version_files$", {sha512(a): v("1", a, "")}, "POST")
    net.on(r"/version_files/update$", {sha512(a): v("2", b, "https://kotu.example/a.jar")}, "POST")
    net.on(r"/v2/projects", [])
    j = wait(lambda: modupdater.ensure_apply_job(inst, ["a.jar"]))
    assert j.status == "error" and names(inst) == ["a.jar"]


def test_profile_install_keeps_curseforge_mods(net):
    """Profil modları yenilenirken CurseForge'dan eklenenler silinmez; sürüm değişince yeniden seçilir."""
    a, a2 = jar("a"), jar("a", version="2")
    cf_api(net, [cf_mod(1)], [cf_file(101, 1, a2, "m1-2.jar")])
    net.file(f"{FORGE}/101/m1-2.jar", a2)
    inst = make_instance()
    d = folder(inst)
    (d / "mods" / "m1.jar").write_bytes(a)
    rec = {"slug": "mod-1", "title": "Mod 1", "version_id": "90", "version": "1", "filename": "m1.jar", "sha512": "", "sha1": sha1(a), "source": "curseforge"}
    (d / MANIFEST).write_text(json.dumps({"requested": [], "extra": ["cf:1"], "mc": "1.21.1", "loader": "fabric", "mods": {"cf:1": rec}}))
    assert wait(lambda: mods.ensure_install_job(inst["id"], d, "1.21.1", "fabric", [])).status == "done"
    assert names(inst) == ["m1.jar"]
    assert wait(lambda: mods.ensure_install_job(inst["id"], d, "1.21.2", "fabric", [])).status == "done"
    assert names(inst) == ["m1-2.jar"]


def test_pack_mods_are_labelled():
    inst = make_instance(modpack_slug="x", modpack_version="v")
    d = folder(inst)
    (d / "mods" / "b.jar").write_bytes(jar("b"))
    (d / ".vulu-modpack.json").write_text(json.dumps({"version_id": "v", "owned": {"mods/b.jar": {"h": "", "p": "cf:1", "t": "Güzel Mod", "v": "3"}}}))
    x = mods.installed_list(d, "fabric")[0]
    assert (x["title"], x["version"], x["kind"]) == ("Güzel Mod", "3", "pack")


def test_curseforge_search_puts_name_matches_first(net):
    net.on(r"/curseforge/search", {"data": [{"id": i, "name": n, "slug": n.lower().replace(" ", "-")} for i, n in
                                            enumerate(["Xaero's Minimap", "Slice for Create", "Create Addons", "Create"], 1)], "pagination": {"totalCount": 4}})
    res = run(curseforge.search(6, "create"))
    assert [h["title"] for h in res["hits"]] == ["Create", "Create Addons", "Slice for Create", "Xaero's Minimap"]
    curseforge._memo.clear()
    assert [h["project_id"] for h in run(curseforge.search(6, ""))["hits"]] == ["1", "2", "3", "4"]


# ---------------------------------------------------------------- çökme analizi
def _crash(inst, lines, report=""):
    d = folder(inst)
    if report:
        (d / "crash-reports").mkdir(exist_ok=True)
        (d / "crash-reports" / "crash-1.txt").write_text(report, encoding="utf-8")
    return {i["key"]: i for i in analyze(d, lines, time.time() - 5)["items"]}


@pytest.fixture
def with_mods():
    inst = make_instance()
    for n in ("create", "sodium", "jade"):
        (folder(inst) / "mods" / f"{n}-1.0.jar").write_bytes(jar(n, client=n == "sodium"))
    return inst


def test_crash_suspect_points_to_file(with_mods):
    r = _crash(with_mods, [], "Description: Ticking entity\nSuspected Mods: Create (create), Minecraft (minecraft)\n")
    assert r["suspect"]["mods"] == [{"file": "create-1.0.jar", "id": "create"}]


def test_crash_fabric_entrypoint(with_mods):
    r = _crash(with_mods, ["java.lang.RuntimeException: Could not execute entrypoint stage 'main' due to errors, provided by 'jade' at 'x.Y'!"])
    assert [m["file"] for m in r["entry"]["mods"]] == ["jade-1.0.jar"]


def test_crash_missing_dependency_names_the_mod_that_needs_it(with_mods):
    r = _crash(with_mods, [" - Mod 'Create' (create) 0.5.1 requires any version of flywheel, which is missing!"])
    assert "flywheel" in r["deps"]["detail"] and [m["file"] for m in r["deps"]["mods"]] == ["create-1.0.jar"]


def test_disabled_mod_is_not_offered(with_mods):
    d = folder(with_mods) / "mods"
    (d / "create-1.0.jar").rename(d / "create-1.0.jar.disabled")
    r = _crash(with_mods, [], "Suspected Mods: Create (create)\n")
    assert r["suspect"]["mods"] == []
