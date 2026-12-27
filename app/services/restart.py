"""Panelin kendini yeniden başlatması: run.py'ye işaret bırakılır, o da paneli yeni kodla/ayarlarla yeniden açar.
Sunucular ve playit koşucularda çalıştığı için bu sırada açık kalır; panel açılınca onlara yeniden bağlanır."""
import asyncio
import os
import shutil
import subprocess
import sys

from ..config import DATA_DIR, SUPERVISED
from ..i18n import _t
from ..panel_settings import keep_servers

RESTART_FLAG = DATA_DIR / "restart.flag"
_restarting = False


def busy_reason() -> str:
    """Panel yeniden başlarsa yarıda kalacak bir iş varsa açıklaması."""
    from .container import jobs, launcher
    if launcher._prep or jobs.running():
        return _t("Şu an bir kurulum, indirme ya da yedekleme sürüyor; bitince tekrar dene.")
    return ""


def request_restart(delay: float = 0.5) -> None:
    async def later():
        global _restarting
        await asyncio.sleep(delay)                    # yanıt tarayıcıya ulaşsın
        _restarting = True
        RESTART_FLAG.parent.mkdir(parents=True, exist_ok=True)
        RESTART_FLAG.write_text(str(os.getpid()))
    asyncio.get_running_loop().create_task(later())


def can_restart() -> bool:
    return SUPERVISED


def _machine_stopping() -> bool:
    """systemd bilgisayarı kapatıyorsa sunucular panelle birlikte düzgünce kaydedilmeli."""
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        return False
    try:
        r = subprocess.run(["systemctl", "is-system-running"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() == "stopping"
    except (OSError, subprocess.TimeoutExpired):
        return False


def leave_running() -> bool:
    """Panel kapanırken sunucular açık mı kalmalı?"""
    return _restarting or (keep_servers(DATA_DIR) and not _machine_stopping())
