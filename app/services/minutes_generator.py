# Minutes generator — converts word-level JSON to speaker-blocked text
# with [HH:MM:SS] time markers every 30 seconds.
import logging
import math

logger = logging.getLogger(__name__)


def generate_minutes(words: list) -> str:
    """Convert word-level JSON to minutes-style text.

    Groups words by speaker, inserting a time marker [HH:MM:SS]
    before the first word that crosses each 30-second boundary.

    Args:
        words: List of dicts with keys: word, start, end, speaker.

    Returns:
        Formatted text string.
    """
    if not words:
        return ""

    lines = []
    current_speaker = None
    current_line = ""
    last_marker_bucket = -1  # tracks which 30s bucket we last marked

    for w in words:
        text = w.get("word", "").strip()
        if not text:
            continue

        speaker = w.get("speaker", "Unknown")
        start = w.get("start", 0)
        bucket = int(start // 30)

        # Speaker change → start new block
        if speaker != current_speaker:
            if current_line:
                lines.append(current_line)
                lines.append("")  # blank line between speaker blocks
            current_speaker = speaker
            current_line = f"{speaker}: "

        # Insert [HH:MM:SS] marker at 30s boundaries (skip 0:00:00)
        if bucket > 0 and bucket > last_marker_bucket:
            marker_time = bucket * 30
            current_line += _format_marker(marker_time) + " "
            last_marker_bucket = bucket

        current_line += text + " "

    # Append final line
    if current_line:
        lines.append(current_line)

    # Clean up trailing spaces on each line
    return "\n".join(line.rstrip() for line in lines)


def _format_marker(seconds: float) -> str:
    """Format seconds as [HH:MM:SS]."""
    total = int(seconds)
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    return f"[{h:02d}:{m:02d}:{s:02d}]"
