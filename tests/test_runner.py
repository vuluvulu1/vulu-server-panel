"""Panelden bağımsız çalışan sunucular: koşucu, yeniden bağlanma, kapanma halleri."""
import asyncio
import json
import os
import socket
import sys
import time
from pathlib import Path

import psutil
import pytest

from conftest import make_instance, run
from app import panel_settings
from app.config import DATA_DIR
from app.db import get_instance
from app.services.process import ProcessError, hosted, subprocess_backend as sb
from app.services.process.subprocess_backend import SubprocessBackend

FAKE = Path(__file__).with_name("fake_server.py")


@pytest.fixture(autouse=True)
def fake_java(monkeypatch):
    extra: list[str] = []
    monkeypatch.setattr(sb, "build_command", lambda inst: [sys.executable, str(FAKE), *extra])
    yield extra
    for key in hosted.saved_keys():
        st = hosted.read_state(key) or {}
        for pid in (st.get("child"), st.get("pid")):
            if pid:
                hosted.kill_tree(pid)
        hosted.forget(key)


async def until(cond, timeout=10):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "zaman aşımı"
        await asyncio.sleep(0.02)


async def started(inst):
    pm = SubprocessBackend()
    await pm.start(inst)
    await until(lambda: pm.status(inst["id"]) == "running")
    return pm


def test_start_command_stop():
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = await started(inst)
        assert pm.running_ids() == [iid] and psutil.pid_exists(pm.pid(iid))
        assert get_instance(iid)["status"] == "running"
        await pm.send_command(iid, "say merhaba\nstop")                       # satır sonu ile ikinci komut sokulamaz
        await until(lambda: "komut: say merhaba stop" in pm.history(iid))
        assert "açılıyor ğüş" in pm.history(iid)
        await pm.stop(iid)
        await until(lambda: pm.status(iid) == "stopped")
        assert "Saving worlds" in pm.history(iid) and not hosted.saved_keys() and pm.pid(iid) is None
        with pytest.raises(ProcessError):
            await pm.send_command(iid, "list")
    run(go())


def test_failures(fake_java, monkeypatch):
    inst = make_instance()
    iid = inst["id"]

    async def go():
        fake_java.append("--fail")                                             # açılamadan kapanan sunucu çökmüş sayılır
        pm = SubprocessBackend()
        seen = []
        pm.on_crash = lambda *a: seen.append(a)
        await pm.start(inst)
        await until(lambda: pm.status(iid) == "crashed")
        assert seen == [(iid, True)]
        await until(lambda: pm.crash_info(iid) is not None)
        fake_java.clear()
        pm = await started(inst)
        pm.on_crash = lambda *a: seen.append(a)
        await pm.send_command(iid, "crash")
        await until(lambda: pm.status(iid) == "crashed")
        assert seen[-1] == (iid, False) and any("patladı" in x for x in pm.history(iid))
        monkeypatch.setattr(sb, "build_command", lambda i: ["olmayan-java-komutu"])
        with pytest.raises(ProcessError) as e:
            await pm.start(inst)
        assert "Java bulunamadı" in str(e.value) and pm.status(iid) == "stopped"
    run(go())


def test_panel_restart_keeps_server():
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = await started(inst)
        pid = pm.pid(iid)
        assert pid not in {c.pid for c in psutil.Process().children(recursive=True)}      # run.py paneli öldürürken ona dokunmaz
        await pm.send_command(iid, "flood")
        await until(lambda: "komut: flood" in pm.history(iid))
        pm.detach_all()
        await asyncio.sleep(0.3)
        pm2 = SubprocessBackend()                                              # yeni panel
        assert await pm2.reattach() == []
        assert pm2.status(iid) == "running" and pm2.pid(iid) == pid and get_instance(iid)["status"] == "running"
        assert "satır 4999" in pm2.history(iid) and len(pm2.history(iid)) <= sb.BUFFER_LINES
        await pm2.send_command(iid, "selam")
        await until(lambda: "komut: selam" in pm2.history(iid))
        await pm2.stop(iid)
        await until(lambda: pm2.status(iid) == "stopped")
    run(go())


def test_crash_while_panel_is_down():
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = await started(inst)
        await pm.send_command(iid, "crash")
        pm.detach_all()
        await until(lambda: "exit" in (hosted.read_state(str(iid)) or {}))
        pm2 = SubprocessBackend()
        seen = []
        pm2.on_crash = lambda *a: seen.append(a)
        assert await pm2.reattach() == []
        assert pm2.status(iid) == "crashed" and seen == [(iid, False)]
        assert any("patladı" in x for x in pm2.history(iid)) and not hosted.saved_keys()
    run(go())


def test_machine_went_down():
    """Koşucu da sunucu da yok (elektrik kesintisi): sunucu yeniden açılacaklar listesine girer."""
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = await started(inst)
        st = hosted.read_state(str(iid))
        pm.detach_all()
        hosted.kill_tree(st["pid"])
        hosted.kill_tree(st["child"])
        await asyncio.sleep(0.2)
        pm2 = SubprocessBackend()
        assert await pm2.reattach() == [iid]
        assert pm2.status(iid) == "stopped" and not hosted.saved_keys()
    run(go())


def test_runner_killed_ends_orphan():
    """Yalnızca koşucu ölürse sahipsiz sunucu bırakılmaz (aynı dünyayı iki süreç açamaz)."""
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = await started(inst)
        pid, runner = pm.pid(iid), hosted.read_state(str(iid))["pid"]
        psutil.Process(runner).kill()
        await until(lambda: pm.status(iid) == "crashed", 15)
        assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    run(go())


