"""Koşucu: bir programı (Minecraft sunucusu, playit) panelden bağımsız çalıştıran küçük süreç.

Panel bunu ayrı bir süreç olarak başlatır; panel kapansa, güncellense ya da çökse de program açık kalır. Koşucu programın
konsolunu okur, son satırları saklar ve panel yeniden açılınca ona aktarır. Yalnızca standart kütüphane kullanır ve panelin
hiçbir dosyasını içe aktarmaz: güncelleme sırasında eski koşucular çalışmaya devam eder.

Bağlantı: yalnızca 127.0.0.1'de rastgele bir port; ilk satırda durum dosyasındaki (yalnızca kullanıcının okuyabildiği) anahtar
istenir. Mesajlar satır satır JSON'dur.
  koşucu → panel : hello, h (eski satır), live, l (yeni satır), ready, exit
  panel → koşucu : in (konsola yaz), stop, kill, grace
"""
import hmac
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque

VERSION = 1
LINES = 1000            # saklanan konsol satırı
LINE_MAX = 16000        # tek satırın en uzun hali
QUEUE_MAX = 20000       # yavaş kalan panel için bekleyen mesaj sınırı
MAX_CLIENTS = 8
STOP_TIMEOUT = 120      # sn: kendiliğinden kapatırken dünyanın kaydedilmesi beklenir
WIN = os.name == "nt"


class Client:
    def __init__(self, sock):
        self.sock, self.q = sock, queue.Queue(maxsize=QUEUE_MAX)

    def put(self, msg, important=False):
        try:
            self.q.put_nowait(msg)
        except queue.Full:
            if important:                       # yer aç: en eski satır düşer, kapanış haberi asla
                try:
                    self.q.get_nowait()
                    self.q.put_nowait(msg)
                except (queue.Empty, queue.Full):
                    pass


