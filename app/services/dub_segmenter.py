# Dub Segmenter — AI-powered phrase segmentation, emotion, and on-camera detection.
#
# Index-based approach: Gemini receives video + numbered word list and outputs
# JSON with word indices + metadata. Text is reconstructed from original words.
# This guarantees 100% word fidelity.

import json
import logging
import re
import time
from pathlib import Path
from typing import Optional, Callable, List

from google import genai
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# ── Config ──
MODEL = "gemini-3-pro-preview"
FILE_POLL_INTERVAL = 5
PROCESSING_TIMEOUT = 600
MAX_OUTPUT_TOKENS = 65536

SAFETY_OFF = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]

VALID_EMOTIONS = {
    "neutral", "whispers", "quietly", "shouts", "excited",
    "sad", "angry", "tired", "nervous", "sarcastic",
    "playfully", "calm", "disgusted", "surprised",
}


# ── Pydantic schema for structured output ──

class PhraseMarkup(BaseModel):
    """A single phrase boundary with metadata."""
    start_word: int = Field(description="Index of the first word in the phrase (from [N] tags in the input)")
    end_word: int = Field(description="Index of the last word in the phrase (inclusive, from [N] tags in the input)")
    emotion: str = Field(description="Speaker emotion. One of: neutral, whispers, quietly, shouts, excited, sad, angry, tired, nervous, sarcastic, playfully, calm, disgusted, surprised")
    on_camera: bool = Field(description="True if the speaker's face/lips are clearly visible on screen during this phrase")
    speaker: str | None = Field(default=None, description="Speaker name. Only set when speaker CHANGES from previous phrase. null otherwise.")


PROMPT_TEMPLATE = """You are an AI Dubbing Director preparing text for AI voice dubbing.

You will receive a VIDEO segment and a numbered transcript word list from this segment.
You also receive the SPEAKER NAMES detected in the transcript.

**Your task:** Group the numbered words into dubbing phrases. Return ONLY a JSON array.

## CRITICAL RULES

- **Do NOT output any words.** Only output indices and metadata.
- Each word has a numeric index like `[0]word [1]word [2]word`
- Your output must reference these exact integer indices
- Every index from 0 to {max_index} must appear in exactly one phrase
- Phrases must be contiguous: phrase N's `end_word` + 1 = phrase N+1's `start_word`
- No gaps, no overlaps, no skipped indices

## How to Group Words Into Phrases

Listen to the audio carefully. Group words into phrases that are:
1. **Semantically complete** — each phrase is a self-contained thought, translatable into another language
2. **0.5 to 12 seconds** estimated duration
3. **No orphaned fragments** — never separate numbers from their units
4. **No mid-sentence breaks** — keep related clauses together, split at natural boundaries
5. **Natural speech rhythm** — use speaker pauses, sentence endings, and topic shifts as break points

## Emotions (ONLY these 13 values are valid)

`neutral`, `whispers`, `quietly`, `shouts`, `excited`, `sad`, `angry`, `tired`, `nervous`, `sarcastic`, `playfully`, `calm`, `disgusted`

**Rules:**
- Choose emotion by how the speaker SOUNDS (pitch, rate, volume, tone), NOT by what words describe
- A reporter calmly describing bad news = `neutral`, NOT `sad`
- `disgusted` = only when voice sounds genuinely repulsed
- Avoid more than 3 consecutive phrases with the same emotion

## on_camera

- `true` — speaker's face/lips are clearly visible on screen
- `false` — B-roll, voiceover, objects/scenery, camera behind speaker
- Default to `false` when uncertain

## Speaker Changes — MANDATORY PHRASE BREAKS

- A speaker change ALWAYS means the end of the current phrase and the start of a new one
- You MUST NEVER combine words from different speakers in the same phrase
- Set `speaker` on EVERY phrase where the speaker is different from the previous phrase
- Use the speaker names from the list below. Set to `null` when speaker stays the same.

### Speakers in this segment:
{speakers}

{context}

## Output Format

Return a JSON array of objects. Each object:
```json
{{"start_word": 0, "end_word": 6, "emotion": "excited", "on_camera": true, "speaker": "Speaker 1"}}
```

Total words: {word_count} (indices 0 to {max_index}).
Return ONLY the JSON array, no markdown fences, no explanations.

## Numbered words to process:

{words}
"""


