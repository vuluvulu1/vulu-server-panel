"""Minecraft sunucularını koşucular (runner.py) üzerinden çalıştırır.

Her sunucunun yanında küçük bir koşucu süreç durur; sunucu panelin alt süreci değildir. Panel yeniden başlasa ya da güncellense de
sunucular açık kalır ve panel açılınca onlara yeniden bağlanır (reattach). "Panel kapanınca sunucular açık kalsın" ayarı kapalıysa
panel düzgün kapatılırken sunucuları da durdurur; panel çökerse koşucu 10 dakika bekleyip sunucuyu kaydederek kapatır.
"""
import asyncio
import re
import time
from collections import deque
from pathlib import Path

from ...db import get_conn, get_instance
from ..crash import analyze, console_lines
from ..jvm import LaunchError, build_command
from . import hosted
from .base import ProcessError
from .hosted import Hosted, HostError
from ...i18n import _t

BUFFER_LINES = 1000
DONE = r"Done \(\d+[.,]\d+s\)!"
SAVED = "All dimensions are saved"          # Minecraft'ın kapanırken yazdığı son kayıt satırı
SAVED_GRACE = 15                           # sn: dünya kaydedildikten sonra Java'nın kapanması için
CLOSING_RE = re.compile(r"\]: Stopping server$")                                              # düzgün kapanışta da çökmede de yazılır
STOP_CMD_RE = re.compile(r"\]: (?:\[[^\[\]<>]{1,40}: )?Stopping the server\]?$")               # konsoldan ya da oyundan /stop
STOP_MAX = 600                             # sn: kayıt sürse bile en uzun bekleme
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _db_status(instance_id: int, status: str) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE instances SET status = ? WHERE id = ?", (status, instance_id))


class _Channel:
    """Bir instance'ın log tamponu + canlı dinleyicileri. Süreç bitse de yaşar."""

    def __init__(self) -> None:
        self.buffer: deque[str] = deque(maxlen=BUFFER_LINES)
        self.subscribers: set[asyncio.Queue] = set()
        self.status = "stopped"
        self.last_progress: dict | None = None   # hazırlık (Java kurulumu) ilerlemesi
        self.last_crash: dict | None = None      # son çökmenin analizi (yeni başlatmada silinir)

    def publish(self, msg: dict) -> None:
        if msg["type"] == "log":
            self.buffer.append(msg["line"])
        for q in list(self.subscribers):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass  # yavaş istemci: mesajı atla, sistemi bloklama


class _Managed:
    def __init__(self, proc: Hosted, folder: Path) -> None:
        self.proc = proc
        self.folder = folder
        self.started_at = proc.started_at
        self.last_line = 0.0                 # kapanırken: hâlâ iş yapıyor mu?
        self.saved_at = 0.0
        self.closing = False                 # Minecraft kapanmaya başladı
        self.watch: asyncio.Task | None = None


