# Transcription Service — orchestrator for video processing
import json
import time
import logging
import subprocess
from pathlib import Path
from datetime import datetime
from sqlalchemy.orm import Session

from app.models import VideoFile, VideoStatus, TranscriptionResult
from app.models.project import Project
from app.services.sonix import SonixClient, SonixError
from app.database import SessionLocal
from app.config import get_settings

logger = logging.getLogger(__name__)

POLL_INTERVAL = 5  # seconds between status checks


def extract_audio(video_path: Path, output_path: Path) -> Path:
    """
    Extract audio from video file using FFmpeg.
    Converts to MP3 for smaller upload size.
    Audio bitrate capped at min(source_bitrate, 192k) to avoid upscaling.
    Returns path to the extracted MP3 file.
    """
    settings = get_settings()
    ffmpeg = settings.ffmpeg_path

    # Detect source audio bitrate — don't upscale low-bitrate audio
    source_kbps = _get_source_audio_bitrate(video_path)
    # For Sonix STT: 16kHz mono 64k is optimal — matches ASR input format
    # and keeps file size well under Sonix 100MB limit
    target_kbps = min(source_kbps, 64)
    logger.info(f"Audio bitrate: source={source_kbps}k, target={target_kbps}k")

    cmd = [
        ffmpeg,
        "-i", str(video_path),
        "-vn",              # no video
        "-ac", "1",         # mono (STT doesn't need stereo)
        "-acodec", "libmp3lame",
        "-ab", f"{target_kbps}k",
        "-ar", "16000",     # 16kHz — standard for speech recognition
        "-y",               # overwrite
        str(output_path)
    ]

    logger.info(f"Extracting audio: {video_path} -> {output_path}")

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=3600  # 1 hour timeout for very long files
    )

    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg audio extraction failed: {result.stderr[:500]}")

    if not output_path.exists():
        raise FileNotFoundError(f"FFmpeg did not produce output file: {output_path}")

    logger.info(f"Audio extracted: {output_path} ({output_path.stat().st_size / 1024 / 1024:.1f} MB)")
    return output_path


