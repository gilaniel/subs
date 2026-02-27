# FastAPI Main Application
import logging
import logging.handlers
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from contextlib import asynccontextmanager
from pathlib import Path

from app.database import init_db
from app.config import get_settings
from app.routers import projects, videos, exports

# ── Logging setup ──────────────────────────────────────────────
_log_format = "%(asctime)s %(levelname)-5s [%(name)s] %(message)s"
_date_format = "%H:%M:%S"

logging.basicConfig(level=logging.INFO, format=_log_format, datefmt=_date_format)

# Rotating file log: logs/verify.log (5 MB, 3 backups)
_logs_dir = Path(__file__).parent.parent / "logs"
_logs_dir.mkdir(exist_ok=True)
_file_handler = logging.handlers.RotatingFileHandler(
    _logs_dir / "verify.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
)
_file_handler.setFormatter(logging.Formatter(_log_format, datefmt=_date_format))
logging.getLogger().addHandler(_file_handler)

# Quiet noisy loggers
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events"""
    # Startup: Initialize database
    init_db()
    print("[OK] Database initialized")

    # Cleanup zombie tasks: mark stale in-progress tasks as error
    _cleanup_stale_tasks()

    yield
    # Shutdown
    print("[OK] Shutting down...")


def _cleanup_stale_tasks():
    """Mark any in-progress tasks as error after server restart.

    When uvicorn restarts, background tasks are killed mid-flight.
    This ensures those videos don't stay stuck in a working state forever.
    """
    from app.database import SessionLocal
    from app.models import VideoFile

    logger = logging.getLogger("startup")
    db = SessionLocal()
    try:
        # 1. Stale transcription tasks (status = processing)
        stale_processing = db.query(VideoFile).filter(
            VideoFile.status == "processing"
        ).all()
        for v in stale_processing:
            v.status = "error"
            v.error_message = "Server restarted while processing — please retry"
            logger.warning(f"Video {v.id}: processing → error (server restart)")

        # 2. Stale verify tasks (verify_status stores compound strings like
        #    "verifying 21/29|processing|...", so match by prefix with LIKE)
        from sqlalchemy import or_
        stale_verify_prefixes = ("uploading", "waiting", "verifying", "splitting", "merging", "encoding")
        stale_verify = db.query(VideoFile).filter(
            or_(*(VideoFile.verify_status.like(f"{p}%") for p in stale_verify_prefixes))
        ).all()
        for v in stale_verify:
            old_status = v.verify_status
            v.verify_status = "error"
            v.verify_error = f"Server restarted during '{old_status}' — please retry"
            logger.warning(f"Video {v.id}: verify '{old_status}' → error (server restart)")

        total = len(stale_processing) + len(stale_verify)
        if total:
            db.commit()
            print(f"[OK] Cleaned up {total} stale task(s)")
        else:
            print("[OK] No stale tasks found")
    except Exception as e:
        logger.error(f"Stale task cleanup failed: {e}")
        db.rollback()
    finally:
        db.close()


app = FastAPI(
    title="Subtitle Automation Dashboard",
    description="Local tool for video transcription and subtitle generation",
    version="0.1.0",
    lifespan=lifespan
)

# Static files and templates
static_path = Path(__file__).parent.parent / "static"
templates_path = Path(__file__).parent.parent / "templates"

static_path.mkdir(exist_ok=True)
templates_path.mkdir(exist_ok=True)

app.mount("/static", StaticFiles(directory=str(static_path)), name="static")
templates = Jinja2Templates(directory=str(templates_path))

# Include routers
app.include_router(projects.router, prefix="/api/projects", tags=["Projects"])
app.include_router(videos.router, prefix="/api/videos", tags=["Videos"])
app.include_router(exports.router, prefix="/api/exports", tags=["Exports"])


# === Page Routes ===
from fastapi import Request

@app.get("/")
async def index(request: Request):
    """Main dashboard page"""
    return templates.TemplateResponse("index.html", {"request": request})


@app.get("/projects/{project_id}")
async def project_detail(request: Request, project_id: int):
    """Project detail page with video list"""
    return templates.TemplateResponse("project.html", {
        "request": request,
        "project_id": project_id
    })
