# Videos API Router
from fastapi import APIRouter, Depends, HTTPException, Query, BackgroundTasks, Request
from fastapi.responses import StreamingResponse, JSONResponse
from sqlalchemy.orm import Session
from typing import List, Optional
from pathlib import Path
import subprocess, struct, json, logging

logger = logging.getLogger(__name__)

from app.database import get_db
from app.models import Project, VideoFile, VideoStatus, TranscriptionResult
from app.schemas import (
    VideoFileResponse, VideoStatusEnum, ProcessRequest,
    ProcessStatus, UpdateLanguageRequest,
    UpdateScenarioRequest, VerifyResponse,
)
from app.services.transcription import process_video_task
from app.config import get_settings

router = APIRouter()


@router.get("/project/{project_id}", response_model=List[VideoFileResponse])
def list_videos(
    project_id: int,
    status: Optional[VideoStatusEnum] = Query(None),
    db: Session = Depends(get_db)
):
    """Get all videos for a project with optional status filter"""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    query = db.query(VideoFile).filter(VideoFile.project_id == project_id)

    if status:
        query = query.filter(VideoFile.status == status.value)

    videos = query.order_by(VideoFile.discovered_at.desc()).all()

    result = []
    for video in videos:
        result.append(VideoFileResponse(
            id=video.id,
            project_id=video.project_id,
            filename=video.filename,
            relative_path=video.relative_path,
            status=VideoStatusEnum(video.status),
            language=video.language,
            discovered_at=video.discovered_at,
            processed_at=video.processed_at,
            error_message=video.error_message,
            has_transcription=video.transcription is not None,
            file_size=video.file_size,
            duration=video.duration,
            codec=video.codec,
            width=video.width,
            height=video.height,
            scenario_path=video.scenario_path,
            verify_status=video.verify_status or "idle",
            verify_error=video.verify_error,
            proof_status=video.proof_status or "not_started",
            proof_edit_count=video.proof_edit_count or 0,
            enrich_status=video.enrich_status or "idle",
            enrich_error=video.enrich_error,
        ))

    return result


@router.get("/{video_id}", response_model=VideoFileResponse)
def get_video(video_id: int, db: Session = Depends(get_db)):
    """Get video by ID"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    return VideoFileResponse(
        id=video.id,
        project_id=video.project_id,
        filename=video.filename,
        relative_path=video.relative_path,
        status=VideoStatusEnum(video.status),
        language=video.language,
        discovered_at=video.discovered_at,
        processed_at=video.processed_at,
        error_message=video.error_message,
        has_transcription=video.transcription is not None,
        file_size=video.file_size,
        duration=video.duration,
        codec=video.codec,
        width=video.width,
        height=video.height,
        scenario_path=video.scenario_path,
        verify_status=video.verify_status or "idle",
        verify_error=video.verify_error,
        proof_status=video.proof_status or "not_started",
        proof_edit_count=video.proof_edit_count or 0,
        enrich_status=video.enrich_status or "idle",
        enrich_error=video.enrich_error,
    )


@router.get("/{video_id}/status", response_model=ProcessStatus)
def get_video_status(video_id: int, db: Session = Depends(get_db)):
    """Get processing status for a video"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    return ProcessStatus(
        status=VideoStatusEnum(video.status),
        error_message=video.error_message
    )


@router.post("/{video_id}/process", response_model=ProcessStatus)
async def process_video(
    video_id: int,
    data: ProcessRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db)
):
    """Start processing a video (transcription via Sonix)"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if video.status == VideoStatus.PROCESSING.value:
        raise HTTPException(status_code=400, detail="Video is already being processed")

    # Update status to processing
    video.status = VideoStatus.PROCESSING.value
    video.language = data.language
    video.error_message = None
    db.commit()

    # Launch background transcription task
    background_tasks.add_task(process_video_task, video_id)

    return ProcessStatus(
        status=VideoStatusEnum.processing,
        progress=0
    )


@router.patch("/{video_id}/language")
def update_language(
    video_id: int,
    data: UpdateLanguageRequest,
    db: Session = Depends(get_db)
):
    """Update video language"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    video.language = data.language
    db.commit()

    return {"message": "Language updated", "language": data.language}


