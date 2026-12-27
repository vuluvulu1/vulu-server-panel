"""Koşucunun (runner.py) panel tarafı: programı başlatır, ona bağlanır, panel yeniden açılınca çalışanları bulur."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import psutil

from ...config import DATA_DIR

log = logging.getLogger("vulu.runner")
RUN_DIR = DATA_DIR / "run"
RUNNER = Path(__file__).with_name("runner.py")
START_TIMEOUT = 40          # sn: koşucunun hazır olması (yavaş diskte ya da virüs taramasında uzayabilir)
GRACE = 10 * 60             # sn: "panel kapanınca sunucular da kapansın" ayarında panel çökerse beklenen süre
LIMIT = 2 * 1024 * 1024


class HostError(Exception):
    """Program başlatılamadı. args[0]: "notfound" ya da hata metni."""


def grace() -> float | None:
    from ...panel_settings import keep_servers
    return None if keep_servers(DATA_DIR) else GRACE


def state_file(key: str) -> Path:
    return RUN_DIR / f"{key}.json"


def read_state(key: str) -> dict | None:
    for _ in range(5):
        try:
            d = json.loads(state_file(key).read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            time.sleep(0.02)                   # Windows: koşucu o anda yazıyor
    return None


def forget(key: str) -> None:
    try:
        state_file(key).unlink(missing_ok=True)
    except OSError:
        pass


def saved_keys() -> list[str]:
    return sorted(p.stem for p in RUN_DIR.glob("*.json")) if RUN_DIR.is_dir() else []


def child_process(st: dict) -> psutil.Process | None:
    """Durum dosyasındaki program hâlâ çalışıyorsa süreci (kimlik başka bir programa geçmişse None)."""
    try:
        p = psutil.Process(int(st["child"]))
        return p if abs(p.create_time() - float(st["started"])) < 15 else None
    except (psutil.Error, KeyError, TypeError, ValueError):
        return None


def runner_alive(st: dict) -> bool:
    """Koşucu komut satırından tanınır. Açılış saatine bakılmaz: Linux'ta bilgisayarın saati sonradan düzeltilirse o da kayar."""
    try:
        p = psutil.Process(int(st["pid"]))
        return p.status() != psutil.STATUS_ZOMBIE and any(Path(a).name == RUNNER.name for a in p.cmdline())
    except (psutil.Error, KeyError, TypeError, ValueError):
        return False


def kill_tree(pid: int) -> None:
    try:
        root = psutil.Process(pid)
        for c in root.children(recursive=True):
            try:
                c.kill()
            except psutil.Error:
                pass
        root.kill()
    except psutil.Error:
        pass


def abandon(key: str) -> None:
    """Bağlanılamayan bir başlatma arkada sahipsiz program bırakmasın."""
    st = read_state(key) or {}
    if runner_alive(st):
        kill_tree(int(st["pid"]))
    if p := child_process(st):
        kill_tree(p.pid)
    forget(key)


