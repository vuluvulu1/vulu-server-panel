"""Zamanlanmış görevler: başlama anı ve gece yarısı."""
import asyncio
import datetime as dt

import pytest

from conftest import make_instance, run
from app.db import get_conn
from app.services.scheduler import Scheduler

MONDAY = dt.datetime(2026, 12, 28)


@pytest.mark.parametrize("time_hm, days, warn, now, target", [
    ("00:00", "2", 5, dt.timedelta(hours=23, minutes=54), None),
    ("00:00", "2", 5, dt.timedelta(hours=23, minutes=55), "2026-12-29 00:00"),         # uyarı bir önceki güne düşer
    ("00:02", "2", 5, dt.timedelta(hours=24, minutes=1), "2026-12-29 00:02"),
    ("00:00", "1", 5, dt.timedelta(hours=23, minutes=57), None),                       # yalnız pazartesi: salı 00:00 değil
    ("04:00", "1", 10, dt.timedelta(hours=3, minutes=50), "2026-12-28 04:00"),
    ("04:00", "1", 10, dt.timedelta(hours=4, minutes=1), "2026-12-28 04:00"),
    ("04:00", "1", 10, dt.timedelta(hours=4, minutes=3), None),
    ("23:59", "1", 0, dt.timedelta(hours=24), "2026-12-28 23:59"),                     # tam gece yarısında gelen denetim
])
def test_when_a_task_starts(monkeypatch, time_hm, days, warn, now, target):
    inst = make_instance()
    with get_conn() as c:
        c.execute("DELETE FROM schedules")
        c.execute("INSERT INTO schedules (instance_id, kind, time_hm, days, warn_minutes, enabled) VALUES (?, 'restart', ?, ?, ?, 1)", (inst["id"], time_hm, days, warn))
    seen = []

    async def fake(self, s, t, slot):
        seen.append(slot)
    monkeypatch.setattr(Scheduler, "_run", fake)

    async def go():
        s = Scheduler(None, None, None)
        s._tick(MONDAY + now)
        s._running.clear()
        s._tick(MONDAY + now + dt.timedelta(seconds=15))          # aynı görev ikinci kez başlamaz
        await asyncio.sleep(0)
    run(go())
    assert seen == ([target] if target else [])
