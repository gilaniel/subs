# Transcript format validator
import logging
from typing import Any, Optional, Tuple

logger = logging.getLogger(__name__)

REQUIRED_KEYS = {"word", "start", "end", "speaker", "type"}
MAX_VALIDATE_ITEMS = 100  # limit for performance on huge files


def validate_transcript_json(data: Any) -> Tuple[bool, Optional[str]]:
    """
    Validate that data conforms to the standard transcript format:
    [{word: str, start: float, end: float, speaker: str, type: str}, ...]

    Returns (True, None) on success or (False, error_description) on failure.
    """
    if not isinstance(data, list):
        return False, "Expected a JSON array (list), got " + type(data).__name__

    if len(data) == 0:
        return False, "Transcript array is empty"

    items_to_check = data[:MAX_VALIDATE_ITEMS]

    for i, item in enumerate(items_to_check):
        if not isinstance(item, dict):
            return False, f"Item [{i}]: expected an object, got {type(item).__name__}"

        # Check required keys
        missing = REQUIRED_KEYS - item.keys()
        if missing:
            return False, f"Item [{i}]: missing required keys: {', '.join(sorted(missing))}"

        # word — non-empty string (soft: skip empty words)
        if not isinstance(item["word"], str) or not item["word"].strip():
            continue  # empty word, skip

        # start — number >= 0
        if not isinstance(item["start"], (int, float)):
            return False, f"Item [{i}]: 'start' must be a number, got {type(item['start']).__name__}"
        if item["start"] < 0:
            return False, f"Item [{i}]: 'start' must be >= 0, got {item['start']}"

        # end — number >= start
        if not isinstance(item["end"], (int, float)):
            return False, f"Item [{i}]: 'end' must be a number, got {type(item['end']).__name__}"
        if item["end"] < item["start"]:
            return False, f"Item [{i}]: 'end' ({item['end']}) must be >= 'start' ({item['start']})"

        # speaker — soft check (default to "S1" if empty)
        # type — soft check (default to "word" if empty)

    return True, None





def merge_duplicate_starts(words: list) -> list:
    """
    Merge words that share the same start timestamp (same speaker only).

    When Gemini splits a single word position into multiple entries with
    identical start times, merge them back:
      - start: kept from first word
      - end: max of all ends in the group
      - word: concatenated with spaces
      - speaker/type: from first word

    Words with different speakers at the same start are left untouched.
    Returns a new list (input is not modified).
    """
    if not words:
        return []

    sorted_words = sorted(words, key=lambda w: (w.get("start", 0), w.get("end", 0)))
    result = []
    i = 0

    while i < len(sorted_words):
        current = sorted_words[i]
        current_start = current.get("start")

        # Collect all words with the same start
        group = [current]
        j = i + 1
        while j < len(sorted_words) and sorted_words[j].get("start") == current_start:
            group.append(sorted_words[j])
            j += 1

        if len(group) == 1:
            # No duplicates
            result.append(dict(current))
        else:
            # Check if all speakers are the same
            speakers = {w.get("speaker", "") for w in group}
            if len(speakers) == 1:
                # Merge: keep first word's metadata, concat text, max end
                merged = dict(group[0])
                merged["word"] = " ".join(w.get("word", "") for w in group)
                merged["end"] = max(w.get("end", 0) for w in group)
                result.append(merged)
                logger.info(
                    f"Merged {len(group)} words at start={current_start}: "
                    f"'{merged['word']}'"
                )
            else:
                # Different speakers — keep all as-is
                for w in group:
                    result.append(dict(w))

        i = j

    merged_count = len(words) - len(result)
    if merged_count:
        logger.info(
            f"merge_duplicate_starts: {merged_count} words merged "
            f"({len(words)} → {len(result)})"
        )
    return result