class Hosted:
    """Çalışan bir program. on_line / on_ready / on_exit panelin olay döngüsünde çağrılır."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.pid = 0
        self.started_at = 0.0
        self.ready = self.stopping = self.resume = False
        self.code: int | None = None
        self.exited = asyncio.Event()
        self.on_line = self.on_ready = self.on_exit = lambda *_: None
        self._state: dict = {}
        self._w: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None

    @property
    def alive(self) -> bool:
        return not self.exited.is_set()

    # ---------- başlat / bağlan ----------
    @classmethod
    async def launch(cls, key: str, cmd: list[str], cwd: Path, *, ready: str = "", stop: str = "stop", meta: dict | None = None) -> tuple["Hosted", list[str]]:
        """Programı başlatır → (program, şimdiye kadarki satırlar). Başlatılamazsa HostError."""
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            RUN_DIR.chmod(0o700)
        forget(key)
        cfg = {"key": key, "cmd": [str(c) for c in cmd], "cwd": str(cwd), "state": str(state_file(key).resolve()), "token": secrets.token_hex(32),
               "ready": ready, "stop": stop, "grace": grace(), "meta": meta or {}}
        # Sanal ortamın python.exe'si Windows'ta asıl Python'u başlatan bir aracıdır; koşucuya ek paket gerekmediği için aslı kullanılır
        exe = getattr(sys, "_base_executable", None) or sys.executable
        try:
            r = await asyncio.to_thread(subprocess.run, [exe, "-I", "-S", str(RUNNER), "--detach"], input=json.dumps(cfg).encode(),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=START_TIMEOUT,
                                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise HostError(str(e))
        if r.returncode:
            raise HostError(r.stderr.decode("utf-8", "replace").strip()[-300:])
        end = time.monotonic() + START_TIMEOUT
        while time.monotonic() < end:
            st = read_state(key)
            if st and st.get("error"):
                forget(key)
                raise HostError(st["error"])
            if st and "port" in st:
                h = cls(key)
                try:
                    return h, await h.attach(st)
                except OSError:
                    if "exit" in (read_state(key) or {}):      # hemen kapandı: satırları durum dosyasında
                        return h, h.finished(read_state(key))
                    abandon(key)
                    raise HostError("no connection")
            await asyncio.sleep(0.05)
        abandon(key)
        raise HostError("timeout")

    async def attach(self, st: dict) -> list[str]:
        """Çalışan koşucuya bağlanır → eski satırlar. Bağlanamazsa OSError."""
        if not runner_alive(st):
            raise ConnectionError("runner gone")
        self._state = st
        lines = await asyncio.wait_for(self._connect(), 15)
        self._task = asyncio.create_task(self._loop())
        return lines

    def finished(self, st: dict) -> list[str]:
        """Panel yokken kapanmış program: son durumu alınır."""
        self._state, self.started_at, self.ready = st, float(st.get("started") or 0), bool(st.get("ready"))
        self.code, self.stopping, self.resume = st.get("exit"), bool(st.get("stopped")), bool(st.get("resume"))
        self.exited.set()
        return [str(x) for x in st.get("tail") or []]

    async def _connect(self) -> list[str]:
        self._r, self._w = await asyncio.open_connection("127.0.0.1", int(self._state["port"]), limit=LIMIT)
        self._w.write((json.dumps({"token": self._state["token"]}) + "\n").encode())
        lines = []
        while True:
            m = await self._read()
            if m is None:
                raise ConnectionError("runner closed")
            if m["t"] == "hello":
                self.pid, self.started_at, self.ready, self.stopping = m["pid"], m["started"], m["ready"], m["stopping"]
            elif m["t"] == "h":
                lines.append(m["l"])
            elif m["t"] == "live":
                break
        self.send(op="grace", s=grace())
        return lines

    async def _read(self) -> dict | None:
        try:
            raw = await self._r.readline()
            return json.loads(raw) if raw else None
        except (OSError, ValueError):
            return None

    # ---------- olaylar ----------
    async def _loop(self) -> None:
        while True:
            m = await self._read()
            if m is None:
                if not await self._lost():
                    return
                continue
            try:
                if m["t"] == "l":
                    self.on_line(m["l"])
                elif m["t"] == "ready":
                    self.ready = True
                    self.on_ready()
                elif m["t"] == "exit":
                    self._finish(m["code"], m["stopped"], m["resume"])
                    return
            except Exception:
                log.exception("koşucu olayı işlenemedi (%s)", self.key)

    def _finish(self, code: int | None, stopped: bool, resume: bool) -> None:
        self.code, self.stopping, self.resume = code, self.stopping or stopped, resume
        self.exited.set()
        forget(self.key)
        if self._w:
            self._w.close()
        self.on_exit()

    async def _lost(self) -> bool:
        """Bağlantı koptu. Yeniden bağlanılırsa True; koşucu yoksa program kapatılır ve bitti sayılır."""
        for _ in range(5):
            st = read_state(self.key) or {}
            if "exit" in st:
                self._finish(st["exit"], bool(st.get("stopped")), bool(st.get("resume")))
                return False
            if not runner_alive(self._state):
                break
            try:
                await asyncio.wait_for(self._connect(), 5)
                return True
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(0.5)
        if p := child_process(self._state):        # koşucu öldürülmüş, program sahipsiz kalmış: konsolu olmadan yönetilemez
            await asyncio.to_thread(end_orphan, p)
        self._finish(-1, False, False)
        return False

    # ---------- komutlar ----------
    def send(self, **msg) -> bool:
        if not self.alive or not self._w or self._w.is_closing():
            return False
        try:
            self._w.write((json.dumps(msg) + "\n").encode())
            return True
        except (OSError, RuntimeError):
            return False

    async def wait(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self.exited.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def kill(self) -> None:
        self.stopping = True
        self.send(op="kill")
        await asyncio.to_thread(kill_tree, self.pid)

    def detach(self) -> None:
        """Panel kapanıyor: program çalışmaya devam eder."""
        if self._task:
            self._task.cancel()
        if self._w:
            self._w.close()


def end_orphan(p: psutil.Process) -> None:
    """Koşucusu ölmüş program: POSIX'te düzgün kapanma sinyali, olmazsa zorla."""
    try:
        if os.name != "nt":
            p.terminate()
            p.wait(60)
            return
    except psutil.Error:
        pass
    kill_tree(p.pid)
