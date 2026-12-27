import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .. import auth, permissions
from ..db import get_instance
from ..i18n import _t
from ..services.process import ProcessError, process_manager as pm

router = APIRouter()


@router.websocket("/ws/instances/{iid}/console")
async def console_ws(ws: WebSocket, iid: int):
    if not get_instance(iid):
        await ws.close(code=4404)
        return
    await ws.accept()

    # subscribe + history arasında await yok -> satır kaçmaz, tekrarlanmaz
    q = pm.subscribe(iid)
    await ws.send_json({"type": "history", "lines": pm.history(iid), "status": pm.status(iid), "progress": pm.progress(iid),
                        "crash": getattr(pm, "crash_info", lambda _i: None)(iid)})

    async def sender() -> None:
        try:
            while True:
                await ws.send_json(await q.get())
        except Exception:
            pass  # istemci gitti

    sid = ws.scope["state"]["user"]["sid"]

    async def guard() -> None:
        """Oturum kapanır ya da kullanıcının yetkisi alınırsa açık konsol da kapanır."""
        while True:
            await asyncio.sleep(20)
            user = auth.session_by_id(sid)
            if not user or not permissions.visible(user, iid):
                await ws.close(code=4401)
                return

    send_task, guard_task = asyncio.create_task(sender()), asyncio.create_task(guard())
    try:
        while True:
            try:
                data = json.loads(await ws.receive_text())
            except json.JSONDecodeError:
                continue
            cmd = str(data.get("cmd", "")).strip() if isinstance(data, dict) else ""
            if not cmd:
                continue
            user = auth.session_by_id(sid)
            if not permissions.can(user, "operate") or not permissions.visible(user, iid):
                await ws.send_json({"type": "error", "message": _t("Konsola komut göndermek için yetkin yok.")})
                continue
            try:
                await pm.send_command(iid, cmd)
            except ProcessError as e:
                await ws.send_json({"type": "error", "message": str(e)})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        send_task.cancel()
        guard_task.cancel()
        pm.unsubscribe(iid, q)