@router.post("/{video_id}/reset")
def reset_video(video_id: int, db: Session = Depends(get_db)):
    """Reset video status back to 'new' so it can be re-processed"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if video.proof_status == "approved":
        raise HTTPException(status_code=400, detail="Cannot reset: file is proofed and final")

    video.status = VideoStatus.NEW.value
    video.error_message = None
    video.processed_at = None
    video.sonix_media_id = None
    db.commit()

    return {"message": "Video reset to new", "id": video_id}


@router.get("/{video_id}/stream")
def stream_video(video_id: int, request: Request, db: Session = Depends(get_db)):
    """Stream video file with Range support for seeking"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    file_path = Path(project.folder_path) / video.relative_path
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Video file not found on disk")

    file_size = file_path.stat().st_size
    content_type = "video/mp4"

    # Parse Range header
    range_header = request.headers.get("range")
    if range_header:
        # "bytes=0-" or "bytes=1000-2000"
        byte_range = range_header.replace("bytes=", "").split("-")
        start = int(byte_range[0])
        end = int(byte_range[1]) if byte_range[1] else file_size - 1
        chunk_size = end - start + 1

        def iter_file():
            with open(file_path, "rb") as f:
                f.seek(start)
                remaining = chunk_size
                while remaining > 0:
                    read_size = min(1024 * 1024, remaining)  # 1MB chunks
                    data = f.read(read_size)
                    if not data:
                        break
                    remaining -= len(data)
                    yield data

        return StreamingResponse(
            iter_file(),
            status_code=206,
            headers={
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(chunk_size),
                "Content-Type": content_type,
            },
        )
    else:
        def iter_full():
            with open(file_path, "rb") as f:
                while chunk := f.read(1024 * 1024):
                    yield chunk

        return StreamingResponse(
            iter_full(),
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(file_size),
                "Content-Type": content_type,
            },
        )


@router.get("/{video_id}/waveform")
def get_waveform(video_id: int, db: Session = Depends(get_db)):
    """Generate audio waveform peak data for visualization"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    file_path = Path(project.folder_path) / video.relative_path
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Video file not found on disk")

    # Check cache
    cache_dir = Path(project.folder_path) / "output"
    cache_dir.mkdir(exist_ok=True)
    cache_file = cache_dir / f"{Path(video.filename).stem}_waveform.json"

    if cache_file.exists():
        with open(cache_file, 'r') as f:
            return JSONResponse(content=json.load(f))

    settings = get_settings()
    ffmpeg = settings.ffmpeg_path
    ffprobe = str(Path(ffmpeg).parent / "ffprobe.exe")

    # Get duration via ffprobe
    try:
        dur_result = subprocess.run(
            [ffprobe, "-v", "quiet", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(file_path)],
            capture_output=True, text=True, timeout=15
        )
        duration = float(dur_result.stdout.strip())
    except Exception:
        raise HTTPException(status_code=500, detail="Could not determine video duration")

    # Extract raw audio via ffmpeg: mono, 8kHz, 16-bit signed PCM
    try:
        result = subprocess.run(
            [ffmpeg, "-i", str(file_path), "-vn", "-ac", "1",
             "-ar", "8000", "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"],
            capture_output=True, timeout=120
        )
        raw_data = result.stdout
    except Exception:
        raise HTTPException(status_code=500, detail="FFmpeg waveform extraction failed")

    if not raw_data:
        raise HTTPException(status_code=500, detail="No audio data extracted")

    # Parse raw 16-bit samples
    num_samples = len(raw_data) // 2
    samples = struct.unpack(f'<{num_samples}h', raw_data)

    # Compute peaks: 100 per second for 10ms precision
    num_bins = max(100, int(duration * 100))
    num_bins = min(num_bins, num_samples)
    bin_size = max(1, num_samples // num_bins)
    peaks = []
    for i in range(0, num_samples, bin_size):
        chunk = samples[i:i + bin_size]
        if chunk:
            mn = min(chunk) / 32768.0
            mx = max(chunk) / 32768.0
            peaks.append([round(mn, 4), round(mx, 4)])

    result_data = {
        "peaks": peaks,
        "duration": round(duration, 3),
        "count": len(peaks)
    }

    # Cache to disk
    with open(cache_file, 'w') as f:
        json.dump(result_data, f)

    return JSONResponse(content=result_data)


@router.patch("/{video_id}/scenario")
def update_scenario(
    video_id: int,
    data: UpdateScenarioRequest,
    db: Session = Depends(get_db)
):
    """Set or clear scenario file path for a video"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if data.scenario_path is not None:
        scenario = Path(data.scenario_path)
        if not scenario.exists():
            raise HTTPException(
                status_code=400,
                detail=f"Scenario file not found: {data.scenario_path}"
            )
        if scenario.suffix.lower() != ".txt":
            raise HTTPException(
                status_code=400,
                detail=f"Only .txt scenario files supported, got: {scenario.suffix}"
            )

    video.scenario_path = data.scenario_path
    db.commit()

    return {
        "message": "Scenario updated" if data.scenario_path else "Scenario cleared",
        "scenario_path": data.scenario_path
    }


