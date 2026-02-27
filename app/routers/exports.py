# Exports API Router
import json
from urllib.parse import quote
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session
from pathlib import Path

from app.database import get_db
from app.models import VideoFile, TranscriptionResult
from app.models.project import Project
from app.services.anomaly_detector import detect_anomalies

router = APIRouter()


@router.get("/{video_id}/raw-json")
async def download_raw_json(video_id: int, db: Session = Depends(get_db)):
    """Download the raw Sonix transcription JSON (word-level data)"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if not video.transcription:
        raise HTTPException(status_code=400, detail="No transcription available. Process the video first.")

    # Always derive the Sonix path from naming convention,
    # because json_path gets overwritten to verified after AI verify.
    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    stem = Path(video.filename).stem
    raw_path = Path(project.folder_path) / "output" / f"{stem}_sonix.json"

    if not raw_path.exists():
        raise HTTPException(status_code=404, detail="Raw transcription file not found on disk")

    response = FileResponse(
        path=str(raw_path),
        media_type="application/json",
        filename=f"{stem}_sonix.json"
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@router.get("/{video_id}/verified-json")
async def download_verified_json(video_id: int, db: Session = Depends(get_db)):
    """Download the AI-verified transcription JSON"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if not video.verify_status or video.verify_status != "done":
        raise HTTPException(status_code=400, detail="AI verification not completed for this video")

    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    stem = Path(video.filename).stem
    verified_path = Path(project.folder_path) / "output" / f"{stem}_verified.json"

    if not verified_path.exists():
        raise HTTPException(status_code=404, detail="Verified JSON file not found on disk")

    response = FileResponse(
        path=str(verified_path),
        media_type="application/json",
        filename=f"{stem}_verified.json"
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@router.get("/{video_id}/anomalies")
async def get_anomalies(video_id: int, source: str = "ai", db: Session = Depends(get_db)):
    """Detect anomalies in transcript words (CPS, duration, corrections, etc.)"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    stem = Path(video.filename).stem
    output_dir = Path(project.folder_path) / "output"

    # Load verified (or raw) words
    verified_path = _resolve_json_path(video, source, db)
    with open(verified_path, "r", encoding="utf-8") as f:
        verified_words = json.load(f)

    # Load raw words for comparison (if available)
    raw_words = None
    raw_path = output_dir / f"{stem}_sonix.json"
    if raw_path.exists():
        with open(raw_path, "r", encoding="utf-8") as f:
            raw_words = json.load(f)

    anomalies = detect_anomalies(verified_words, raw_words)
    error_count = sum(1 for a in anomalies if a["severity"] == "error")
    attention_count = sum(1 for a in anomalies if a["severity"] == "attention")

    return {
        "anomalies": anomalies,
        "counts": {
            "error": error_count,
            "attention": attention_count,
            "total": len(anomalies),
        }
    }



# ── Helper: resolve the active JSON path for editing ──────────────

def _resolve_json_path(
    video: VideoFile, source: str, db: Session
) -> Path:
    """Return the file path for the given subtitle source ('raw' or 'ai')."""
    if source == "ai":
        project = db.query(Project).filter(Project.id == video.project_id).first()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        stem = Path(video.filename).stem
        p = Path(project.folder_path) / "output" / f"{stem}_verified.json"
    else:
        if not video.transcription:
            raise HTTPException(status_code=400, detail="No transcription available")
        p = Path(video.transcription.json_path)

    if not p.exists():
        raise HTTPException(status_code=404, detail=f"JSON file not found: {p.name}")
    return p


def _load_words(path: Path) -> list:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_words(path: Path, words: list):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(words, f, ensure_ascii=False, indent=2)


def _track_proof_edit(video: VideoFile, db: Session):
    """Increment edit count and set proof_status to in_progress."""
    video.proof_edit_count = (video.proof_edit_count or 0) + 1
    if video.proof_status != "in_progress":
        video.proof_status = "in_progress"
    db.commit()


def _check_approved_guard(video: VideoFile, force: bool = False):
    """Block edits to approved files unless force=True."""
    if video.proof_status == "approved" and not force:
        raise HTTPException(
            status_code=409,
            detail="File is approved. Pass force=true to edit anyway.",
        )


# ── Word CRUD endpoints ──────────────────────────────────────────

@router.patch("/{video_id}/words/{word_start}")
async def edit_word(
    video_id: int,
    word_start: float,
    body: dict,
    source: str = "raw",
    force: bool = False,
    db: Session = Depends(get_db),
):
    """Edit a word identified by its start timestamp. Body: {start?, end?, word?}"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    _check_approved_guard(video, force)

    path = _resolve_json_path(video, source, db)
    words = _load_words(path)

    # Find word by start timestamp (tolerance 0.005s)
    match = [i for i, w in enumerate(words) if abs(w.get("start", -1) - word_start) < 0.005]
    if not match:
        raise HTTPException(status_code=404, detail=f"No word found at start={word_start}")

    w = words[match[0]]
    if "start" in body:
        w["start"] = float(body["start"])
    if "end" in body:
        w["end"] = float(body["end"])
    if "word" in body:
        w["word"] = str(body["word"])

    words.sort(key=lambda x: x.get("start", 0))
    _save_words(path, words)
    if source == "ai":
        _track_proof_edit(video, db)

    return {"ok": True, "word": w, "total": len(words), "proof_status": video.proof_status or "not_started", "proof_edit_count": video.proof_edit_count or 0}


@router.patch("/{video_id}/speakers")
async def assign_speaker_range(
    video_id: int,
    body: dict,
    force: bool = False,
    db: Session = Depends(get_db),
):
    """Bulk-assign speaker to all words in a time range.
    Body: {start: float, end: float, speaker: string, source?: "ai"|"raw"}
    """
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    _check_approved_guard(video, force)

    for field in ("start", "end", "speaker"):
        if field not in body:
            raise HTTPException(status_code=400, detail=f"Missing required field: {field}")

    source = body.get("source", "ai")
    path = _resolve_json_path(video, source, db)
    words = _load_words(path)

    range_start = float(body["start"])
    range_end = float(body["end"])
    new_speaker = str(body["speaker"]).strip()
    if not new_speaker:
        raise HTTPException(status_code=400, detail="Speaker name cannot be empty")

    updated = 0
    for w in words:
        ws = w.get("start", -1)
        if ws >= range_start - 0.005 and ws <= range_end + 0.005:
            w["speaker"] = new_speaker
            updated += 1

    if updated > 0:
        _save_words(path, words)
        if source == "ai":
            _track_proof_edit(video, db)

    return {
        "ok": True,
        "updated_count": updated,
        "proof_status": video.proof_status or "not_started",
        "proof_edit_count": video.proof_edit_count or 0,
    }


@router.patch("/{video_id}/speakers/rename")
async def rename_speaker(
    video_id: int,
    body: dict,
    force: bool = False,
    db: Session = Depends(get_db),
):
    """Globally rename a speaker across all words.
    Body: {old_name: string, new_name: string, source?: "ai"|"raw"}
    """
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    _check_approved_guard(video, force)

    for field in ("old_name", "new_name"):
        if field not in body:
            raise HTTPException(status_code=400, detail=f"Missing required field: {field}")

    source = body.get("source", "ai")
    path = _resolve_json_path(video, source, db)
    words = _load_words(path)

    old_name = str(body["old_name"]).strip()
    new_name = str(body["new_name"]).strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="New speaker name cannot be empty")

    renamed = 0
    for w in words:
        if w.get("speaker", "") == old_name:
            w["speaker"] = new_name
            renamed += 1

    if renamed > 0:
        _save_words(path, words)
        if source == "ai":
            _track_proof_edit(video, db)

    return {
        "ok": True,
        "renamed_count": renamed,
        "proof_status": video.proof_status or "not_started",
        "proof_edit_count": video.proof_edit_count or 0,
    }

