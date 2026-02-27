# Video Splitter — segment long videos at natural speech pauses
#
# Split logic:
#   - Start from MAX_SEGMENT_SEC mark, scan backward to MIN_SPLIT_SEC mark
#   - Find the first pause >3 seconds
#   - Cut at the midpoint of that pause
#   - Error if no suitable pause found
#
# FFmpeg re-encodes to 720p/1200kbit for Gemini upload efficiency
# Segments persisted in {project_folder}/segments/{video_id}/
# Cache: segments reused until RAW transcript changes (mtime check)

import json
import subprocess
import logging
import os
from pathlib import Path
from dataclasses import dataclass, asdict
from typing import List, Optional

from app.config import get_settings

logger = logging.getLogger(__name__)

# Splitter thresholds (configurable via .env: MAX_SEGMENT_SEC, MIN_SPLIT_SEC)
_settings = get_settings()
MAX_SEGMENT_SEC = _settings.max_segment_sec   # default 420 (7 min)
MIN_SPLIT_SEC = _settings.min_split_sec       # default 240 (4 min)
MIN_PAUSE_SEC = 3.0        # minimum pause duration to consider
VIDEO_BITRATE = "1200k"    # video bitrate for segments
AUDIO_BITRATE_MAX = 192    # max audio bitrate in kbit/s
VIDEO_SCALE = "scale=-2:720"  # scale to 720p


@dataclass
class Segment:
    """Represents a video segment with time boundaries."""
    index: int
    file: str          # filename only (e.g., "seg_000.mp4")
    start: float       # absolute start in original video (seconds)
    end: float         # absolute end in original video (seconds)
    verified: bool = False


def find_split_points(words: list,
                      total_duration: float,
                      force: bool = False) -> List[float]:
    """
    Find split points by scanning backward from the 10-minute mark
    toward the 7-minute mark, looking for pauses >3 seconds.

    Normal mode: raises RuntimeError if no pause ≥3s found.
    Force mode:  cascade 3s → 1s → max available pause.

    Returns list of absolute split times.
    """
    if total_duration <= MAX_SEGMENT_SEC:
        return []

    # Pre-compute all inter-word gaps (≥0.3s) with midpoints
    all_gaps = []
    for i in range(len(words) - 1):
        gap_start = words[i].get("end", 0)
        gap_end = words[i + 1].get("start", 0)
        gap_duration = gap_end - gap_start
        if gap_duration >= 0.3:
            midpoint = (gap_start + gap_end) / 2.0
            all_gaps.append({"time": midpoint, "duration": gap_duration})

    split_points = []
    segment_start = 0.0

    while True:
        remaining = total_duration - segment_start
        if remaining <= MAX_SEGMENT_SEC:
            break  # remaining portion fits in one segment

        window_end = segment_start + MAX_SEGMENT_SEC
        window_start = segment_start + MIN_SPLIT_SEC

        def _find_in_window(min_dur):
            """Find gaps ≥ min_dur in window, sorted by time descending."""
            hits = [
                g for g in all_gaps
                if g["duration"] >= min_dur
                and g["time"] >= window_start and g["time"] <= window_end
            ]
            hits.sort(key=lambda g: g["time"], reverse=True)
            return hits

        # Step 1: Try ≥ 3s pauses
        candidates = _find_in_window(MIN_PAUSE_SEC)

        if not candidates and force:
            # Step 2 (force): Try ≥ 1s pauses
            candidates = _find_in_window(1.0)
            if candidates:
                logger.warning(
                    f"Force mode: no pause ≥{MIN_PAUSE_SEC}s, using ≥1s pause "
                    f"({candidates[0]['duration']:.2f}s at {candidates[0]['time']:.1f}s)"
                )

        if not candidates and force:
            # Step 3 (force): Take max available gap
            all_in_window = _find_in_window(0.3)
            if all_in_window:
                all_in_window.sort(key=lambda g: g["duration"], reverse=True)
                candidates = [all_in_window[0]]
                logger.warning(
                    f"Force mode: using max gap in window "
                    f"({candidates[0]['duration']:.2f}s at {candidates[0]['time']:.1f}s)"
                )

        if not candidates:
            raise RuntimeError(
                f"No pause >{MIN_PAUSE_SEC}s found between "
                f"{window_start:.0f}s and {window_end:.0f}s. "
                f"Cannot safely split this video."
            )

        # Take the first candidate (closest to 4-min mark)
        best = candidates[0]
        split_time = best["time"]
        logger.info(
            f"Split point at {split_time:.1f}s "
            f"(pause {best['duration']:.2f}s, "
            f"window {window_start:.0f}-{window_end:.0f}s)"
        )

        split_points.append(split_time)
        segment_start = split_time

    return split_points


def _get_audio_bitrate(video_path: Path) -> int:
    """Get audio bitrate of source video in kbit/s using ffprobe."""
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

    return AUDIO_BITRATE_MAX  # fallback to max


