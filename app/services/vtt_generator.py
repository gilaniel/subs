# VTT subtitle generator — converts word-level JSON to WebVTT
import logging
from typing import List

logger = logging.getLogger(__name__)

# ── Constants ──────────────────────────────────────────────────────
MAX_CHARS_PER_LINE = 40
MAX_CHARS_PER_CUE = 75       # < 2×40, leaves room for uneven wrap splits
MIN_CUE_DURATION = 1.0       # seconds
MAX_CUE_DURATION = 6.0       # seconds (8 if justified)
SENTENCE_ENDERS = {'.', '!', '?'}
PAUSE_THRESHOLD = 1.5        # seconds gap → force new cue
CHAIN_GAP = 0.1              # if gap < this → chain timestamps


def generate_vtt(words: list) -> str:
    """Convert word-level JSON list to WebVTT string.

    Each word dict must have: start, end, word.
    Groups words into cues respecting char limits, punctuation,
    and timing constraints.
    """
    if not words:
        return "WEBVTT\n"

    # Filter to actual words (skip empty)
    filtered = [w for w in words if w.get("word", "").strip()]
    if not filtered:
        return "WEBVTT\n"

    # 1. Build raw cues by grouping words
    cues = _group_words_into_cues(filtered)

    # 2. Merge short cues (< MIN_CUE_DURATION)
    cues = _merge_short_cues(cues)

    # 3. Split long cues (> MAX_CUE_DURATION)
    cues = _split_long_cues(cues)

    # 4. Chain timestamps (fill gaps)
    cues = _chain_timestamps(cues)

    # 5. Format as VTT
    lines = ["WEBVTT", ""]
    for cue in cues:
        text = _wrap_cue_text(cue["text"])
        lines.append(f"{_format_ts(cue['start'])} --> {_format_ts(cue['end'])}")
        lines.append(text)
        lines.append("")

    logger.info(f"generate_vtt: {len(filtered)} words → {len(cues)} cues")
    return "\n".join(lines)


# ── Step 1: Group words into cues ─────────────────────────────────

def _group_words_into_cues(words: list) -> List[dict]:
    """Group words by punctuation breaks, char limits, and pauses."""
    cues = []
    buf_words: List[str] = []
    buf_start = words[0]["start"]
    buf_end = words[0]["end"]
    buf_chars = 0

    for i, w in enumerate(words):
        text = w["word"].strip()
        word_len = len(text)
        gap = w["start"] - buf_end if buf_words else 0

        # Force break: pause too long
        if buf_words and gap > PAUSE_THRESHOLD:
            cues.append(_make_cue(buf_words, buf_start, buf_end))
            buf_words = []
            buf_chars = 0
            buf_start = w["start"]

        # Force break: adding word would exceed 2-line limit
        if buf_words and (buf_chars + 1 + word_len) > MAX_CHARS_PER_CUE:
            cues.append(_make_cue(buf_words, buf_start, buf_end))
            buf_words = []
            buf_chars = 0
            buf_start = w["start"]

        buf_words.append(text)
        buf_chars += (1 + word_len) if buf_chars > 0 else word_len
        buf_end = w["end"]

        # Break after sentence-ending punctuation
        if text and text[-1] in SENTENCE_ENDERS:
            cues.append(_make_cue(buf_words, buf_start, buf_end))
            buf_words = []
            buf_chars = 0
            if i + 1 < len(words):
                buf_start = words[i + 1]["start"]

    # Flush remaining words
    if buf_words:
        cues.append(_make_cue(buf_words, buf_start, buf_end))

    return cues


# ── Step 2: Merge short cues ──────────────────────────────────────

