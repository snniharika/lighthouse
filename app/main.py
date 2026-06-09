from fastapi import FastAPI

from app.routers.auth import router as auth_router
from app.routers.events import router as events_router
from app.routers.websocket import router as websocket_router

from slowapi.middleware import SlowAPIMiddleware
from app.rate_limit import limiter

app = FastAPI(
    title="Sentinel API"
)

app.state.limiter = limiter

app.add_middleware(
    SlowAPIMiddleware
)

app.include_router(auth_router)
app.include_router(events_router)
app.include_router(websocket_router)

@app.get("/")
def root():
    return {"status": "running"}