def _get_source_audio_bitrate(video_path: Path) -> int:
    """Get audio bitrate of source video in kbit/s using ffprobe. Fallback: 192."""
    settings = get_settings()
    ffprobe = settings.ffmpeg_path.replace("ffmpeg", "ffprobe")

    cmd = [
        ffprobe, "-v", "quiet",
        "-select_streams", "a:0",
        "-show_entries", "stream=bit_rate",
        "-of", "csv=p=0",
        str(video_path)
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if result.returncode == 0 and result.stdout.strip():
            bps = int(result.stdout.strip())
            return bps // 1000  # convert to kbit/s
    except Exception as e:
        logger.warning(f"Could not detect audio bitrate: {e}")

    return 192  # fallback


def process_video_task(video_id: int):
    """
    Background task: extract audio, upload to Sonix, poll for completion,
    download transcript, convert to standard format, save to disk.

    Uses its own DB session (runs in a background thread).
    """
    db = SessionLocal()
    try:
        _do_process(video_id, db)
    except Exception as e:
        logger.error(f"Processing failed for video {video_id}: {e}")
        # Try to update status to error
        try:
            video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
            if video:
                video.status = VideoStatus.ERROR.value
                video.error_message = str(e)[:1000]
                db.commit()
        except Exception:
            logger.error("Failed to update video status to error")
    finally:
        db.close()


def _do_process(video_id: int, db: Session):
    """Inner processing logic. Always starts fresh — no reuse of old Sonix data."""
    # 1. Load video and project
    video = db.query(VideoFile).filter(VideoFile.id == video_id).first()
    if not video:
        raise ValueError(f"Video {video_id} not found")

    project = db.query(Project).filter(Project.id == video.project_id).first()
    if not project:
        raise ValueError(f"Project {video.project_id} not found")

    # 2. Build full file path
    file_path = Path(project.folder_path) / video.relative_path
    if not file_path.exists():
        raise FileNotFoundError(f"Video file not found: {file_path}")

    logger.info(f"=== START processing video {video_id}: {file_path} ===")

    # 3. Clean slate: delete old transcription data
    old_tr = db.query(TranscriptionResult).filter(
        TranscriptionResult.video_file_id == video.id
    ).first()
    if old_tr:
        # Delete old JSON file from disk
        old_json = Path(old_tr.json_path) if old_tr.json_path else None
        if old_json and old_json.exists():
            old_json.unlink()
            logger.info(f"Deleted old transcription file: {old_json}")
        db.delete(old_tr)
        logger.info("Deleted old TranscriptionResult from DB")

    # Clear old Sonix reference
    video.sonix_media_id = None
    db.commit()

    # 4. Extract audio (MP4 -> MP3) if it's a video file
    upload_path = file_path
    audio_path = None

    video_extensions = {'.mp4', '.mkv', '.avi', '.mov', '.webm', '.flv', '.wmv'}
    if file_path.suffix.lower() in video_extensions:
        audio_dir = Path(project.folder_path) / "output"
        audio_dir.mkdir(exist_ok=True)
        audio_path = audio_dir / f"{file_path.stem}.mp3"
        extract_audio(file_path, audio_path)
        upload_path = audio_path
        logger.info(f"Audio extracted: {upload_path}")

    # 5. Upload to Sonix (always fresh, with timestamped name)
    client = SonixClient()
    timestamp = int(time.time())
    unique_name = f"{upload_path.stem}_{timestamp}{upload_path.suffix}"

    # Rename temporarily for upload to avoid Sonix duplicate detection
    temp_path = upload_path.parent / unique_name
    upload_path.rename(temp_path)
    try:
        media_id = client.upload_file(str(temp_path), language=video.language)
        logger.info(f"Uploaded to Sonix: media_id={media_id}, language={video.language}")
    finally:
        # Restore original name
        temp_path.rename(upload_path)

    video.sonix_media_id = media_id
    db.commit()

    # 6. Poll for completion
    logger.info(f"Polling transcription status (media_id={media_id})...")
    poll_count = 0
    max_polls = 1440  # 2 hours max (5s * 1440)
    while poll_count < max_polls:
        status = client.check_status(media_id)
        logger.info(f"Poll #{poll_count}: status={status}")

        if status == 'completed':
            logger.info("Transcription completed!")
            break
        elif status == 'failed':
            raise SonixError("Transcription failed on Sonix side")
        else:
            poll_count += 1
            time.sleep(POLL_INTERVAL)
    else:
        raise SonixError(f"Transcription timed out after {max_polls * POLL_INTERVAL}s")

    # 7. Download raw transcript
    logger.info(f"Downloading transcript for media_id={media_id}...")
    raw_json = client.get_transcript(media_id)
    logger.info(f"Transcript downloaded, keys: {list(raw_json.keys()) if isinstance(raw_json, dict) else type(raw_json)}")

    # 8. Convert to standard format
    standard_data = SonixClient.convert_to_standard(raw_json)
    logger.info(f"Converted to standard format: {len(standard_data)} words")

    # 9. Save to disk
    output_dir = Path(project.folder_path) / "output"
    output_dir.mkdir(exist_ok=True)

    stem = Path(video.filename).stem
    json_filename = f"{stem}_sonix.json"
    json_path = output_dir / json_filename

    with open(json_path, 'w', encoding='utf-8') as f:
        json.dump(standard_data, f, ensure_ascii=False, indent=2)

    logger.info(f"Transcript saved to: {json_path}")

    # 10. Create TranscriptionResult in DB
    transcription = TranscriptionResult(
        video_file_id=video.id,
        json_path=str(json_path),
        provider="sonix"
    )
    db.add(transcription)

    # 11. Update video status
    video.status = VideoStatus.DONE.value
    video.processed_at = datetime.utcnow()
    video.error_message = None
    db.commit()

    logger.info(f"=== DONE processing video {video_id} ===")

