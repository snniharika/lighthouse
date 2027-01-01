import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.es_client import ensure_index
from app.routers.auth import router as auth_router
from app.routers.events import router as events_router
from app.routers.websocket import router as websocket_router
from app.routers.health import router as health_router
from app.routers import alerts
from app.routers.admin import router as admin_router
from slowapi.middleware import SlowAPIMiddleware
from app.rate_limit import limiter
from prometheus_fastapi_instrumentator import Instrumentator
from app.pipeline_metrics import register_api_metrics

app = FastAPI(
    title="Lighthouse API"
)

allowed_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
]
if allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

app.state.limiter = limiter

app.add_middleware(
    SlowAPIMiddleware
)

app.include_router(auth_router)
app.include_router(events_router)
app.include_router(websocket_router)
app.include_router(health_router)
app.include_router(alerts.router)
app.include_router(admin_router)

register_api_metrics()

@app.on_event("startup")
def startup_event():
    ensure_index()
    

Instrumentator().instrument(app).expose(app)

@app.get("/")
def root():
    return {"status": "running"}