class SegmenterError(Exception):
    """Custom exception for segmentation errors."""
    pass



class DubSegmenter:
    """AI-powered dub segmenter: phrase boundaries + emotion + is_on_camera in one pass."""

    def __init__(self, api_key: str):
        if not api_key:
            raise SegmenterError("Gemini API key is required")
        self.client = genai.Client(api_key=api_key)

    def segment(
        self,
        words: list,
        project_folder: Path,
        video_id: int,
        language: str = "ru",
        on_status: Optional[Callable[[str], None]] = None,
        video_filename: Optional[str] = None,
    ) -> list:
        """
        Segment words into dub phrases using AI video analysis.

        Args:
            words: List of word dicts with {word, start, end, speaker, type}.
            project_folder: Project folder path.
            video_id: Video ID (for segment directory lookup).
            language: Language code (e.g. 'ru', 'en').
            on_status: Optional status callback.

        Returns:
            List of phrase dicts (same format as generate_dub_json output).
        """
        from app.services.video_splitter import load_cached_segments

        def _status(s: str):
            if on_status:
                on_status(s)

        if not words:
            return []

        # Filter empty words
        filtered = [w for w in words if w.get("word", "").strip()]
        if not filtered:
            return []

        # 1. Load cached segments
        segments_dir = project_folder / "segments" / str(video_id)
        segments = load_cached_segments(segments_dir)

        if not segments:
            logger.info("No cached segments — processing entire video as single segment (small file)")
            _status("enriching 1/1")

            # Find the original video file
            video_path = None
            if video_filename:
                candidate = project_folder / video_filename
                if candidate.exists():
                    video_path = candidate

            if not video_path:
                raise SegmenterError(
                    f"Video file not found for AI enrichment: {video_filename}"
                )

            # Build prompt same as for segments
            n_words = len(filtered)
            word_text = " ".join(
                f"[{j}]{w['word']}" for j, w in enumerate(filtered)
            )
            speakers = sorted(
                set(w.get("speaker", "Speaker 1") for w in filtered)
            )
            speaker_list = "\n".join(f"- {s}" for s in speakers)
            context_block = ""

            prompt = (
                PROMPT_TEMPLATE
                .replace("{words}", word_text)
                .replace("{speakers}", speaker_list)
                .replace("{context}", context_block)
                .replace("{word_count}", str(n_words))
                .replace("{max_index}", str(n_words - 1))
            )

            try:
                raw_output = self._call_gemini(video_path, prompt, 1, 1)
                phrases = self._parse_json_output(raw_output, n_words, speakers)
                word_indices = list(range(len(filtered)))
                mapped = self._map_phrases_to_timestamps(
                    phrases, filtered, word_indices, language
                )
                for i, p in enumerate(mapped, 1):
                    p["id"] = i
                logger.info(f"AI segmentation (single pass): {len(mapped)} phrases")
                _status("enrichment_done")
                return mapped
            except Exception as e:
                raise SegmenterError(
                    f"AI segmentation failed for small file: {e}"
                ) from e

        logger.info(
            f"AI segmentation: {len(segments)} segments, {len(filtered)} words"
        )

        # 2. Assign words to segments (no overlap)
        seg_meta = [{"index": s.index, "start": s.start, "end": s.end} for s in segments]
        seg_word_map = self._assign_words_to_segments(filtered, seg_meta)

        # 3. Process each segment
        all_phrases = []
        prev_context_phrases = []
        total_seg = len(seg_word_map)

        for seg_num, (seg_idx, word_indices) in enumerate(
            sorted(seg_word_map.items()), 1
        ):
            _status(f"enriching {seg_num}/{total_seg}")
            logger.info(
                f"=== Segment {seg_num}/{total_seg}: "
                f"{len(word_indices)} words ==="
            )

            if not word_indices:
                continue

            seg_path = segments_dir / f"seg_{seg_idx:03d}.mp4"
            if not seg_path.exists():
                logger.warning(f"Segment video not found: {seg_path}")
                continue

            # Build prompt inputs — anchored word format: [0]word [1]word ...
            n_words = len(word_indices)
            word_text = " ".join(
                f"[{j}]{filtered[i]['word']}" for j, i in enumerate(word_indices)
            )
            speakers = sorted(
                set(filtered[i].get("speaker", "Speaker 1") for i in word_indices)
            )
            speaker_list = "\n".join(f"- {s}" for s in speakers)
            context_block = self._build_context(prev_context_phrases)

            prompt = (
                PROMPT_TEMPLATE
                .replace("{words}", word_text)
                .replace("{speakers}", speaker_list)
                .replace("{context}", context_block)
                .replace("{word_count}", str(n_words))
                .replace("{max_index}", str(n_words - 1))
            )

            # Call Gemini
            try:
                raw_output = self._call_gemini(seg_path, prompt, seg_num, total_seg)
                phrases = self._parse_json_output(raw_output, n_words, speakers)
                logger.info(f"Parsed {len(phrases)} phrases from segment {seg_num}")

                # Map to timestamps (simple index slicing)
                mapped = self._map_phrases_to_timestamps(
                    phrases, filtered, word_indices, language
                )
                all_phrases.extend(mapped)

                # Save context for next segment
                if mapped:
                    prev_context_phrases = mapped[-3:]

            except Exception as e:
                logger.error(f"AI segmentation failed for segment {seg_num}: {e}")
                # Partial result is OK — continue with next segment

        # 4. Renumber
        for i, p in enumerate(all_phrases, 1):
            p["id"] = i

        logger.info(f"AI segmentation complete: {len(all_phrases)} phrases")
        _status("enrichment_done")
        return all_phrases

    # ── Word Assignment ──

    @staticmethod
    def _assign_words_to_segments(words: list, segments: list) -> dict:
        """Assign each word to exactly ONE segment. No overlaps."""
        seg_words = {}
        word_idx = 0

        for seg in segments:
            seg_idx = seg["index"]
            seg_start = seg["start"]
            seg_end = seg["end"]
            seg_words[seg_idx] = []

            while word_idx < len(words):
                w = words[word_idx]
                if w["start"] >= seg_start and w["start"] < seg_end:
                    seg_words[seg_idx].append(word_idx)
                    word_idx += 1
                elif w["start"] >= seg_end:
                    break
                else:
                    word_idx += 1

        return seg_words

    # ── Context ──

    @staticmethod
    def _build_context(prev_phrases: list) -> str:
        """Build context block from previous segment's last phrases."""
        if not prev_phrases:
            return ""

        lines = [
            "## Context: last phrases from previous segment "
            "(do NOT include these in your output)\n"
        ]
        for p in prev_phrases[-3:]:
            speaker = p.get("speaker_id", "?")
            emotion = p.get("emotion", "neutral")
            text = p.get("text", "")[:80]
            lines.append(f"[{emotion}] {text} (Speaker: {speaker})")

        return "\n".join(lines)

    # ── Gemini API ──

    def _call_gemini(
        self, video_path: Path, prompt: str, seg_num: int, total_seg: int
    ) -> str:
        """Upload video and call Gemini, return raw text output."""
        logger.info(f"Uploading video: {video_path}")
        uploaded = self.client.files.upload(file=str(video_path))
        logger.info(f"Uploaded: {uploaded.name}, state: {uploaded.state}")

        try:
            # Wait for ACTIVE
            uploaded = self._wait_for_active(uploaded, seg_num)

            # Call model
            logger.info(f"Calling Gemini for segmentation (seg {seg_num}/{total_seg})")
            response = self.client.models.generate_content(
                model=MODEL,
                contents=[uploaded, prompt],
                config={
                    "max_output_tokens": MAX_OUTPUT_TOKENS,
                    "safety_settings": SAFETY_OFF,
                    "response_mime_type": "application/json",
                },
            )
            raw = response.text.strip()
            logger.info(f"Segmentation response: {len(raw)} chars")

            # Log finish reason for debugging truncation
            if response.candidates:
                c = response.candidates[0]
                logger.info(
                    f"Finish reason: {c.finish_reason}, "
                    f"token_count: {getattr(response, 'usage_metadata', None)}"
                )
                if str(c.finish_reason) not in ("STOP", "FinishReason.STOP"):
                    logger.warning(f"Non-STOP finish reason: {c.finish_reason}")

            return raw

        finally:
            try:
                self.client.files.delete(name=uploaded.name)
                logger.info(f"Cleaned up: {uploaded.name}")
            except Exception as e:
                logger.warning(f"Cleanup failed: {e}")

    def _wait_for_active(self, uploaded, seg_num: int):
        """Poll until file is ACTIVE."""
        deadline = time.time() + PROCESSING_TIMEOUT
        while uploaded.state == "PROCESSING":
            if time.time() > deadline:
                raise SegmenterError(
                    f"Timeout waiting for file ACTIVE (seg {seg_num})"
                )
            time.sleep(FILE_POLL_INTERVAL)
            uploaded = self.client.files.get(name=uploaded.name)

        if uploaded.state != "ACTIVE":
            raise SegmenterError(
                f"File processing failed: state={uploaded.state} (seg {seg_num})"
            )
        return uploaded

    # ── JSON Parsing ──

    @staticmethod
    def _parse_json_output(ai_text: str, n_words: int, known_speakers: list = None) -> list:
        """
        Parse AI's JSON output into validated phrase dicts.

        Expected format: [{"start_word": 0, "end_word": 6, "emotion": "excited",
                           "on_camera": true, "speaker": "Speaker 1"}, ...]

        Validates: contiguous coverage, valid emotions, valid indices.
        """
        # Strip markdown fences if AI wrapped output
        text = ai_text.strip()
        if text.startswith("```"):
            text = re.sub(r'^```\w*\n?', '', text)
            text = re.sub(r'\n?```$', '', text)
            text = text.strip()

        try:
            raw_phrases = json.loads(text)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse AI JSON output: {e}")
            logger.error(f"Raw output (first 500 chars): {ai_text[:500]}")
            raise SegmenterError(f"AI returned invalid JSON: {e}")

        if not isinstance(raw_phrases, list):
            raise SegmenterError(f"AI returned {type(raw_phrases).__name__}, expected list")

        max_index = n_words - 1
        phrases = []

        for i, p in enumerate(raw_phrases):
            if not isinstance(p, dict):
                logger.warning(f"Skipping non-dict phrase at index {i}: {p}")
                continue

            start = p.get("start_word", 0)
            end = p.get("end_word", 0)

            # Clamp to valid range
            start = max(0, min(start, max_index))
            end = max(start, min(end, max_index))

            # Validate emotion
            emotion = p.get("emotion", "neutral")
            if emotion not in VALID_EMOTIONS:
                logger.warning(f"Invalid emotion '{emotion}' in phrase {i}, defaulting to 'neutral'")
                emotion = "neutral"

            on_camera = bool(p.get("on_camera", False))
            speaker = p.get("speaker", None)

            phrases.append({
                "start_word": start,
                "end_word": end,
                "emotion": emotion,
                "on_camera": on_camera,
                "speaker": speaker,
            })

        if not phrases:
            raise SegmenterError("AI returned empty phrase list")

        # Sort by start_word (in case AI returned out of order)
        phrases.sort(key=lambda x: x["start_word"])

        # Validate contiguous coverage and fix gaps
        validated = []
        expected_start = 0

        for p in phrases:
            if p["start_word"] > expected_start:
                # Gap detected — extend previous phrase or create a filler
                if validated:
                    logger.warning(
                        f"Index gap {expected_start}-{p['start_word']-1}, "
                        f"extending previous phrase"
                    )
                    validated[-1]["end_word"] = p["start_word"] - 1
                else:
                    logger.warning(
                        f"Gap at start: indices 0-{p['start_word']-1} missing, "
                        f"creating filler phrase"
                    )
                    validated.append({
                        "start_word": 0,
                        "end_word": p["start_word"] - 1,
                        "emotion": "neutral",
                        "on_camera": False,
                        "speaker": None,
                    })

            if p["start_word"] < expected_start:
                # Overlap — adjust start
                p["start_word"] = expected_start
                if p["start_word"] > p["end_word"]:
                    continue  # Skip fully overlapping phrase

            validated.append(p)
            expected_start = p["end_word"] + 1

        # If last phrase doesn't reach max_index, extend it
        if validated and validated[-1]["end_word"] < max_index:
            logger.warning(
                f"Last phrase ends at {validated[-1]['end_word']}, "
                f"extending to {max_index}"
            )
            validated[-1]["end_word"] = max_index

        logger.info(
            f"JSON parse: {len(raw_phrases)} raw → {len(validated)} validated phrases, "
            f"covering indices 0-{max_index}"
        )
        return validated

    # ── Timestamp Mapping (index-based slicing) ──

    @staticmethod
    def _map_phrases_to_timestamps(
        phrases: list,
        words: list,
        word_indices: list,
        language: str,
    ) -> list:
        """
        Map AI phrase boundaries (index-based) to timestamps.

        Each phrase has start_word/end_word indices (local to this segment's
        word list). We slice the original words array and extract timestamps.
        100% word fidelity guaranteed — no text generation by AI.

        Speaker boundaries are enforced from the ORIGINAL word data:
        if a phrase contains words from different speakers, it is automatically
        split at every speaker transition.
        """
        # ── Step 1: Split phrases at speaker boundaries ──
        split_phrases = []
        for phrase in phrases:
            s = phrase["start_word"]
            e = phrase["end_word"]

            # Clamp to valid range
            if s >= len(word_indices) or e >= len(word_indices):
                s = min(s, len(word_indices) - 1)
                e = min(e, len(word_indices) - 1)

            # Check for speaker changes within this phrase
            sub_start = s
            for k in range(s + 1, e + 1):
                if k >= len(word_indices):
                    break
                wi_curr = word_indices[k]
                wi_prev = word_indices[k - 1]
                spk_curr = words[wi_curr].get("speaker", "")
                spk_prev = words[wi_prev].get("speaker", "")
                if spk_curr != spk_prev:
                    # End current sub-phrase before this word
                    split_phrases.append({
                        "start_word": sub_start,
                        "end_word": k - 1,
                        "emotion": phrase["emotion"],
                        "on_camera": phrase["on_camera"],
                        "speaker": None,  # will be set from original data
                    })
                    sub_start = k
            # Remaining words
            split_phrases.append({
                "start_word": sub_start,
                "end_word": e,
                "emotion": phrase["emotion"],
                "on_camera": phrase["on_camera"],
                "speaker": None,
            })

        if split_phrases and len(split_phrases) != len(phrases):
            logger.info(
                f"Speaker boundary split: {len(phrases)} -> {len(split_phrases)} phrases"
            )

        # ── Step 2: Build result with timestamps ──
        result = []

        for phrase_idx, phrase in enumerate(split_phrases):
            s = phrase["start_word"]
            e = phrase["end_word"]

            phrase_wi = word_indices[s:e + 1]
            if not phrase_wi:
                continue

            # Reconstruct text from ORIGINAL words with pause detection
            text_parts = []
            for j, wi in enumerate(phrase_wi):
                if j > 0:
                    prev_wi = phrase_wi[j - 1]
                    gap = words[wi]["start"] - words[prev_wi]["end"]
                    if gap > 0.4:
                        text_parts.append("...")
                text_parts.append(words[wi]["word"])
            final_text = " ".join(text_parts)

            # Timestamps from original words
            start_wi = phrase_wi[0]
            end_wi = phrase_wi[-1]
            start_time = words[start_wi]["start"]
            end_time = words[end_wi]["end"]
            duration = round(end_time - start_time, 3)

            # Speaker from ORIGINAL word data (ground truth)
            speaker = words[start_wi].get("speaker", "Speaker_1")

            result.append({
                "id": phrase_idx + 1,
                "start": _format_ts(start_time),
                "end": _format_ts(end_time),
                "duration_sec": duration,
                "speaker_id": speaker,
                "lang": language,
                "emotion": phrase["emotion"],
                "emotion_overrides": [],
                "is_on_camera": phrase["on_camera"],
                "text": final_text,
            })

        return result