class SubprocessBackend:
    def __init__(self) -> None:
        self._procs: dict[int, _Managed] = {}
        self._launching: dict[int, bool] = {}        # koşucusu açılmakta olanlar → bu arada durdurma istendi mi
        self._channels: dict[int, _Channel] = {}
        # Sunucu çöktüğünde çağrılır (kimlik, açılırken mi çöktü); InstanceLauncher yeniden başlatmak için bağlanır
        self.on_crash = None

    # ---------- yardımcılar ----------
    def _channel(self, iid: int) -> _Channel:
        return self._channels.setdefault(iid, _Channel())

    def _log(self, iid: int, line: str) -> None:
        self._channel(iid).publish({"type": "log", "line": line})

    def set_status(self, iid: int, status: str) -> None:
        ch = self._channel(iid)
        ch.status = status
        ch.publish({"type": "status", "status": status})
        _db_status(iid, status)

    def notify_error(self, iid: int, message: str) -> None:
        self._channel(iid).publish({"type": "error", "message": message})

    def emit(self, iid: int, msg: dict) -> None:
        """Konsol dinleyicilerine herhangi bir olay yayınlar (ilerleme çubuğu vb.)."""
        ch = self._channel(iid)
        if msg["type"] == "progress":
            ch.last_progress = msg
        elif msg["type"] == "progress_end":
            ch.last_progress = None
        ch.publish(msg)

    def log(self, iid: int, line: str) -> None:
        self._log(iid, line)

    def progress(self, iid: int) -> dict | None:
        return self._channel(iid).last_progress

    # ---------- sorgular ----------
    def is_running(self, iid: int) -> bool:
        m = self._procs.get(iid)
        return bool(m and m.proc.alive)

    def status(self, iid: int) -> str:
        return self._channel(iid).status

    def pid(self, iid: int) -> int | None:
        m = self._procs.get(iid)
        return m.proc.pid if m and m.proc.alive else None

    def running_ids(self) -> list[int]:
        return [i for i, m in self._procs.items() if m.proc.alive]

    def history(self, iid: int) -> list[str]:
        return list(self._channel(iid).buffer)

    def subscribe(self, iid: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5000)
        self._channel(iid).subscribers.add(q)
        return q

    def unsubscribe(self, iid: int, q: asyncio.Queue) -> None:
        self._channel(iid).subscribers.discard(q)

    # ---------- başlat ----------
    async def start(self, inst: dict) -> None:
        iid = inst["id"]
        if self.is_running(iid) or iid in self._launching:
            raise ProcessError(_t("Sunucu zaten çalışıyor."))

        path = Path(inst["path"])
        try:
            cmd = build_command(inst)
        except LaunchError as e:
            raise ProcessError(str(e))

        ch = self._channel(iid)
        ch.last_crash = None
        ch.publish({"type": "crash", "items": []})
        if ch.status != "preparing":      # hazırlık (indirme) satırlarını koru, yoksa konsolu temizle
            ch.buffer.clear()
            ch.publish({"type": "clear"})
        # authlib-injector'a önceden verilen API bilgisi uzun bir base64; konsolda kısaltılır
        shown = [a.split("=", 1)[0] + "=…" if a.startswith("-Dauthlibinjector.yggdrasil.prefetched=") else a for a in cmd]
        self._log(iid, _t("[panel] Başlatılıyor: ") + " ".join(shown))

        self.set_status(iid, "starting")
        self._launching[iid] = False
        try:
            proc, lines = await Hosted.launch(str(iid), cmd, path, ready=DONE)
        except HostError as e:
            self.set_status(iid, "stopped")
            if e.args[0] == "notfound":
                raise ProcessError(
                    _t("Java bulunamadı: '{java_path}'. Java kurulu mu ve PATH'te mi? (Terminalde `java -version` dene.)", java_path=inst['java_path'])
                )
            raise ProcessError(_t('Süreç başlatılamadı: {e}', e=e))
        finally:
            stop = self._launching.pop(iid, False)
        self._adopt(iid, proc, path, lines)
        if stop:
            await self.kill(iid)

    def _adopt(self, iid: int, proc: Hosted, folder: Path, lines: list[str]) -> None:
        """Çalışan (ya da yeni bitmiş) bir sunucuyu panele bağlar. Buradan sonra gelen satırlar olay olarak işlenir."""
        m = _Managed(proc, folder)
        self._procs[iid] = m
        for line in lines:
            self._on_line(iid, line, m)
        proc.on_line = lambda line: self._on_line(iid, line, m)
        proc.on_ready = lambda: self._on_ready(iid)
        proc.on_exit = lambda: self._on_exit(iid, m, proc.code)
        if not proc.alive:
            hosted.forget(proc.key)
            self._on_exit(iid, m, proc.code)
        elif proc.ready:
            self._on_ready(iid)

    async def reattach(self) -> list[int]:
        """Panel açılırken: önceki panelden kalan sunuculara bağlanır. Dönen liste, panel yokken bilgisayar kapandığı için
        durmuş olan ve yeniden açılması gereken sunuculardır."""
        resume: list[int] = []
        for key in hosted.saved_keys():
            if not key.isdigit():
                continue                              # playit gibi başka programlar
            iid, st = int(key), hosted.read_state(key)
            inst = get_instance(iid)
            if not st or "port" not in st or not inst:
                if inst or not st or not hosted.child_process(st):
                    hosted.forget(key)
                continue
            proc = Hosted(key)
            try:
                if "exit" in st:
                    lines = proc.finished(st)
                else:
                    lines = await proc.attach(st)
            except (OSError, asyncio.TimeoutError):
                st = hosted.read_state(key) or st     # bağlanırken kapanmış olabilir
                if "exit" in st:
                    lines = proc.finished(st)
                else:                                 # koşucu yok: bilgisayar kapandı ya da koşucu öldürüldü
                    if p := hosted.child_process(st):
                        await asyncio.to_thread(hosted.end_orphan, p)
                    hosted.forget(key)
                    resume.append(iid)
                    continue
            ch = self._channel(iid)
            ch.status = "starting"
            if proc.resume:                           # koşucu kapatma sinyali almış: çökme değil
                proc.stopping = True
                resume.append(iid)
            self._adopt(iid, proc, Path(inst["path"]), lines)
            if proc.alive:
                self.set_status(iid, "stopping" if proc.stopping else "running" if proc.ready else "starting")
                if proc.stopping:
                    self._watch(iid, self._procs[iid])
                else:
                    self._log(iid, _t("[panel] Panel yeniden açıldı; sunucu kapanmadan çalışmaya devam ediyor."))
        return resume

    def detach_all(self) -> None:
        """Panel kapanıyor, sunucular açık kalacak."""
        for m in self._procs.values():
            m.proc.detach()
        self._procs.clear()

    def refresh_policy(self) -> None:
        """"Sunucular açık kalsın" ayarı değişti: çalışan koşuculara bildirilir."""
        for m in self._procs.values():
            m.proc.send(op="grace", s=hosted.grace())

    # ---------- olaylar ----------
    def _on_line(self, iid: int, line: str, m: _Managed | None = None) -> None:
        self._log(iid, ANSI_RE.sub("", line))
        if not m or not m.proc.alive:
            return
        m.last_line = time.monotonic()
        if STOP_CMD_RE.search(line) and not m.proc.stopping:      # panelin düğmesiyle değil, /stop komutuyla kapatılıyor
            m.proc.stopping = True
            self.set_status(iid, "stopping")
        if m.proc.stopping or CLOSING_RE.search(line):
            m.closing = True
            self._watch(iid, m)
        if m.closing and SAVED in line:
            m.saved_at = m.last_line

    def _on_ready(self, iid: int) -> None:
        if self._channel(iid).status == "starting":
            self.set_status(iid, "running")

    def _on_exit(self, iid: int, m: _Managed, code: int | None) -> None:
        if self._procs.get(iid) is not m:
            return  # bu süreç zaten yenisiyle değiştirilmiş
        del self._procs[iid]
        # Açılmadan (status hâlâ "starting") kendiliğinden kapanan sunucu da başarısız sayılır (örn. EULA)
        failed_start = self._channel(iid).status == "starting" and not m.proc.ready and not m.proc.stopping
        status = "stopped" if (m.proc.stopping or (code == 0 and not failed_start)) else "crashed"
        self._log(iid, _t('[panel] Sunucu kapandı (çıkış kodu: {code})', code=code))
        if status == "crashed":
            asyncio.get_running_loop().create_task(self._analyze_crash(iid, m))
        self.set_status(iid, status)
        if status == "crashed" and self.on_crash:
            try:
                self.on_crash(iid, failed_start)
            except Exception:
                pass                                 # yeniden başlatma yardımcıdır; panelin işini bozmasın

    async def _analyze_crash(self, iid: int, m: _Managed) -> None:
        """Çökmeden sonra konsolu + crash raporunu inceler, nedeni konsola ve arayüze bildirir."""
        try:
            res = await asyncio.to_thread(analyze, m.folder, self.history(iid), m.started_at)
        except Exception:
            return                                   # analiz yardımcıdır; hata panelin işini bozmasın
        ch = self._channel(iid)
        if ch.status != "crashed":
            return                                   # bu arada yeniden başlatılmış
        for line in console_lines(res):
            self._log(iid, line)
        ch.last_crash = res
        ch.publish({"type": "crash", **res})

    def crash_info(self, iid: int) -> dict | None:
        return self._channel(iid).last_crash

    # ---------- durdur / öldür ----------
    async def stop(self, iid: int, timeout: int = 60, limit: int = STOP_MAX) -> None:
        """Düzgün durdurur; kapanana (ya da kapatılana) kadar bekler."""
        if iid in self._launching:
            self._launching[iid] = True
            return
        m = self._procs.get(iid)
        if not m or not m.proc.alive:
            return
        m.proc.stopping = m.closing = True
        self.set_status(iid, "stopping")
        m.proc.send(op="stop")
        await self._wait_closed(iid, m, timeout, limit)

    def _watch(self, iid: int, m: _Managed) -> None:
        if not m.watch:
            m.watch = asyncio.get_running_loop().create_task(self._wait_closed(iid, m))

    async def _wait_closed(self, iid: int, m: _Managed, timeout: int = 60, limit: int = STOP_MAX) -> None:
        """Kapanmakta olan sunucuyu bekler. `timeout` saniye boyunca hiçbir şey yazmazsa ya da dünyayı kaydettiği hâlde
        kapanmazsa (bazı modlar Java'yı açık bırakır) süreci sonlandırır; büyük bir dünya kaydedilirken kesmez."""
        begin = time.monotonic()
        while not await m.proc.wait(0.5) and self._procs.get(iid) is m:
            now = time.monotonic()
            if m.saved_at and now - m.saved_at > SAVED_GRACE:
                self._log(iid, _t("[panel] Dünya kaydedildi ama bir mod Java'nın kapanmasını engelledi; süreç sonlandırılıyor."))
            elif now - begin > limit or now - max(begin, m.last_line) > timeout:
                self._log(iid, _t('[panel] {timeout} sn içinde kapanmadı, zorla sonlandırılıyor.', timeout=round(now - begin)))
            else:
                continue
            if m.proc.stopping:
                await self.kill(iid)
            else:                                    # çökerken takılmış: çökme sayılsın ki yeniden başlatılsın
                await asyncio.to_thread(hosted.kill_tree, m.proc.pid)
                await m.proc.wait(10)
            return

    async def kill(self, iid: int) -> None:
        if iid in self._launching:
            self._launching[iid] = True
            return
        m = self._procs.get(iid)
        if not m or not m.proc.alive:
            return
        await m.proc.kill()
        await m.proc.wait(10)

    async def restart(self, inst: dict) -> None:
        await self.stop(inst["id"])
        await self.start(inst)

    async def stop_all(self, timeout: int = 30) -> None:
        await asyncio.gather(*(self.stop(i, timeout, timeout) for i in list(self._procs)), return_exceptions=True)

    # ---------- komut ----------
    async def send_command(self, iid: int, command: str) -> None:
        m = self._procs.get(iid)
        if not m or not m.proc.alive:
            raise ProcessError(_t("Sunucu çalışmıyor."))
        command = command.replace("\r", " ").replace("\n", " ").strip()[:500]
        if not command:
            return
        self._log(iid, f"> {command}")
        if not m.proc.send(op="in", l=command):
            raise ProcessError(_t("Komut gönderilemedi (süreç kapanıyor olabilir)."))
