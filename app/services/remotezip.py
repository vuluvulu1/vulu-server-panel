"""Uzaktaki bir zip'in yalnızca gereken kısmını okur (HTTP Range).

CurseForge paketlerinin sunucu sürümü yüzlerce MB olabiliyor; hangi modları içerdiğini öğrenmek için zip'in sonundaki
dosya listesi yeter. Sunucu Range desteklemiyorsa `RemoteZipError` verilir, çağıran bu bilgiyi kullanmadan devam eder.
"""
from __future__ import annotations

import io
import zipfile

import httpx

from ..config import USER_AGENT
from . import http

BLOCK = 256 * 1024
MAX_READ = 24 * 2**20                 # toplam okunacak en fazla veri


class RemoteZipError(Exception):
    pass


class _RangeFile(io.RawIOBase):
    def __init__(self, client: httpx.Client, url: str) -> None:
        self.c, self.url, self.pos, self.blocks, self.read_total = client, url, 0, {}, 0
        # Asıl adres önce Range'siz bulunur: edge.forgecdn.net yalnızca düz isteği dosya sunucusuna yönlendirir, Range'e 404 döner
        with client.stream("GET", url) as r:
            r.raise_for_status()
            self.url = str(r.url)
        r = self._range(0, 0)
        total = r.headers.get("content-range", "").rsplit("/", 1)[-1]
        if r.status_code != 206 or not total.isdigit():
            raise RemoteZipError("range desteklenmiyor")
        self.size = int(total)

    def _range(self, a: int, b: int) -> httpx.Response:
        # stream: Range'i yok sayan bir sunucu dosyanın tamamını göndermesin
        with self.c.stream("GET", self.url, headers={"Range": f"bytes={a}-{b}", "Accept-Encoding": "identity"}) as r:
            r.raise_for_status()
            if r.status_code == 206:
                r.read()
            return r

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, off: int, whence: int = 0) -> int:
        self.pos = max(0, (0, self.pos, self.size)[whence] + off)
        return self.pos

    def read(self, n: int = -1) -> bytes:
        end = self.size if n is None or n < 0 else min(self.size, self.pos + n)
        out = bytearray()
        while self.pos < end:
            i = self.pos // BLOCK
            if i not in self.blocks:
                self.read_total += BLOCK
                if self.read_total > MAX_READ:
                    raise RemoteZipError("çok büyük")
                r = self._range(i * BLOCK, min(self.size, (i + 1) * BLOCK) - 1)
                if r.status_code != 206:
                    raise RemoteZipError("range desteklenmiyor")
                self.blocks[i] = r.content
            chunk = self.blocks[i][self.pos - i * BLOCK:][:end - self.pos]
            if not chunk:
                break
            out += chunk
            self.pos += len(chunk)
        return bytes(out)

    def readinto(self, b) -> int:
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)


def _open(url: str, fn):
    try:
        with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT}, transport=http.TRANSPORT) as c:
            with zipfile.ZipFile(_RangeFile(c, url)) as z:
                return fn(z)
    except (httpx.HTTPError, zipfile.BadZipFile, OSError, ValueError, KeyError) as e:
        raise RemoteZipError(str(e)) from e


def names(url: str) -> list[str]:
    return _open(url, lambda z: z.namelist())


def read(url: str, name: str, limit: int) -> bytes:
    def fn(z: zipfile.ZipFile) -> bytes:
        zi = z.getinfo(name)
        if zi.file_size > limit:
            raise RemoteZipError("çok büyük")
        return z.read(zi)
    return _open(url, fn)