def test_grace_stops_server_when_panel_is_gone(monkeypatch):
    monkeypatch.setattr(hosted, "GRACE", 1)
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = await started(inst)
        await asyncio.sleep(1.5)
        assert pm.status(iid) == "running"                                     # panel bağlıyken süre işlemez
        pm.detach_all()
        await until(lambda: "exit" in (hosted.read_state(str(iid)) or {}))
        pm2 = SubprocessBackend()
        assert await pm2.reattach() == [iid]                                   # panel dönünce yeniden açılır
        assert pm2.status(iid) == "stopped" and "Saving worlds" in pm2.history(iid)
    run(go())


def test_keep_setting(monkeypatch):
    monkeypatch.setattr(panel_settings, "load", lambda d: {})
    monkeypatch.delenv("VULU_KEEP_SERVERS", raising=False)
    assert hosted.grace() == hosted.GRACE
    monkeypatch.setenv("VULU_KEEP_SERVERS", "1")
    assert hosted.grace() is None
    monkeypatch.setattr(panel_settings, "load", lambda d: {"keep_servers": False})
    assert hosted.grace() == hosted.GRACE


def test_stop_while_launching():
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = SubprocessBackend()
        t = asyncio.create_task(pm.start(inst))
        await asyncio.sleep(0)
        await pm.stop(iid)
        await t
        await until(lambda: pm.status(iid) == "stopped")
        assert not pm.is_running(iid)
    run(go())


def test_wrong_token_gets_nothing():
    inst = make_instance()

    async def go():
        pm = await started(inst)
        st = hosted.read_state(str(inst["id"]))

        def probe(first):
            with socket.create_connection(("127.0.0.1", st["port"]), timeout=3) as s:
                s.sendall(first)
                try:
                    return s.recv(100)
                except ConnectionError:
                    return b""
        assert await asyncio.to_thread(probe, b'{"token": "x"}\n{"op": "kill"}\n') == b""
        assert await asyncio.to_thread(probe, b"GET / HTTP/1.1\r\n\r\n") == b""
        assert pm.status(inst["id"]) == "running"
        if os.name != "nt":
            assert (hosted.state_file(str(inst["id"])).stat().st_mode & 0o777) == 0o600
        await pm.stop(inst["id"])
    run(go())


def test_stop_waits_for_save_but_not_for_hung_java(fake_java, monkeypatch):
    monkeypatch.setattr(sb, "SAVED_GRACE", 1)
    inst = make_instance()
    iid = inst["id"]

    async def go():
        fake_java.append("--slow-save")
        pm = await started(inst)
        await pm.stop(iid, timeout=2)                                          # kayıt 3 sn sürer ama çıktı sürdüğü için kesilmez
        await until(lambda: pm.status(iid) == "stopped")
        assert "Saving chunks for level 5" in pm.history(iid) and not any("sonlandırılıyor" in x for x in pm.history(iid))
        fake_java[:] = ["--hang"]
        pm = await started(inst)
        t = time.monotonic()
        await pm.stop(iid)
        await until(lambda: pm.status(iid) == "stopped")
        assert time.monotonic() - t < 6 and any("Dünya kaydedildi" in x for x in pm.history(iid))
    run(go())


def test_hung_shutdown_outside_the_panel_button(monkeypatch):
    """/stop oyundan yazılınca ya da sunucu çökünce de takılı kalan Java kapatılır; çöken sunucu çökmüş sayılır."""
    monkeypatch.setattr(sb, "SAVED_GRACE", 1)
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = await started(inst)
        seen = []
        pm.on_crash = lambda *a: seen.append(a)
        await pm.send_command(iid, "op-stop")
        await until(lambda: pm.status(iid) == "stopping")
        await until(lambda: pm.status(iid) == "stopped")
        assert not seen
        pm = await started(inst)
        pm.on_crash = lambda *a: seen.append(a)
        await pm.send_command(iid, "crash-hang")
        await until(lambda: pm.status(iid) == "crashed")
        assert seen == [(iid, False)]
    run(go())


def test_reattach_while_stopping(fake_java, monkeypatch):
    monkeypatch.setattr(sb, "SAVED_GRACE", 1)
    inst = make_instance()
    iid = inst["id"]

    async def go():
        fake_java.append("--hang")
        pm = await started(inst)
        pm._procs[iid].proc.send(op="stop")
        await until(lambda: any("All dimensions" in x for x in pm.history(iid)))
        pm.detach_all()
        pm2 = SubprocessBackend()
        assert await pm2.reattach() == [] and pm2.status(iid) == "stopping"
        await until(lambda: pm2.status(iid) == "stopped")
    run(go())


def test_clock_change_does_not_lose_servers():
    """Bilgisayarın saati sonradan düzeltilince durum dosyasındaki başlangıç zamanı tutmaz; sunucu yine de tanınmalı."""
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = await started(inst)
        pid = pm.pid(iid)
        pm.detach_all()
        path = hosted.state_file(str(iid))
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "started": time.time() - 90000}), encoding="utf-8")
        pm2 = SubprocessBackend()
        assert await pm2.reattach() == [] and pm2.pid(iid) == pid
        await pm2.stop(iid)
    run(go())


def test_two_start_requests_at_once():
    inst = make_instance()
    iid = inst["id"]

    async def go():
        pm = SubprocessBackend()
        res = await asyncio.gather(pm.start(inst), pm.start(inst), return_exceptions=True)
        assert sum(isinstance(r, ProcessError) for r in res) == 1
        await until(lambda: pm.status(iid) == "running")
        await pm.stop(iid)
    run(go())
