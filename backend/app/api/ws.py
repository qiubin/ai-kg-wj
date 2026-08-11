from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import logging

from app.core.notifier import notifier

router = APIRouter(prefix="/ws", tags=["websocket"])
logger = logging.getLogger("zoe-cdss")

@router.websocket("/notifications")
async def websocket_endpoint(websocket: WebSocket):
    await notifier.connect(websocket)
    try:
        while True:
            # We don't expect messages from the client right now, 
            # but we need to keep the connection open and listen for disconnects
            data = await websocket.receive_text()
    except WebSocketDisconnect:
        notifier.disconnect(websocket)
    except Exception as e:
        logger.warning(f"WebSocket error: {e}")
        notifier.disconnect(websocket)