def _get_video_duration(file_path: Path) -> float:
    """Get video duration in seconds via ffprobe."""
    settings = get_settings()
    ffprobe = str(Path(settings.ffmpeg_path).parent / "ffprobe.exe")
    try:
        result = subprocess.run(
            [ffprobe, "-v", "quiet", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(file_path)],
            capture_output=True, text=True, timeout=15
        )
        return float(result.stdout.strip())
    except Exception:
        raise HTTPException(
            status_code=500, detail="Could not determine video duration"
        )


def _run_verify_task(video_id: int, force: bool = False):
    """Background task: verify subtitles via Gemini AI.
    Automatically detects long videos and uses segmented verification."""
    from app.database import SessionLocal
    from app.services.gemini_verifier import GeminiVerifier, VerifierError

    db = SessionLocal()
    try:
        video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
        if not video:
            logger.error(f"Verify task: video {video_id} not found")
            return

        project = db.query(Project).filter(Project.id == video.project_id).first()
        if not project or not video.transcription:
            logger.error(f"Verify task: missing project or transcription for video {video_id}")
            video.verify_status = "error"
            video.verify_error = "Missing project or transcription"
            db.commit()
            return

        settings = get_settings()
        verifier = GeminiVerifier(api_key=settings.gemini_api_key)

        video_path = Path(project.folder_path) / video.relative_path
        stem = Path(video.filename).stem
        # Always use the original Sonix JSON, not json_path
        # (json_path gets overwritten to verified after first verify)
        raw_json_path = Path(project.folder_path) / "output" / f"{stem}_sonix.json"
        prompt_path = Path("prompts/verify_wordline.txt")
        output_path = Path(project.folder_path) / "output" / f"{stem}_verified.json"

        # Get video duration from DB or ffprobe
        duration = video.duration
        if not duration:
            duration = _get_video_duration(video_path)

        # Status callback: update verify_status in DB at each stage
        def on_status(status: str):
            vid = db.query(VideoFile).filter(VideoFile.id == video_id).first()
            if vid:
                vid.verify_status = status
                db.commit()
                logger.info(f"Verify status for video {video_id}: {status}")

        # Route to segmented or single verification based on duration
        is_long = duration > GeminiVerifier.MAX_DURATION_SEC
        if is_long:
            logger.info(f"Video {video_id} is long ({duration:.0f}s), using segmented verification")
            result = verifier.verify_long(
                video_path=video_path,
                raw_json_path=raw_json_path,
                prompt_path=prompt_path,
                output_path=output_path,
                total_duration=duration,
                project_folder=Path(project.folder_path),
                video_id=video.id,
                scenario_path=video.scenario_path,
                on_status=on_status,
                force=force,
            )
        else:
            # Re-encode short video for Gemini (720p, 1200kbit, audio capped)
            # Same pipeline as split — but with 0 split points = 1 segment
            from app.services.video_splitter import split_video
            reencode_dir = Path(project.folder_path) / "segments" / f"{video.id}_reencode"
            logger.info(f"Re-encoding short video {video_id} ({duration:.0f}s) for Gemini upload")
            # Re-encode if not already cached
            reencoded_path = reencode_dir / "seg_000.mp4"
            if reencoded_path.exists():
                logger.info(f"Reusing cached re-encode: {reencoded_path}")
            else:
                on_status("encoding")
                segments = split_video(video_path, reencode_dir, duration, split_points=[])
                reencoded_path = reencode_dir / segments[0].file

            result = verifier.verify(
                video_path=reencoded_path,
                raw_json_path=raw_json_path,
                prompt_path=prompt_path,
                output_path=output_path,
                scenario_path=video.scenario_path,
                on_status=on_status,
            )

        # Update transcription record and mark done
        video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
        video.transcription.json_path = result["json_path"]
        video.transcription.provider = "verified"
        video.verify_status = "done"
        video.verify_error = None
        video.error_message = None
        db.commit()

        logger.info(
            f"Verification complete for video {video_id}: "
            f"{result['changes_count']} changes"
        )
    except (VerifierError, Exception) as e:
        logger.error(f"Verification failed for video {video_id}: {e}")
        try:
            video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
            if video:
                video.verify_status = "error"
                video.verify_error = str(e)[:500]
                video.error_message = None  # don't pollute main error
                db.commit()
        except Exception:
            pass
    finally:
        db.close()


