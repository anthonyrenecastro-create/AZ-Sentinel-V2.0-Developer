from fastapi import FastAPI

from gateway.api.routes_pipeline import router as pipeline_router
from gateway.api.routes_stabilize import router as stabilize_router
from gateway.core.config import load_settings

app = FastAPI(title="AZ Sentinel V2.0 Developer", version="0.1.0")
app.include_router(stabilize_router)
app.include_router(pipeline_router)
settings = load_settings()


@app.get("/v1/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "deterministic_mode": settings.deterministic_mode,
        "engine_seed": settings.default_seed,
    }