@router.post("/{video_id}/words")
async def add_word(
    video_id: int,
    body: dict,
    source: str = "raw",
    force: bool = False,
    db: Session = Depends(get_db),
):
    """Add a new word. Body: {start, end, word, speaker?}"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    _check_approved_guard(video, force)

    for field in ("start", "end", "word"):
        if field not in body:
            raise HTTPException(status_code=400, detail=f"Missing required field: {field}")

    path = _resolve_json_path(video, source, db)
    words = _load_words(path)

    new_word = {
        "word": str(body["word"]),
        "start": float(body["start"]),
        "end": float(body["end"]),
        "speaker": str(body.get("speaker", "S1")),
        "type": "word",
    }
    words.append(new_word)
    words.sort(key=lambda x: x.get("start", 0))
    _save_words(path, words)
    if source == "ai":
        _track_proof_edit(video, db)

    return {"ok": True, "word": new_word, "total": len(words), "proof_status": video.proof_status or "not_started", "proof_edit_count": video.proof_edit_count or 0}


@router.delete("/{video_id}/words/{word_start}")
async def delete_word(
    video_id: int,
    word_start: float,
    source: str = "raw",
    force: bool = False,
    db: Session = Depends(get_db),
):
    """Delete a word identified by its start timestamp."""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    _check_approved_guard(video, force)

    path = _resolve_json_path(video, source, db)
    words = _load_words(path)

    # Find word by start timestamp (tolerance 0.005s)
    match = [i for i, w in enumerate(words) if abs(w.get("start", -1) - word_start) < 0.005]
    if not match:
        raise HTTPException(status_code=404, detail=f"No word found at start={word_start}")

    removed = words.pop(match[0])
    _save_words(path, words)
    if source == "ai":
        _track_proof_edit(video, db)

    return {"ok": True, "removed": removed, "total": len(words), "proof_status": video.proof_status or "not_started", "proof_edit_count": video.proof_edit_count or 0}


@router.get("/{video_id}/vtt")
async def export_vtt(video_id: int, db: Session = Depends(get_db)):
    """Export VTT subtitles from AI-verified (or raw) transcript"""
    from app.services.vtt_generator import generate_vtt

    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if not video.transcription:
        raise HTTPException(status_code=400, detail="No transcription available. Process the video first.")

    # Prefer verified JSON, fall back to raw
    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    stem = Path(video.filename).stem
    verified_path = Path(project.folder_path) / "output" / f"{stem}_verified.json"

    if verified_path.exists():
        json_path = verified_path
    else:
        json_path = Path(video.transcription.json_path)

    if not json_path.exists():
        raise HTTPException(status_code=404, detail="Transcript JSON not found on disk")

    words = _load_words(json_path)
    vtt_content = generate_vtt(words)

    # Save VTT to output dir
    output_dir = Path(project.folder_path) / "output"
    output_dir.mkdir(exist_ok=True)
    vtt_path = output_dir / f"{stem}.vtt"
    vtt_path.write_text(vtt_content, encoding="utf-8")

    return Response(
        content=vtt_content,
        media_type="text/vtt",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(stem + '.vtt')}",
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        },
    )


@router.get("/{video_id}/minutes")
async def export_minutes(video_id: int, db: Session = Depends(get_db)):
    """Export Minutes(SRT) — speaker-blocked text with 30s time markers"""
    from app.services.minutes_generator import generate_minutes

    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if not video.transcription:
        raise HTTPException(status_code=400, detail="No transcription available. Process the video first.")

    # Prefer verified JSON, fall back to raw
    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    stem = Path(video.filename).stem
    verified_path = Path(project.folder_path) / "output" / f"{stem}_verified.json"

    if verified_path.exists():
        json_path = verified_path
    else:
        json_path = Path(project.folder_path) / "output" / f"{stem}_sonix.json"

    if not json_path.exists():
        raise HTTPException(status_code=404, detail="Transcript JSON not found on disk")

    words = _load_words(json_path)
    minutes_content = generate_minutes(words)

    # Save to output dir
    output_dir = Path(project.folder_path) / "output"
    output_dir.mkdir(exist_ok=True)
    minutes_path = output_dir / f"{stem}_minutes.txt"
    minutes_path.write_text(minutes_content, encoding="utf-8")

    return Response(
        content=minutes_content,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(stem + '_minutes.txt')}",
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        },
    )

# ── Dub JSON: background enrichment task ──────────────────────────

import logging as _logging
_dub_logger = _logging.getLogger(__name__)


def _run_enrich_task(video_id: int):
    """Background task: generate dub JSON + AI enrichment via Gemini."""
    from app.database import SessionLocal
    from app.services.dub_segmenter import DubSegmenter, SegmenterError

    db = SessionLocal()
    try:
        video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
        if not video:
            _dub_logger.error(f"Enrich task: video {video_id} not found")
            return

        project = db.query(Project).filter(Project.id == video.project_id).first()
        if not project or not video.transcription:
            _dub_logger.error(f"Enrich task: missing project or transcription for video {video_id}")
            video.enrich_status = "error"
            video.enrich_error = "Missing project or transcription"
            db.commit()
            return

        # Load transcript (prefer verified)
        stem = Path(video.filename).stem
        verified_path = Path(project.folder_path) / "output" / f"{stem}_verified.json"
        if verified_path.exists():
            json_path = verified_path
        else:
            json_path = Path(video.transcription.json_path)

        if not json_path.exists():
            video.enrich_status = "error"
            video.enrich_error = "Transcript JSON not found on disk"
            db.commit()
            return

        words = _load_words(json_path)
        language = video.language or "ru"

        # AI segmentation — single pass: phrase boundaries + emotion + is_on_camera
        from app.config import get_settings
        settings = get_settings()
        segmenter = DubSegmenter(api_key=settings.gemini_api_key)

        def on_status(status: str):
            vid = db.query(VideoFile).filter(VideoFile.id == video_id).first()
            if vid:
                vid.enrich_status = status
                db.commit()
                _dub_logger.info(f"Enrich status for video {video_id}: {status}")

        dub_data = segmenter.segment(
            words=words,
            project_folder=Path(project.folder_path),
            video_id=video.id,
            language=language,
            on_status=on_status,
            video_filename=video.relative_path,
        )
        _dub_logger.info(f"AI segmented {len(dub_data)} phrases for video {video_id}")

        # Save final enriched JSON
        output_dir = Path(project.folder_path) / "output"
        output_dir.mkdir(exist_ok=True)
        dub_path = output_dir / f"{stem}_dub.json"
        dub_path.write_text(
            json.dumps(dub_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        _dub_logger.info(f"Saved enriched dub JSON: {dub_path}")

        video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
        video.enrich_status = "done"
        video.enrich_error = None
        db.commit()

    except (SegmenterError, Exception) as e:
        _dub_logger.error(f"Enrichment failed for video {video_id}: {e}")
        try:
            video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
            if video:
                video.enrich_status = "error"
                video.enrich_error = str(e)[:500]
                db.commit()
        except Exception:
            pass
    finally:
        db.close()


@router.post("/{video_id}/enrich-dub")
async def start_enrich_dub(
    video_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Start dub enrichment background task (phrase grouping + AI emotion/camera)."""

    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if not video.transcription:
        raise HTTPException(status_code=400, detail="No transcription. Process video first.")

    if video.verify_status != "done":
        raise HTTPException(
            status_code=400,
            detail="Video must be verified first (verify_status = done)"
        )

    # Block double-submit
    es = video.enrich_status or ""
    if es.startswith("enriching") or es == "generating":
        raise HTTPException(status_code=400, detail="Enrichment already in progress")

    # Validate prompt file
    prompt_path = Path("prompts/enrich_dub.txt")
    if not prompt_path.exists():
        raise HTTPException(status_code=500, detail="Prompt file not found: prompts/enrich_dub.txt")

    video.enrich_status = "generating"
    video.enrich_error = None
    db.commit()

    background_tasks.add_task(_run_enrich_task, video_id)
    return {"message": "Enrichment started", "video_id": video_id}


@router.get("/{video_id}/enrich-status")
def get_enrich_status(video_id: int, db: Session = Depends(get_db)):
    """Get current dub enrichment status."""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    return {
        "enrich_status": video.enrich_status or "idle",
        "enrich_error": video.enrich_error,
    }


@router.get("/{video_id}/dub-json")
async def export_dubbing_json(video_id: int, db: Session = Depends(get_db)):
    """Download enriched dub JSON (must run enrich-dub first)."""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    stem = Path(video.filename).stem
    dub_path = Path(project.folder_path) / "output" / f"{stem}_dub.json"

    if not dub_path.exists():
        raise HTTPException(
            status_code=404,
            detail="Dub JSON not found. Start enrichment first via POST /enrich-dub."
        )

    dub_data = json.loads(dub_path.read_text(encoding="utf-8"))

    return JSONResponse(
        content=dub_data,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(stem + '_dub.json')}",
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        },
    )
