"""Sunucu kopyalama: dosyalar yeni bir klasöre kopyalanır, kayıt yeni ad ve portla eklenir. Kaynak sunucu kapalı olmalı.

Kopyalanmayanlar: günlükler, çökme raporları, önbellekler, eski mod/ayar kopyaları, zamanlamalar, yedekler ve RCON bilgisi
(ilk başlatmada yenisi üretilir). İstenirse dünya da kopyalanmaz; yeni sunucu ilk açılışta kendi dünyasını oluşturur.
"""
import asyncio
import re
import shutil
import uuid
from pathlib import Path

from ..config import INSTANCES_DIR
from ..db import get_conn, used_ports
from .backup import EXCLUDE_TOP, SKIP_SUFFIX, _rmtree, world_dirs
from .jobs import Job, JobError, JobManager
from .properties import update_properties
from ..i18n import _t

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
TMP_PREFIX = ".kopya-"
SKIP_TOP = EXCLUDE_TOP | {".vulu-old-mods", ".vulu-old-config"}
NOT_COPIED = {"id", "name", "path", "port", "rcon_port", "rcon_password", "status", "created_at"}


def clean_leftovers() -> None:
    """Panel kopyalama sürerken kapanmışsa yarım kalan geçici klasörü siler."""
    for p in INSTANCES_DIR.glob(TMP_PREFIX + "*"):
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)


class Cloner:
    def __init__(self, jobs: JobManager, pm) -> None:
        self.jobs, self.pm = jobs, pm

    def ensure_job(self, inst: dict, name: str, port: int, worlds: bool) -> Job:
        """Bilgileri denetler ve kopyalamayı başlatır. Sorun varsa JobError."""
        if not NAME_RE.match(name):
            raise JobError(_t("Ad 1-32 karakter olmalı; harf, rakam, tire ve alt çizgi içerebilir (boşluk yok)."))
        if not 1024 <= port <= 65535:
            raise JobError(_t("Port 1024-65535 arasında bir sayı olmalı."))
        if port in used_ports():
            raise JobError(_t('{port_i} portunu başka bir sunucu kullanıyor.', port_i=port))
        with get_conn() as c:
            taken = c.execute("SELECT 1 FROM instances WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
        if taken:
            raise JobError(_t("Bu isimde bir sunucu zaten var."))
        if (INSTANCES_DIR / name).exists():
            raise JobError(_t("instances/{name} klasörü zaten var (panelden kaldırılmış eski bir sunucu olabilir). Başka bir ad seç.", name=name))
        return self.jobs.start("clone", _t("{name} kopyalanıyor", name=inst["name"]), f"clone-{inst['id']}", lambda j: self._run(j, inst, name, port, worlds))

    async def _run(self, job: Job, inst: dict, name: str, port: int, worlds: bool) -> dict:
        if self.pm.status(inst["id"]) not in ("stopped", "crashed"):
            raise JobError(_t("Kopyalamak için önce sunucuyu durdur."))
        src, dest, tmp = Path(inst["path"]), INSTANCES_DIR / name, INSTANCES_DIR / f"{TMP_PREFIX}{uuid.uuid4().hex[:12]}"
        loop = asyncio.get_running_loop()
        try:
            await asyncio.to_thread(self._copy, job, src, tmp, worlds, loop)
            job.update(97, "save", _t("Kaydediliyor…"))
            if (tmp / "server.properties").is_file():
                update_properties(tmp / "server.properties", {"server-port": str(port)})
            tmp.rename(dest)
            with get_conn() as c:
                row = {k: v for k, v in dict(c.execute("SELECT * FROM instances WHERE id = ?", (inst["id"],)).fetchone()).items() if k not in NOT_COPIED}
                row.update(name=name, path=str(dest), port=port)
                iid = c.execute(f"INSERT INTO instances ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values())).lastrowid
        except OSError as e:
            raise JobError(_t("Kopyalanamadı: {e}", e=e.strerror or e))
        finally:
            if tmp.exists():
                await asyncio.to_thread(_rmtree, tmp)
        return {"id": iid, "name": name}

    @staticmethod
    def _copy(job: Job, src: Path, tmp: Path, worlds: bool, loop) -> None:
        skip = SKIP_TOP | (set() if worlds else set(world_dirs(src)))
        files = [p for t in src.iterdir() if t.name not in skip for p in ([t] if t.is_file() else t.rglob("*"))
                 if p.is_file() and not p.is_symlink() and p.name != "session.lock" and not p.name.endswith(SKIP_SUFFIX)]
        total = sum(p.stat().st_size for p in files) or 1
        if shutil.disk_usage(src).free < total + 300 * 2**20:
            raise JobError(_t("Diskte yeterli boş alan yok."))
        tmp.mkdir(parents=True)
        done = 0
        for i, p in enumerate(files, 1):
            to = tmp / p.relative_to(src)
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, to)
            done += p.stat().st_size
            if i % 25 == 0 or i == len(files):
                loop.call_soon_threadsafe(job.update, 2 + 94 * done / total, "copy", f"[{i}/{len(files)}] {p.name[-80:]}")