class Runner:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.lines = deque(maxlen=LINES)
        self.clients = set()
        self.stdin = queue.Queue()
        self.ready_re = re.compile(cfg["ready"]) if cfg.get("ready") else None
        self.ready = False
        self.stopping = False                   # panel istedi
        self.resume = False                     # panel istemeden (bilgisayar kapanıyor vb.) kapatıldı: sonra yeniden açılmalı
        self.grace = cfg.get("grace")
        self.alone_since = time.monotonic()
        self.stop_at = None
        self.state = {"v": VERSION, "key": cfg["key"], "pid": os.getpid(), "token": cfg["token"], "meta": cfg.get("meta") or {}}

    # ---------- durum dosyası ----------
    def save(self, **kw):
        self.state.update(kw)
        path = self.cfg["state"]
        tmp = path + ".tmp"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        for i in range(50):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:             # Windows: panel o anda okuyor
                time.sleep(0.02)

    # ---------- program ----------
    def spawn(self):
        try:
            self.proc = subprocess.Popen(self.cfg["cmd"], cwd=self.cfg["cwd"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, creationflags=0x08000000 if WIN else 0)
        except FileNotFoundError:
            self.save(error="notfound")
            return False
        except OSError as e:
            self.save(error=str(e))
            return False
        return True

    def broadcast(self, msg, important=False):
        for c in self.clients:
            c.put(msg, important)

    def read_output(self):
        out = self.proc.stdout
        while True:
            try:
                raw = out.readline(LINE_MAX)
            except (OSError, ValueError):
                break
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            with self.lock:
                self.lines.append(line)
                self.broadcast({"t": "l", "l": line})
                if self.ready_re and not self.ready and self.ready_re.search(line):
                    self.ready = True
                    self.broadcast({"t": "ready"}, True)

    def write_input(self):                      # program girdisini okumazsa koşucu kilitlenmesin diye ayrı iş parçacığı
        while True:
            line = self.stdin.get()
            try:
                self.proc.stdin.write(line.encode("utf-8") + b"\n")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                return

    def ask_stop(self):
        if self.cfg.get("stop"):
            self.stdin.put(self.cfg["stop"])
        else:
            try:
                self.proc.terminate()
            except OSError:
                pass

    def close_down(self, *_):
        """Panel istemeden kapatma: sinyal geldi ya da panel uzun süredir yok."""
        if self.stop_at is None:
            self.resume = not self.stopping
            self.stop_at = time.monotonic()
            self.ask_stop()

    # ---------- panel bağlantısı ----------
    def serve(self, srv):
        while True:
            try:
                sock, _ = srv.accept()
            except OSError:
                return
            if len(self.clients) >= MAX_CLIENTS:
                sock.close()
                continue
            threading.Thread(target=self.client, args=(sock,), daemon=True).start()

    def client(self, sock):
        c = Client(sock)
        try:
            sock.settimeout(5)
            f = sock.makefile("rb")
            first = json.loads(f.readline(4096) or b"{}")
            if not hmac.compare_digest(str(first.get("token", "")), self.cfg["token"]):
                return
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self.lock:                     # eski satırlar ile yeniler arasında boşluk ya da tekrar olmaz
                hist = list(self.lines)
                hello = {"t": "hello", "v": VERSION, "pid": self.proc.pid, "started": self.state["started"], "ready": self.ready,
                         "stopping": self.stopping or self.stop_at is not None}
                self.clients.add(c)
            threading.Thread(target=self.sender, args=(c, [hello] + [{"t": "h", "l": x} for x in hist] + [{"t": "live"}]), daemon=True).start()
            for raw in iter(lambda: f.readline(65536), b""):
                self.command(json.loads(raw))
        except (OSError, ValueError):
            pass
        finally:
            with self.lock:
                self.clients.discard(c)
                if not self.clients:
                    self.alone_since = time.monotonic()
            c.put(None, True)
            try:
                sock.close()
            except OSError:
                pass

    def sender(self, c, head):
        try:
            c.sock.sendall("".join(json.dumps(m) + "\n" for m in head).encode())
            while True:
                m = c.q.get()
                if m is None:
                    return
                c.sock.sendall((json.dumps(m) + "\n").encode())
                if m["t"] == "exit":
                    c.sock.shutdown(socket.SHUT_WR)
                    return
        except OSError:
            pass

    def command(self, m):
        op = m.get("op")
        if op == "in":
            self.stdin.put(str(m.get("l", "")).replace("\r", " ").replace("\n", " ")[:2000])
        elif op == "stop":
            self.stopping, self.resume = True, False
            self.ask_stop()
        elif op == "kill":
            self.stopping, self.resume = True, False
            self.proc.kill()
        elif op == "grace":
            self.grace = m.get("s")

    # ---------- ana döngü ----------
    def run(self):
        if not self.spawn():
            return
        srv = socket.create_server(("127.0.0.1", 0))
        self.state["started"] = time.time()
        reader = threading.Thread(target=self.read_output, daemon=True)
        for t in (reader, threading.Thread(target=self.write_input, daemon=True), threading.Thread(target=self.serve, args=(srv,), daemon=True)):
            t.start()
        if not WIN:
            for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(s, self.close_down)
        self.save(port=srv.getsockname()[1], child=self.proc.pid)
        while self.proc.poll() is None:
            now = time.monotonic()
            if self.grace is not None and not self.clients and now - self.alone_since > self.grace:
                self.close_down()
            if self.stop_at is not None and now - self.stop_at > STOP_TIMEOUT:
                self.proc.kill()
            time.sleep(0.2)
        reader.join(3)
        with self.lock:
            done = {"exit": self.proc.returncode, "stopped": self.stopping, "resume": self.resume, "ready": self.ready}
            self.save(tail=list(self.lines), **done)
            self.broadcast({"t": "exit", "code": self.proc.returncode, "stopped": self.stopping, "resume": self.resume}, True)
        srv.close()
        end = time.monotonic() + 5
        while self.clients and time.monotonic() < end:      # panel son satırları alsın
            time.sleep(0.05)


def detach():
    """Ara süreç: asıl koşucuyu başlatıp hemen çıkar; koşucu artık panelin alt süreci değildir."""
    cfg = sys.stdin.buffer.read()
    kw = {}
    if WIN:                                     # penceresiz, ayrı süreç grubu, varsa iş nesnesinin dışında
        kw["creationflags"] = 0x08000000 | 0x00000200 | 0x01000000
    else:
        kw["start_new_session"] = True
    args = [sys.executable, "-I", "-S", os.path.abspath(__file__), "--run"]
    opts = dict(stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=os.path.dirname(json.loads(cfg)["state"]))
    try:
        p = subprocess.Popen(args, **opts, **kw)
    except OSError:
        if not WIN:
            raise
        kw["creationflags"] &= ~0x01000000      # iş nesnesinden çıkmaya izin yok
        p = subprocess.Popen(args, **opts, **kw)
    p.stdin.write(cfg)
    p.stdin.close()
    p.returncode = 0                            # beklenmeyecek: çöp toplayıcı uyarısı çıkmasın


if __name__ == "__main__":
    if "--detach" in sys.argv:
        detach()
    else:
        r = Runner(json.loads(sys.stdin.buffer.read()))
        try:
            r.run()
        except Exception as e:
            r.save(error=repr(e)[:300])
            raise
