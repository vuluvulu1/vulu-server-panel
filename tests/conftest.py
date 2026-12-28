"""Testlerin ortak parçaları. Hiçbir test internete çıkmaz ve gerçek panel verisine dokunmaz:
veri klasörü geçicidir (VULU_HOME), bütün HTTP istekleri `net` ile taklit edilir."""
import asyncio
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("VULU_TEST_HOME") or tempfile.mkdtemp(prefix="vulu-test-")).resolve()
os.environ.update(VULU_HOME=str(HOME), VULU_API="https://vulu.test/api")
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.db import get_conn, init_db  # noqa: E402
from app.services import http  # noqa: E402


class Net:
    """Sahte internet: adres deseni → yanıt. Tanımsız adrese giden istek testi düşürür."""

    def __init__(self) -> None:
        self.routes: list[tuple[re.Pattern, object, str]] = []
        self.calls: list[str] = []

    def on(self, pattern: str, reply, method: str = "") -> None:
        self.routes.insert(0, (re.compile(pattern), reply, method))

    def file(self, url: str, data: bytes) -> None:
        self.on(re.escape(url) + "$", data)

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.calls.append(f"{req.method} {url}")
        media = url.replace("//mediafilez.forgecdn.net/", "//edge.forgecdn.net/")      # asıl dosya sunucusu: aynı dosyalar
        for rx, reply, method in self.routes:
            if (rx.search(url) or rx.search(media)) and method in ("", req.method):
                out = reply(req) if callable(reply) else reply
                if isinstance(out, httpx.Response):
                    return out
                if isinstance(out, int):
                    return httpx.Response(out, json={"error": f"hata {out}"})
                if isinstance(out, bytes):
                    if req.url.host == "edge.forgecdn.net":         # gerçeği gibi: Range'e 404, düz isteğe yönlendirme
                        return httpx.Response(404) if "range" in req.headers else httpx.Response(302, headers={"location": url.replace("//edge.", "//mediafilez.")})
                    return ranged(req, out)
                return httpx.Response(200, json=out)
        return httpx.Response(599, text=f"tanımsız adres: {url}")


def ranged(req: httpx.Request, data: bytes) -> httpx.Response:
    m = re.match(r"bytes=(\d+)-(\d+)", req.headers.get("range", ""))
    if not m:
        return httpx.Response(200, content=data)
    a, b = int(m[1]), min(int(m[2]), len(data) - 1)
    return httpx.Response(206, content=data[a:b + 1], headers={"content-range": f"bytes {a}-{b}/{len(data)}"})


@pytest.fixture
def net(monkeypatch):
    n = Net()
    monkeypatch.setattr(http, "TRANSPORT", httpx.MockTransport(n))
    return n


@pytest.fixture(autouse=True)
def clean_db():
    init_db()
    with get_conn() as c:
        for t in ("schedules", "sessions", "instances", "users"):
            c.execute(f"DELETE FROM {t}")
    yield


def run(coro):
    return asyncio.run(coro)


def sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


def sha512(b: bytes) -> str:
    return hashlib.sha512(b).hexdigest()


def jar(name: str, *, client: bool = False, version: str = "1") -> bytes:
    """Küçük, geçerli bir Fabric mod jar'ı."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("fabric.mod.json"), json.dumps({"schemaVersion": 1, "id": name, "version": version, "environment": "client" if client else "*"}))
    return buf.getvalue()


def make_zip(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    return buf.getvalue()


_n = [0]


def make_instance(**fields) -> dict:
    """Veritabanında ve diskte boş bir sunucu."""
    from app.db import get_instance
    _n[0] += 1
    name = fields.pop("name", f"sunucu{_n[0]}")
    folder = HOME / "instances" / name
    folder.mkdir(parents=True, exist_ok=True)
    row = {"name": name, "path": str(folder), "port": 25000 + _n[0], "loader": "fabric", "mc_version": "1.21.1", **fields}
    with get_conn() as c:
        iid = c.execute(f"INSERT INTO instances ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values())).lastrowid
    return get_instance(iid)
