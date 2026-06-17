from fastapi import APIRouter
from fastapi import WebSocket
from fastapi import WebSocketDisconnect

from app.redis_client import get_redis
from app.constants import EVENT_CHANNEL
from app.constants import ALERT_CHANNEL

router = APIRouter(
    tags=["WebSocket"],
)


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


@router.websocket("/ws/stream")
async def websocket_stream(
    websocket: WebSocket,
):
    await manager.connect(
        websocket
    )

    redis = get_redis()

    pubsub = redis.pubsub()

    await pubsub.subscribe(
        EVENT_CHANNEL
    )

    try:
        async for message in pubsub.listen():

            if (
                message["type"]
                == "message"
            ):
                await websocket.send_text(
                    message["data"]
                )

    except WebSocketDisconnect:

        manager.disconnect(
            websocket
        )

    finally:

        await pubsub.unsubscribe(
            EVENT_CHANNEL
        )

        await redis.aclose()


@router.websocket("/ws/alerts")
async def websocket_alerts(
    websocket: WebSocket,
):
    await manager.connect(
        websocket
    )

    redis = get_redis()

    pubsub = redis.pubsub()

    await pubsub.subscribe(
        ALERT_CHANNEL
    )

    try:
        async for message in pubsub.listen():

            if (
                message["type"]
                == "message"
            ):
                await websocket.send_text(
                    message["data"]
                )

    except WebSocketDisconnect:

        manager.disconnect(
            websocket
        )

    finally:

        await pubsub.unsubscribe(
            ALERT_CHANNEL
        )

        await redis.aclose()