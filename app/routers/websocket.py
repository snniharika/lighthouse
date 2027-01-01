import asyncio
import hashlib
import logging
from collections.abc import Callable

from fastapi import APIRouter
from fastapi import WebSocket
from fastapi import WebSocketDisconnect

from app.auth_utils import verify_access_token
from app.constants import user_alert_channel
from app.constants import user_event_channel
from app.crud.user import get_user_by_username
from app.database import SessionLocal
from app.redis_client import get_redis

logger = logging.getLogger(__name__)

router = APIRouter(
    tags=["WebSocket"],
)

WS_POLICY_VIOLATION_CODE = 1008
WS_INTERNAL_ERROR_CODE = 1011


class ConnectionManager:
    def __init__(self):
        self.active_connections: list[
            WebSocket
        ] = []

    async def connect(
        self,
        websocket: WebSocket,
    ):
        await websocket.accept()

        self.active_connections.append(
            websocket
        )

    def disconnect(
        self,
        websocket: WebSocket,
    ):
        if (
            websocket
            in self.active_connections
        ):
            self.active_connections.remove(
                websocket
            )


manager = ConnectionManager()


async def _listen_for_messages(websocket: WebSocket, pubsub) -> None:
    async for message in pubsub.listen():
        if message["type"] == "message":
            await websocket.send_text(message["data"])


async def _wait_for_disconnect(websocket: WebSocket) -> None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


def _extract_bearer_token(websocket: WebSocket) -> str | None:
    auth_header = websocket.headers.get("authorization")
    if not auth_header:
        return None

    parts = auth_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None

    token = parts[1].strip()
    return token or None


def _authenticate_websocket(websocket: WebSocket) -> int | None:
    token = _extract_bearer_token(websocket)
    if token is None:
        logger.warning(
            "WebSocket authentication failed: missing or malformed Authorization header"
        )
        return None

    username = verify_access_token(token)
    if username is None:
        return None

    db = SessionLocal()
    try:
        user = get_user_by_username(db, username)
        if user is None:
            logger.warning(
                "WebSocket authentication failed: subject no longer exists"
            )
            return None
        return user.id
    finally:
        db.close()


async def _authenticate_ticket(ticket: str) -> int | None:
    ticket_key = "websocket-ticket:" + hashlib.sha256(
        ticket.encode("utf-8")
    ).hexdigest()
    redis = None
    try:
        redis = get_redis()
        username = await redis.getdel(ticket_key)
    except Exception:
        logger.exception("WebSocket ticket authentication failed")
        return None
    finally:
        if redis is not None:
            try:
                await redis.aclose()
            except Exception:
                logger.warning("Failed to close Redis client after ticket lookup")

    if not isinstance(username, str) or not username:
        return None

    db = SessionLocal()
    try:
        user = get_user_by_username(db, username)
        if user is None:
            logger.warning("WebSocket ticket subject no longer exists")
            return None
        return user.id
    finally:
        db.close()


async def _stream_user_channel(
    websocket: WebSocket,
    channel_builder: Callable[[int], str],
) -> None:
    ticket = websocket.query_params.get("ticket")
    if ticket is None:
        user_id = _authenticate_websocket(websocket)
    else:
        user_id = await _authenticate_ticket(ticket)
    if user_id is None:
        await websocket.close(code=WS_POLICY_VIOLATION_CODE)
        return

    channel = channel_builder(user_id)
    redis = None
    pubsub = None
    subscribed = False
    stream_tasks = []

    await manager.connect(websocket)
    try:
        redis = get_redis()
        pubsub = redis.pubsub()
        await pubsub.subscribe(channel)
        subscribed = True

        stream_tasks = [
            asyncio.create_task(_listen_for_messages(websocket, pubsub)),
            asyncio.create_task(_wait_for_disconnect(websocket)),
        ]
        done, pending = await asyncio.wait(
            stream_tasks,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()
    except WebSocketDisconnect:
        logger.debug("WebSocket client disconnected")
    except Exception:
        logger.exception("WebSocket streaming error")
        try:
            await websocket.close(code=WS_INTERNAL_ERROR_CODE)
        except Exception:
            logger.debug("Unable to close WebSocket after streaming error", exc_info=True)
    finally:
        for task in stream_tasks:
            if not task.done():
                task.cancel()
        if stream_tasks:
            await asyncio.gather(*stream_tasks, return_exceptions=True)
        manager.disconnect(websocket)
        if pubsub is not None:
            if subscribed:
                try:
                    await pubsub.unsubscribe(channel)
                except Exception:
                    logger.warning(
                        "Failed to unsubscribe Redis pubsub channel"
                    )
            try:
                await pubsub.aclose()
            except Exception:
                logger.warning("Failed to close Redis pubsub")
        if redis is not None:
            try:
                await redis.aclose()
            except Exception:
                logger.warning("Failed to close Redis client")


@router.websocket("/ws/stream")
async def websocket_stream(
    websocket: WebSocket,
):
    await _stream_user_channel(
        websocket=websocket,
        channel_builder=user_event_channel,
    )


@router.websocket("/ws/alerts")
async def websocket_alerts(
    websocket: WebSocket,
):
    await _stream_user_channel(
        websocket=websocket,
        channel_builder=user_alert_channel,
    )