@router.get("/{video_id}/verify-status")
def get_verify_status(video_id: int, db: Session = Depends(get_db)):
    """Get current AI verification status for a video"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    return {
        "verify_status": video.verify_status or "idle",
        "verify_error": video.verify_error,
        "proof_status": video.proof_status or "not_started",
        "proof_edit_count": video.proof_edit_count or 0,
    }


@router.post("/{video_id}/approve-proof")
def approve_proof(video_id: int, db: Session = Depends(get_db)):
    """Mark manual proofing as approved"""
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    video.proof_status = "approved"
    db.commit()
    return {
        "ok": True,
        "proof_status": "approved",
        "proof_edit_count": video.proof_edit_count or 0,
    }


@router.post("/{video_id}/verify")
def verify_video(
    video_id: int,
    background_tasks: BackgroundTasks,
    force: bool = False,
    db: Session = Depends(get_db),
):
    """Start AI verification of subtitles via Gemini"""
    from app.services.gemini_verifier import GeminiVerifier

    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if video.proof_status == "approved":
        raise HTTPException(status_code=400, detail="Cannot re-verify: file is proofed and final")

    if not video.transcription:
        raise HTTPException(
            status_code=400,
            detail="No transcription found. Process video first."
        )

    # Resolve video file path
    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    file_path = Path(project.folder_path) / video.relative_path
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Video file not found on disk")

    # Check file size (max 2 GB)
    file_size = file_path.stat().st_size
    if file_size > GeminiVerifier.MAX_FILE_SIZE:
        size_gb = round(file_size / (1024**3), 2)
        raise HTTPException(
            status_code=400,
            detail=f"Video too large ({size_gb} GB). Max 2 GB."
        )

    # Duration is checked in background task to route short/long flows

    # Validate scenario if set
    if video.scenario_path:
        scenario = Path(video.scenario_path)
        if not scenario.exists():
            raise HTTPException(
                status_code=400,
                detail=f"Scenario file not found: {video.scenario_path}"
            )
        if scenario.suffix.lower() != ".txt":
            raise HTTPException(
                status_code=400,
                detail=f"Only .txt scenario files supported, got: {scenario.suffix}"
            )

    # Validate prompt file
    prompt_path = Path("prompts/verify_wordline.txt")
    if not prompt_path.exists():
        raise HTTPException(
            status_code=500,
            detail="Prompt file not found: prompts/verify_wordline.txt. Create or restore it."
        )
    prompt_text = prompt_path.read_text(encoding="utf-8").strip()
    if not prompt_text:
        raise HTTPException(
            status_code=500, detail="Prompt file is empty"
        )
    if "{wordlist}" not in prompt_text:
        raise HTTPException(
            status_code=500,
            detail="Prompt file must contain {wordlist} placeholder"
        )

    # Block double-submit (including segmented statuses)
    in_progress_statuses = ("uploading", "waiting", "verifying", "splitting", "merging", "encoding")
    vs = video.verify_status or ""
    is_in_progress = vs in in_progress_statuses or vs.startswith("verifying ")
    if is_in_progress:
        raise HTTPException(
            status_code=400,
            detail="Verification is already in progress for this video"
        )

    # Set initial status & reset proof tracking
    video.verify_status = "uploading"
    video.verify_error = None
    video.error_message = None  # clear old error from previous failed attempt
    video.proof_status = "not_started"
    video.proof_edit_count = 0
    db.commit()

    # Launch background task
    background_tasks.add_task(_run_verify_task, video_id, force)

    return {"message": "Verification started", "video_id": video_id}


def _parse_time(value: str) -> float:
    """Parse a time string to seconds. Accepts MM:SS, HH:MM:SS, or raw seconds."""
    value = value.strip()
    # Raw seconds (e.g. "1500" or "1500.5")
    if ":" not in value:
        return float(value)
    parts = value.split(":")
    if len(parts) == 2:
        # MM:SS
        return int(parts[0]) * 60 + float(parts[1])
    elif len(parts) == 3:
        # HH:MM:SS
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    raise ValueError(f"Invalid time format: {value}")


@router.post("/{video_id}/reverify-range")
def reverify_range(
    video_id: int,
    body: dict,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Re-verify specific time ranges of a segmented video.

    Body: { "ranges": ["25:00-25:30", "41:00-42:15"] }
    Accepts MM:SS, HH:MM:SS, or raw seconds for range boundaries.
    """
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if video.proof_status == "approved":
        raise HTTPException(status_code=400, detail="Cannot re-verify: file is proofed and final")

    if video.verify_status != "done":
        raise HTTPException(
            status_code=400,
            detail="Video must have completed verification first (verify_status = done)"
        )

    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Parse ranges
    raw_ranges = body.get("ranges", [])
    if not raw_ranges or not isinstance(raw_ranges, list):
        raise HTTPException(status_code=400, detail="Body must contain 'ranges' array, e.g. [\"25:00-25:30\"]")

    parsed_ranges = []
    for r in raw_ranges:
        if "-" not in str(r):
            raise HTTPException(status_code=400, detail=f"Invalid range format: '{r}'. Use 'FROM-TO', e.g. '25:00-25:30'")
        parts = str(r).split("-", 1)
        try:
            from_sec = _parse_time(parts[0])
            to_sec = _parse_time(parts[1])
        except (ValueError, IndexError) as e:
            raise HTTPException(status_code=400, detail=f"Cannot parse range '{r}': {e}")
        if from_sec >= to_sec:
            raise HTTPException(status_code=400, detail=f"Invalid range '{r}': start must be before end")
        parsed_ranges.append((from_sec, to_sec))

    # Load segments.json
    segments_dir = Path(project.folder_path) / "segments" / str(video_id)
    meta_path = segments_dir / "segments.json"
    if not meta_path.exists():
        raise HTTPException(status_code=400, detail="No segments found for this video. Only segmented (long) videos support range re-verify.")

    with open(meta_path, "r", encoding="utf-8") as f:
        seg_data = json.load(f)

    # Find overlapping segments
    reset_indices = set()
    for s in seg_data["segments"]:
        seg_start = s["start"]
        seg_end = s["end"]
        for from_sec, to_sec in parsed_ranges:
            # Overlap check: segment overlaps range if seg_start < to AND seg_end > from
            if seg_start < to_sec and seg_end > from_sec:
                reset_indices.add(s["index"])

    if not reset_indices:
        raise HTTPException(
            status_code=400,
            detail=f"No segments overlap with the given ranges. Video has segments from 0s to {seg_data['segments'][-1]['end']:.0f}s"
        )

    # Reset verified flags and delete verified JSONs
    for s in seg_data["segments"]:
        if s["index"] in reset_indices:
            s["verified"] = False
            vj = segments_dir / f"seg_{s['index']:03d}_verified.json"
            if vj.exists():
                vj.unlink()

    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(seg_data, f, indent=2)

    logger.info(f"Reverify-range video {video_id}: reset segments {sorted(reset_indices)} for ranges {raw_ranges}")

    # Set status and launch background verify
    video.verify_status = "uploading"
    video.verify_error = None
    db.commit()

    background_tasks.add_task(_run_verify_task, video_id)

    return {
        "message": "Re-verification started",
        "video_id": video_id,
        "reset_segments": sorted(reset_indices),
        "total_segments": len(seg_data["segments"]),
    }