def _merge_short_cues(cues: List[dict]) -> List[dict]:
    """Merge cues shorter than MIN_CUE_DURATION into neighbours.

    Pass 1 (forward): merge short cue into previous if combined fits.
    Pass 2 (backward): merge remaining short cues into next.
    """
    if len(cues) <= 1:
        return cues

    # Pass 1: forward — merge short cue into previous
    merged = [cues[0]]
    for cue in cues[1:]:
        prev = merged[-1]
        cur_dur = cue["end"] - cue["start"]
        combined_text = prev["text"] + " " + cue["text"]

        if cur_dur < MIN_CUE_DURATION and len(combined_text) <= MAX_CHARS_PER_CUE:
            prev["text"] = combined_text
            prev["end"] = cue["end"]
        else:
            merged.append(cue)

    # Pass 2: backward — merge remaining short into next
    result = [merged[-1]]
    for cue in reversed(merged[:-1]):
        nxt = result[-1]
        cur_dur = cue["end"] - cue["start"]
        combined_text = cue["text"] + " " + nxt["text"]

        if cur_dur < MIN_CUE_DURATION and len(combined_text) <= MAX_CHARS_PER_CUE:
            nxt["text"] = combined_text
            nxt["start"] = cue["start"]
        else:
            result.append(cue)

    result.reverse()
    return result


# ── Step 3: Split long cues ───────────────────────────────────────

def _split_long_cues(cues: List[dict]) -> List[dict]:
    """Split cues longer than MAX_CUE_DURATION."""
    result = []
    for cue in cues:
        dur = cue["end"] - cue["start"]
        if dur <= MAX_CUE_DURATION:
            result.append(cue)
            continue

        # Split words roughly in half by time
        words = cue["text"].split()
        mid = len(words) // 2
        if mid == 0:
            result.append(cue)
            continue

        t1 = " ".join(words[:mid])
        t2 = " ".join(words[mid:])
        # Estimate midpoint time proportionally
        ratio = len(t1) / max(len(cue["text"]), 1)
        mid_time = cue["start"] + dur * ratio

        result.append({"start": cue["start"], "end": round(mid_time, 3), "text": t1})
        result.append({"start": round(mid_time, 3), "end": cue["end"], "text": t2})

    return result


# ── Step 4: Chain timestamps ──────────────────────────────────────

def _chain_timestamps(cues: List[dict]) -> List[dict]:
    """Chain adjacent cues: if gap is small, set end = next start."""
    for i in range(len(cues) - 1):
        gap = cues[i + 1]["start"] - cues[i]["end"]
        if 0 < gap <= CHAIN_GAP:
            cues[i]["end"] = cues[i + 1]["start"]
    return cues


# ── Helpers ───────────────────────────────────────────────────────

def _make_cue(words: List[str], start: float, end: float) -> dict:
    return {
        "start": start,
        "end": end,
        "text": " ".join(words),
    }


def _wrap_cue_text(text: str) -> str:
    """Split text into max 2 lines, each ≤ MAX_CHARS_PER_LINE."""
    if len(text) <= MAX_CHARS_PER_LINE:
        return text

    words = text.split()
    if len(words) == 1:
        return text  # single long word, nothing to wrap

    # Try every split point; pick the one where both lines ≤ 40
    # and the difference between line lengths is minimised.
    best_split = None
    best_score = float("inf")

    line1_acc = ""
    for i in range(1, len(words)):
        line1_acc = " ".join(words[:i])
        line2_acc = " ".join(words[i:])
        l1 = len(line1_acc)
        l2 = len(line2_acc)

        # Both within limit → pick most balanced
        if l1 <= MAX_CHARS_PER_LINE and l2 <= MAX_CHARS_PER_LINE:
            score = abs(l1 - l2)
            if score < best_score:
                best_score = score
                best_split = i

    if best_split is not None:
        return " ".join(words[:best_split]) + "\n" + " ".join(words[best_split:])

    # Fallback: no perfect split — minimise the longest line
    best_split = 1
    best_max = float("inf")
    for i in range(1, len(words)):
        l1 = len(" ".join(words[:i]))
        l2 = len(" ".join(words[i:]))
        m = max(l1, l2)
        if m < best_max:
            best_max = m
            best_split = i

    return " ".join(words[:best_split]) + "\n" + " ".join(words[best_split:])


def _format_ts(seconds: float) -> str:
    """Format seconds as MM:SS.mmm (no hours when < 1h)."""
    total_ms = int(round(seconds * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    m = total_s // 60

    if m >= 60:
        h = m // 60
        m = m % 60
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"

    return f"{m:02d}:{s:02d}.{ms:03d}"
