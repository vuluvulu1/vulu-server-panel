"""Sürüm / yükleyici değiştirme ve sunucu kopyalama."""
import json
from pathlib import Path

import pytest

from conftest import HOME, jar, make_instance, run, sha512
from test_packs import CDN, fabric  # noqa: F401
from app.db import get_instance, update_instance
from app.services.container import backups, cloner, process_manager as pm, upgrader
from app.services.jobs import JobError
from app.services.upgrade import join_dimensions


def wait(make):
    async def go():
        j = make()
        async for _ in j.watch():
            pass
        return j
    return run(go())


def modrinth_mod(net, slug, data, loader, mc="1.21.1"):
    net.on(rf"/v2/project/{slug}$", {"id": slug.upper(), "slug": slug, "title": slug, "project_type": "mod", "server_side": "required"})
    v = {"id": f"{slug}-{loader}", "version_number": "9", "version_type": "release", "dependencies": [],
         "files": [{"primary": True, "filename": f"{slug}-{loader}.jar", "url": f"{CDN}/{slug}/{loader}.jar", "size": len(data), "hashes": {"sha512": sha512(data)}}]}
    net.on(rf"/v2/project/{slug.upper()}/version\?.*{loader}", [v])
    net.file(f"{CDN}/{slug}/{loader}.jar", data)


def test_loader_change(fabric):  # noqa: F811
    inst = make_instance(loader="paper", jar_file="server.jar")
    d = Path(inst["path"])
    (d / "plugins").mkdir()
    (d / "plugins" / "spark-paper.jar").write_bytes(jar("spark"))
    (d / "plugins" / "elle.jar").write_bytes(jar("elle"))
    (d / "plugins" / "spark").mkdir()
    (d / "server.jar").write_bytes(b"paper")
    (d / ".vulu-jar.json").write_text(json.dumps({"type": "paper", "version": "1.21.1", "build": 5}))
    (d / ".vulu-mods.json").write_text(json.dumps({"requested": [], "extra": ["spark"], "mc": "1.21.1", "loader": "paper", "mods": {
        "SPARK": {"slug": "spark", "title": "spark", "version_id": "x", "version": "1", "filename": "spark-paper.jar", "sha512": ""}}}))
    for w in ("world", "world_nether/DIM-1", "world_the_end/DIM1"):
        (d / w).mkdir(parents=True)
        (d / w / "x.dat").write_text(w)
    modrinth_mod(fabric, "spark", jar("spark", version="9"), "fabric")
    plan = run(upgrader.check(inst, "1.21.1", "fabric"))
    assert plan["loader_change"] and plan["managed_mods"] == 1 and plan["manual_count"] == 1
    j = wait(lambda: upgrader.ensure_job(inst, "1.21.1", "fabric"))
    assert j.status == "done", j.error
    now = get_instance(inst["id"])
    assert (now["loader"], now["launch_type"], now["profile_id"]) == ("fabric", "jar", None)
    assert [p.name for p in (d / "mods").iterdir()] == ["spark-fabric.jar"]
    assert [p.name for p in (d / "plugins").iterdir()] == ["spark"]                  # eklentinin ayarları kalır
    assert sorted(p.name for p in next((d / ".vulu-old-mods").iterdir()).iterdir()) == ["elle.jar", "spark-paper.jar"]
    assert not (d / "server.jar").exists() and not (d / ".vulu-jar.json").exists()
    assert (d / "world" / "DIM-1" / "x.dat").exists() and (d / "world" / "DIM1" / "x.dat").exists()
    # yedekten dönünce yükleyici de eskisine döner
    r = wait(lambda: backups.ensure_restore_job(now, j.result["backup"]))
    assert r.status == "done", r.error
    assert get_instance(inst["id"])["loader"] == "paper" and (d / "plugins" / "elle.jar").exists()


def test_version_change_keeps_manual_mods(fabric):  # noqa: F811
    inst = make_instance()
    d = Path(inst["path"])
    (d / "mods").mkdir()
    (d / "mods" / "elle.jar").write_bytes(jar("elle"))
    j = wait(lambda: upgrader.ensure_job(inst, "1.20.1"))
    assert j.status == "done", j.error
    assert get_instance(inst["id"])["mc_version"] == "1.20.1" and (d / "mods" / "elle.jar").exists()


def test_pack_server_cannot_change_version():
    for kw in ({"modpack_slug": "x"}, {"vulu_pack_id": "a" * 24}):
        with pytest.raises(JobError):
            run(upgrader.check(make_instance(**kw), "1.20.1", "forge"))


def test_join_dimensions_never_overwrites():
    inst = make_instance()
    d = Path(inst["path"])
    for w in ("world/DIM-1", "world_nether/DIM-1"):
        (d / w).mkdir(parents=True)
    assert join_dimensions(d) == [] and (d / "world_nether" / "DIM-1").is_dir()


# ---------------------------------------------------------------- kopyalama
@pytest.fixture
def source():
    inst = make_instance(ram_mb=3072, jvm_preset="aikar", modpack_slug="p", modpack_version="v", vulu_exclusive=1)
    update_instance(inst["id"], rcon_port=30001, rcon_password="gizli")
    d = Path(inst["path"])
    for f, t in {"server.properties": f"server-port={inst['port']}\nlevel-name=dunya\nrcon.password=gizli\n", "dunya/level.dat": "1", "dunya/session.lock": "", "mods/a.jar": "a",
                 "logs/latest.log": "x", ".vulu-old-mods/1/x.jar": "x", "config/a.toml": "a"}.items():
        (d / f).parent.mkdir(parents=True, exist_ok=True)
        (d / f).write_text(t)
    return get_instance(inst["id"])


def test_clone(source):
    j = wait(lambda: cloner.ensure_job(source, "kopya-1", 26001, True))
    assert j.status == "done", j.error
    new = get_instance(j.result["id"])
    d = Path(new["path"])
    assert d == HOME / "instances" / "kopya-1"
    assert sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()) == ["config/a.toml", "dunya/level.dat", "mods/a.jar", "server.properties"]
    assert "server-port=26001" in (d / "server.properties").read_text()
    assert (new["port"], new["ram_mb"], new["modpack_slug"], new["vulu_exclusive"], new["rcon_port"], new["rcon_password"], new["status"]) == (26001, 3072, "p", 1, None, None, "stopped")
    assert (Path(source["path"]) / "logs" / "latest.log").exists()


def test_clone_without_world(source):
    j = wait(lambda: cloner.ensure_job(source, "kopya-2", 26002, False))
    assert j.status == "done" and not (Path(get_instance(j.result["id"])["path"]) / "dunya").exists()


def test_clone_validation(source):
    for name, port in (("../x", 26003), ("bos luk", 26003), ("ok", 80), ("ok", source["port"]), ("ok", 30001), (source["name"].upper(), 26003), ("kopya-1", 26003)):
        with pytest.raises(JobError):
            cloner.ensure_job(source, name, port, True)
    pm.set_status(source["id"], "running")
    try:
        assert wait(lambda: cloner.ensure_job(source, "kopya-3", 26003, True)).status == "error"
        assert not (HOME / "instances" / "kopya-3").exists()
    finally:
        pm.set_status(source["id"], "stopped")
