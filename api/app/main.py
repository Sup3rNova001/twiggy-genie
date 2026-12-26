import contextlib
import logging
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.agent import checkpointing
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal, create_all
from app.core.errors import DomainError
from app.mcp.server import mcp
from app.routers import auth, chat, chats, commerce, group
from app.services import simulator
from app.services.seed import seed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
settings = get_settings()

mcp_app = mcp.streamable_http_app()


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    local = urlsplit(settings.resolved_public_base_url).hostname in {"localhost", "127.0.0.1", "test"}
    if not local and settings.jwt_secret == Settings.model_fields["jwt_secret"].default:
        raise RuntimeError("JWT_SECRET must be set to a strong random value outside local development.")
    await create_all()
    if settings.auto_seed:
        async with SessionLocal() as session:
            await seed(session)
    async with checkpointing.running(), simulator.running(), mcp.session_manager.run():
        yield


app = FastAPI(
    title="Twiggy API",
    version="1.0.0",
    description="Twiggy Commerce API + MCP server (/mcp) + Genie agent (/api/chat)",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["mcp-session-id", "WWW-Authenticate", "Retry-After"],
)


@app.exception_handler(DomainError)
async def domain_error_handler(_: Request, exc: DomainError):
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={
            "ok": False,
            "error": {"code": "VALIDATION_ERROR", "message": "Invalid request", "details": exc.errors()},
        },
    )


@app.get("/health", tags=["meta"])
async def health():
    store = checkpointing.current()
    return {"ok": True, "chat_memory": store.kind, **({"degraded": True} if store.degraded else {})}


app.include_router(auth.router)
app.include_router(commerce.router)
app.include_router(group.router)
app.include_router(chat.router)
app.include_router(chats.router)


def _serve_web(dist: Path) -> None:
    """Serve the built React app. Routes are explicit so /mcp and /api/* are never shadowed."""
    index = dist / "index.html"

    def file_route(file: Path, headers: dict[str, str] | None = None):
        async def serve() -> FileResponse:
            return FileResponse(file, headers=headers)

        return serve

    spa = file_route(index, {"Cache-Control": "no-cache"})
    for path in ("/", "/login", "/profile", "/group", "/group/{code}", "/c/{thread_id}"):
        app.add_api_route(path, spa, methods=["GET", "HEAD"], include_in_schema=False)
    for file in dist.iterdir():
        if file.is_file() and file.name != "index.html":
            app.add_api_route(
                f"/{file.name}", file_route(file), methods=["GET", "HEAD"], include_in_schema=False
            )
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")


if settings.web_dist_path:
    _serve_web(settings.web_dist_path)

# MCP Streamable HTTP endpoint at /mcp (plus OAuth protected-resource metadata). Mounted last so the
# FastAPI routes above take precedence.
app.mount("/", mcp_app)