def _get_video_height(video_path: Path) -> int:
    """Get video height in pixels using ffprobe. Returns 0 on failure."""
    settings = get_settings()
    ffprobe = settings.ffmpeg_path.replace("ffmpeg", "ffprobe")

    cmd = [
        ffprobe, "-v", "quiet",
        "-select_streams", "v:0",
        "-show_entries", "stream=height",
        "-of", "csv=p=0",
        str(video_path)
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if result.returncode == 0 and result.stdout.strip():
            return int(result.stdout.strip())
    except Exception as e:
        logger.warning(f"Could not detect video height: {e}")

    return 0  # fallback — will apply scale as before


def split_video(video_path: Path,
                output_dir: Path,
                total_duration: float,
                split_points: List[float]) -> List[Segment]:
    """
    Split a video at given split points using FFmpeg with re-encoding.
    720p, 1200kbit video, audio capped at 192k or original.
    """
    settings = get_settings()
    ffmpeg = settings.ffmpeg_path

    output_dir.mkdir(parents=True, exist_ok=True)

    # Determine audio bitrate: min(192k, original)
    source_audio_kbps = _get_audio_bitrate(video_path)
    audio_bitrate = f"{min(source_audio_kbps, AUDIO_BITRATE_MAX)}k"
    logger.info(f"Audio bitrate: source={source_audio_kbps}k, using={audio_bitrate}")

    # Determine scale filter: skip if source is already <= 720p
    source_height = _get_video_height(video_path)
    if source_height > 0 and source_height <= 720:
        scale_filter = None
        logger.info(f"Source is {source_height}p (≤720p) — skipping downscale")
    else:
        scale_filter = VIDEO_SCALE
        logger.info(f"Source is {source_height}p — downscaling to 720p")

    # Build segment boundaries
    boundaries = [0.0] + split_points + [total_duration]
    segments = []

    for i in range(len(boundaries) - 1):
        start = boundaries[i]
        end = boundaries[i + 1]
        duration = end - start
        filename = f"seg_{i:03d}.mp4"
        out_path = output_dir / filename

        cmd = [
            ffmpeg, "-y",
            "-ss", f"{start:.3f}",
            "-i", str(video_path),
            "-t", f"{duration:.3f}",
        ]
        if scale_filter:
            cmd += ["-vf", scale_filter]
        cmd += [
            "-c:v", "libx264",
            "-b:v", VIDEO_BITRATE,
            "-c:a", "aac",
            "-b:a", audio_bitrate,
            "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart",
            str(out_path),
        ]

        logger.info(
            f"Encoding segment {i}: {start:.1f}s - {end:.1f}s "
            f"({duration:.0f}s) -> {filename}"
        )
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)

        if result.returncode != 0:
            raise RuntimeError(
                f"FFmpeg encoding failed for segment {i}: "
                f"{result.stderr[-500:]}"
            )

        if not out_path.exists():
            raise FileNotFoundError(
                f"FFmpeg did not produce segment file: {out_path}"
            )

        seg_size_mb = out_path.stat().st_size / (1024 * 1024)
        logger.info(f"Segment {i} encoded: {seg_size_mb:.1f} MB")

        segments.append(Segment(
            index=i, file=filename,
            start=start, end=end, verified=False
        ))

    logger.info(f"Split complete: {len(segments)} segments")
    return segments


AUDIO_EXTRACT_BITRATE = "128k"


def extract_segment_audio(seg_path: Path) -> Path:
    """
    Extract audio from a video segment for Gemini upload.
    Produces seg_NNN.m4a alongside seg_NNN.mp4.
    Cached: skips if .m4a already exists and is newer than .mp4.
    """
    settings = get_settings()
    ffmpeg = settings.ffmpeg_path

    audio_path = seg_path.with_suffix(".m4a")

    # Skip if cached
    if audio_path.exists() and audio_path.stat().st_mtime >= seg_path.stat().st_mtime:
        logger.info(f"Audio cached: {audio_path.name}")
        return audio_path

    cmd = [
        ffmpeg, "-y",
        "-i", str(seg_path),
        "-vn",
        "-c:a", "aac",
        "-b:a", AUDIO_EXTRACT_BITRATE,
        str(audio_path),
    ]

    logger.info(f"Extracting audio: {seg_path.name} -> {audio_path.name}")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

    if not audio_path.exists():
        raise RuntimeError(
            f"FFmpeg did not produce audio file: {audio_path}\n"
            f"stderr: {result.stderr[-500:]}"
        )

    size_kb = audio_path.stat().st_size / 1024
    logger.info(f"Audio extracted: {audio_path.name} ({size_kb:.0f} KB)")
    return audio_path



