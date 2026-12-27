"""Panel kapanırken çalışan sunucuları hatırlar, açılınca yeniden başlatır.

Böylece panel güncellemesi ya da bilgisayarın yeniden başlaması (örneğin her gece otomatik reset) sunucuları kapalı
bırakmaz. Çöken ya da elle durdurulan sunucular listede olmadığı için açılmaz.

Liste, sunucu gerçekten açılana kadar silinmez: panel yeniden açma sırasında (sunucu hâlâ hazırlanırken) bir kez daha
yeniden başlarsa sunucu unutulmaz. 2026-12-02'de otomatik güncelleme paneli 16 sn arayla iki kez yeniden başlattı;
liste ilk açılışta silindiği için vulu-resmi bir gün kapalı kaldı.
"""
import asyncio
import json
import logging

from ..config import DATA_DIR
from ..db import get_instance
from ..i18n import _t

log = logging.getLogger("vulu.resume")
RESUME_FILE = DATA_DIR / "resume.json"
START_DELAY = 5          # sn: panel tamamen ayağa kalksın
OPEN_TIMEOUT = 20 * 60   # sn: hazırlık (indirme, mod kurulumu) uzun sürebilir

_pending: set[int] = set()          # yeniden açılacak ama henüz açılmamış sunucular
_task: asyncio.Task | None = None   # referans tutulur: asyncio görevi çöp toplayıcıya gitmesin
_closing = False                    # panel kapanıyor: liste artık değişmez


def _write(ids: set[int]) -> None:
    try:
        if ids:
            RESUME_FILE.write_text(json.dumps(sorted(ids)), encoding="utf-8")
        else:
            RESUME_FILE.unlink(missing_ok=True)
    except OSError:
        log.exception("çalışan sunucu listesi yazılamadı")


def save(ids: list[int]) -> None:
    """Kapanırken: çalışanlar ve henüz açılamamış (sırada bekleyen) sunucular yazılır. Bundan sonra yeniden açma
    görevi listeyi değiştirmez (sunucular durdurulurken "açılamadı" sanıp listeyi silmesin)."""
    global _closing
    _closing = True
    if _task and not _task.done():
        _task.cancel()
    _write(set(ids) | _pending)


def take() -> list[int]:
    """Kayıtlı listeyi okur. Dosya, sunucular açıldıkça küçülür; hepsi denenince silinir."""
    try:
        ids = json.loads(RESUME_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [i for i in ids if isinstance(i, int)]


def start_saved(launcher, extra: list[int] = ()) -> asyncio.Task | None:
    """extra: panel yokken (elektrik kesintisi, bilgisayarın kapanması) durmuş sunucular. Zaten açık olanlar atlanır."""
    global _task
    running = set(launcher.pm.running_ids())
    ids = [i for i in dict.fromkeys([*take(), *extra]) if i not in running]
    _write(set(ids))
    if not ids:
        return None
    _pending.update(ids)
    _task = asyncio.create_task(_start(launcher, ids))
    return _task


def _done(iid: int) -> None:
    """Sunucu açıldı ya da bir kez denendi: listeden çıkar (bozuk bir sunucu her açılışta denenmesin)."""
    if _closing:
        return
    _pending.discard(iid)
    _write(_pending)


async def _wait_open(launcher, iid: int) -> None:
    """Hazırlık bitip süreç çalışana (ya da hata verip durana) kadar bekler."""
    loop = asyncio.get_running_loop()
    end = loop.time() + OPEN_TIMEOUT
    while loop.time() < end:
        status = launcher.pm.status(iid)
        if status == "running" or status not in ("preparing", "starting"):
            return
        await asyncio.sleep(2)


async def _start(launcher, ids: list[int]) -> None:
    await asyncio.sleep(START_DELAY)
    for iid in ids:                       # sırayla: bellek denetimi her sunucu için güncel durumu görsün
        inst = get_instance(iid)
        if not inst:
            _done(iid)
            continue
        launcher.pm.log(iid, _t("[panel] Panel yeniden başladı; sunucu kapanmadan önce çalıştığı için yeniden açılıyor."))
        try:
            await launcher.start(inst)
            await _wait_open(launcher, iid)
        except asyncio.CancelledError:
            raise                         # panel kapanıyor: liste korunur, bir dahaki açılışta denenir
        except Exception as e:
            launcher.pm.log(iid, _t("[panel] Sunucu yeniden açılamadı: {e}", e=e))
            log.warning("sunucu %s yeniden açılamadı: %s", iid, e)
        _done(iid)