# ── Helpers ──

PAUSE_THRESHOLD = 1.0        # seconds gap → forced split
MAX_PHRASE_DURATION = 15.0   # seconds — hard cap
SENTENCE_ENDERS = {'.', '!', '?'}
FALLBACK_SPLITTERS = {',', '—', '–', '-', ';', ':'}


def _algorithmic_grouping(words: list, language: str) -> list:
    """Fallback: group words into phrases algorithmically (no AI).

    Used for small files that have no cached video segments.
    Split rules: speaker change, pause >1s, sentence punctuation, max duration.
    """
    if not words:
        return []

    phrases_raw = []
    buf = []
    buf_start = words[0]["start"]
    buf_speaker = words[0].get("speaker", "Speaker 1")

    def _is_sentence_end(text: str) -> bool:
        if not text:
            return False
        if text.endswith("...") or text.endswith("…"):
            return True
        return text[-1] in SENTENCE_ENDERS

    def _flush():
        if not buf:
            return
        parts = []
        for w in buf:
            t = w["word"].strip()
            if w.get("type") == "punctuation" and parts:
                parts[-1] += t
            else:
                parts.append(t)
        phrases_raw.append({
            "start": buf_start,
            "end": buf[-1]["end"],
            "speaker": buf_speaker,
            "text": " ".join(parts),
        })

    for i, w in enumerate(words):
        text = w["word"].strip()
        speaker = w.get("speaker", "Speaker 1")
        gap = w["start"] - buf[-1]["end"] if buf else 0
        buf_duration = w["end"] - buf_start if buf else 0

        # Forced split: speaker change
        if buf and speaker != buf_speaker:
            _flush()
            buf = []
            buf_start = w["start"]
            buf_speaker = speaker

        # Forced split: pause > threshold
        elif buf and gap > PAUSE_THRESHOLD:
            _flush()
            buf = []
            buf_start = w["start"]
            buf_speaker = speaker

        # Forced split: max duration
        elif buf and buf_duration > MAX_PHRASE_DURATION:
            _flush()
            buf = []
            buf_start = w["start"]
            buf_speaker = speaker

        buf.append(w)

        # Semantic split: sentence-ending punctuation
        if _is_sentence_end(text):
            _flush()
            buf = []
            if i + 1 < len(words):
                buf_start = words[i + 1]["start"]
                buf_speaker = words[i + 1].get("speaker", "Speaker 1")

    _flush()

    # Format output
    result = []
    for idx, p in enumerate(phrases_raw, start=1):
        duration = round(p["end"] - p["start"], 3)
        result.append({
            "id": idx,
            "start": _format_ts(p["start"]),
            "end": _format_ts(p["end"]),
            "duration_sec": duration,
            "speaker_id": p["speaker"],
            "lang": language,
            "emotion": "neutral",
            "emotion_overrides": [],
            "is_on_camera": None,
            "text": p["text"],
        })

    logger.info("Algorithmic grouping: %d phrases from %d words", len(result), len(words))
    return result


def _format_ts(seconds: float) -> str:
    """Format seconds as HH:MM:SS.mmm string."""
    total_ms = int(round(seconds * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    m = (total_s // 60) % 60
    h = total_s // 3600
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"
