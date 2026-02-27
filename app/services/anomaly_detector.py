"""
Anomaly detector — finds potentially problematic words after AI verification.

Runs on-the-fly (no DB storage), comparing verified vs raw word lists.
"""
import re
import logging

logger = logging.getLogger(__name__)


def _strip_punct(word: str) -> str:
    """Remove punctuation and whitespace, lowercase."""
    return re.sub(r'[^\w]', '', word.lower())


def _is_substantial_change(raw: str, verified: str) -> bool:
    """
    Check if the word was substantially changed (not just punctuation/endings).
    Returns True if the core word was modified beyond minor suffix changes.
    """
    r = _strip_punct(raw)
    v = _strip_punct(verified)
    if r == v:
        return False
    # If one is empty and the other is not (deletion or insertion), it's substantial
    if not r or not v:
        return True
    # Check if only last 2 chars differ (typical Russian ending change)
    min_len = min(len(r), len(v))
    if min_len <= 2:
        # Very short words — any change is substantial
        return True
    # Find common prefix length
    prefix_len = 0
    for a, b in zip(r, v):
        if a == b:
            prefix_len += 1
        else:
            break
    # If only the last 2 chars differ, it's an ending change
    if prefix_len >= min_len - 2 and abs(len(r) - len(v)) <= 2:
        return False
    return True


def detect_anomalies(verified_words: list, raw_words: list | None = None) -> list[dict]:
    """
    Detect anomalies in verified word list.

    Args:
        verified_words: List of verified word dicts [{start, end, word, ...}]
        raw_words: Optional list of raw word dicts for comparison

    Returns:
        List of anomaly dicts sorted by start time.
    """
    anomalies = []

    # Build raw word lookup by start timestamp for word_corrected detection
    raw_by_start = {}
    if raw_words:
        for w in raw_words:
            raw_by_start[round(w.get("start", 0), 3)] = w.get("word", "")

    for i, w in enumerate(verified_words):
        start = w.get("start", 0)
        end = w.get("end", 0)
        word = w.get("word", "")
        if not word.strip():
            continue

        # 🔴 ERROR: zero or negative duration
        duration = end - start
        if duration <= 0:
            anomalies.append({
                "start": start,
                "end": end,
                "word": word,
                "type": "zero_duration",
                "severity": "error",
                "detail": f"duration={duration:.3f}s",
                "index": i,
            })
            continue  # skip CPS check for zero-duration words

        # 🔴 ERROR: impossibly high CPS
        clean_word = re.sub(r'[^\w\s]', '', word)
        char_count = len(clean_word.replace(" ", ""))
        if char_count > 0 and duration > 0:
            cps = char_count / duration
            if cps > 80:
                anomalies.append({
                    "start": start,
                    "end": end,
                    "word": word,
                    "type": "high_cps",
                    "severity": "error",
                    "detail": f"CPS={cps:.0f}",
                    "index": i,
                })

        # 🟡 ATTENTION: multi-word entry (space inside a single word entry)
        if " " in word.strip():
            anomalies.append({
                "start": start,
                "end": end,
                "word": word,
                "type": "multi_word",
                "severity": "attention",
                "detail": f"{len(word.split())} words merged",
                "index": i,
            })

        # 🟡 ATTENTION: duplicate start timestamp
        if i > 0:
            prev_start = verified_words[i - 1].get("start", -1)
            if round(start, 3) == round(prev_start, 3):
                anomalies.append({
                    "start": start,
                    "end": end,
                    "word": word,
                    "type": "duplicate_start",
                    "severity": "attention",
                    "detail": f"same start as previous word",
                    "index": i,
                })

        # 🟡 ATTENTION: substantially corrected word
        if raw_words:
            raw_key = round(start, 3)
            raw_word = raw_by_start.get(raw_key, None)
            if raw_word is not None and _is_substantial_change(raw_word, word):
                anomalies.append({
                    "start": start,
                    "end": end,
                    "word": word,
                    "type": "word_corrected",
                    "severity": "attention",
                    "detail": f"was: {raw_word}",
                    "index": i,
                })

    anomalies.sort(key=lambda a: a["start"])
    logger.info(
        f"Anomaly detection: {len(anomalies)} found "
        f"({sum(1 for a in anomalies if a['severity'] == 'error')} errors, "
        f"{sum(1 for a in anomalies if a['severity'] == 'attention')} attention)"
    )
    return anomalies