def split_subtitles(words: list, start: float, end: float) -> list:
    """
    Extract words within [start, end) and adjust timestamps
    relative to segment start. Clean cut — no overlap.
    """
    segment_words = []
    for w in words:
        w_start = w.get("start", 0)
        w_end = w.get("end", 0)
        midpoint = (w_start + w_end) / 2.0

        if midpoint >= start and midpoint < end:
            adjusted = dict(w)
            adjusted["start"] = round(max(0, w_start - start), 6)
            adjusted["end"] = round(max(0, w_end - start), 6)
            segment_words.append(adjusted)

    return segment_words


def merge_results(segment_results: List[dict]) -> list:
    """
    Merge verified word arrays from all segments.
    Re-adjusts timestamps from segment-relative to absolute.
    Simple concatenation since cuts are at pauses (no overlap).
    """
    merged = []
    for seg_result in segment_results:
        words = seg_result["words"]
        offset = seg_result["start"]

        for w in words:
            adjusted = dict(w)
            adjusted["start"] = round(w.get("start", 0) + offset, 6)
            adjusted["end"] = round(w.get("end", 0) + offset, 6)
            merged.append(adjusted)

    merged.sort(key=lambda w: (w.get("start", 0), w.get("end", 0)))
    return merged


# ============================================================
# segments.json — persistence & cache
# ============================================================

def save_segments_meta(segments_dir: Path,
                       video_id: int,
                       raw_path: str,
                       raw_mtime: float,
                       segments: List[Segment]):
    """Save segment metadata to segments.json."""
    meta = {
        "video_id": video_id,
        "source_raw_path": raw_path,
        "source_raw_mtime": raw_mtime,
        "segments": [asdict(s) for s in segments],
    }
    meta_path = segments_dir / "segments.json"
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    logger.info(f"Saved segments metadata: {meta_path}")


def load_segments_meta(segments_dir: Path) -> Optional[dict]:
    """Load segments.json if it exists, else None."""
    meta_path = segments_dir / "segments.json"
    if not meta_path.exists():
        return None
    with open(meta_path, "r", encoding="utf-8") as f:
        return json.load(f)


def should_resplit(segments_dir: Path,
                   raw_json_path: Path,
                   video_id: int) -> bool:
    """
    Check if segments need to be regenerated.
    Returns True if resplit is needed.
    """
    meta = load_segments_meta(segments_dir)
    if meta is None:
        logger.info("No segments.json found — need to split")
        return True

    if meta.get("video_id") != video_id:
        logger.info("Video ID mismatch — need to resplit")
        return True

    current_mtime = os.path.getmtime(raw_json_path)
    cached_mtime = meta.get("source_raw_mtime", 0)

    if abs(current_mtime - cached_mtime) > 0.01:
        logger.info(
            f"RAW transcript changed: cached={cached_mtime}, "
            f"current={current_mtime} — need to resplit"
        )
        return True

    # Check that all segment files still exist
    for seg_meta in meta.get("segments", []):
        seg_path = segments_dir / seg_meta["file"]
        if not seg_path.exists():
            logger.info(f"Segment file missing: {seg_path} — need to resplit")
            return True

    logger.info("Segments cache is valid — reusing")
    return False


def load_cached_segments(segments_dir: Path) -> List[Segment]:
    """Load segments from cached segments.json."""
    meta = load_segments_meta(segments_dir)
    if meta is None:
        return []
    return [
        Segment(
            index=s["index"],
            file=s["file"],
            start=s["start"],
            end=s["end"],
            verified=s.get("verified", False),
        )
        for s in meta["segments"]
    ]


def mark_segment_verified(segments_dir: Path, segment_index: int):
    """Mark a segment as verified in segments.json."""
    meta = load_segments_meta(segments_dir)
    if meta is None:
        return
    for seg in meta["segments"]:
        if seg["index"] == segment_index:
            seg["verified"] = True
            break
    meta_path = segments_dir / "segments.json"
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)


def reset_verified_flags(segments_dir: Path):
    """
    Reset all verified flags and delete per-segment verified JSON files.
    Keeps MP4 segments intact — used for re-verify after successful 'done'.
    """
    meta = load_segments_meta(segments_dir)
    if meta is None:
        return

    for seg in meta["segments"]:
        seg["verified"] = False
        # Delete the per-segment verified result file
        result_path = segments_dir / f"seg_{seg['index']:03d}_verified.json"
        if result_path.exists():
            result_path.unlink()
            logger.info(f"Deleted verified result: {result_path.name}")

    meta_path = segments_dir / "segments.json"
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    logger.info("Reset all verified flags for re-verification")


def cleanup_segments(segments_dir: Path):
    """Delete segment directory and all its contents."""
    if not segments_dir.exists():
        return
    import shutil
    try:
        shutil.rmtree(segments_dir)
        logger.info(f"Cleaned up segments directory: {segments_dir}")
    except Exception as e:
        logger.warning(f"Failed to cleanup segments: {e}")
