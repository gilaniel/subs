# Gemini AI Subtitle Verifier — verifies RAW transcripts using audio + NNN|word format
import json
import os
import time
import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from pathlib import Path
from typing import Optional, Callable

from google import genai

from app.services.transcript_validator import validate_transcript_json, merge_duplicate_starts


logger = logging.getLogger(__name__)

MODEL = "gemini-3-pro-preview"
FALLBACK_MODEL = "gemini-3-pro-preview"  # same model, retry only
FILE_POLL_INTERVAL = 5   # seconds between file state polls

# Per-step timeouts (seconds)
UPLOAD_TIMEOUT = 600      # 10 min — file upload to Gemini
PROCESSING_TIMEOUT = 900   # 15 min — wait for file to become ACTIVE
MODEL_TIMEOUT = 600        # 10 min — generate_content call (Flash)
MAX_OUTPUT_TOKENS = 65536  # max output tokens for Gemini 2.5 Flash
DEFAULT_COEFF = 1.5        # default time coefficient (1 min audio ≈ 1.5 min wall)

# Safety settings: disable all content filters for proofreading workflow
SAFETY_OFF = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]


class VerifierError(Exception):
    """Custom exception for verification errors."""
    pass


class GeminiVerifier:
    """Verifies RAW subtitle transcripts using Gemini multimodal AI."""

    MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024   # 2 GB
    MAX_DURATION_SEC = 600                     # 10 minutes (match video_splitter)

    def __init__(self, api_key: str):
        if not api_key:
            raise VerifierError("GEMINI_API_KEY is not configured")
        self.client = genai.Client(api_key=api_key)

    def verify(
        self,
        video_path: Path,
        raw_json_path: Path,
        prompt_path: Path,
        output_path: Path,
        scenario_path: Optional[str] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> dict:
        """
        Verify a short video (single segment) using audio + NNN|word format.

        Args:
            on_status: Optional callback called with status string at each stage.

        Returns dict with keys: json_path, changes_count.
        """
        from app.services.video_splitter import extract_segment_audio

        def _status(s: str):
            if on_status:
                on_status(s)

        # 1. Load and validate prompt template
        prompt_template = self._load_prompt(prompt_path)

        # 2. Read RAW subtitles
        with open(raw_json_path, "r", encoding="utf-8") as f:
            raw_data = json.load(f)
        logger.info(f"Loaded {len(raw_data)} words from RAW transcript")

        # 3. Read scenario (optional)
        scenario_text = ""
        if scenario_path:
            scenario_text = self._read_scenario(scenario_path)
            logger.info(f"Loaded scenario: {len(scenario_text)} chars")

        # 4. Extract audio from video
        _status("extracting")
        audio_path = extract_segment_audio(video_path)

        # 5. Build wordline prompt
        final_prompt = self._build_wordline_prompt(
            prompt_template, raw_data, scenario_text
        )

        # 6. Upload audio to Gemini File API
        _status("uploading")
        logger.info(f"Uploading audio to Gemini: {audio_path}")
        uploaded_file = self.client.files.upload(file=str(audio_path))
        logger.info(f"Audio uploaded: {uploaded_file.name}, state: {uploaded_file.state}")

        try:
            # 7. Wait for file to become ACTIVE
            _status("waiting")
            uploaded_file = self._wait_for_active(uploaded_file)
            logger.info(f"File is ACTIVE: {uploaded_file.name}")

            # 8. Call Gemini
            _status("verifying")
            logger.info(f"Calling Gemini model: {MODEL}")
            response = self.client.models.generate_content(
                model=MODEL,
                contents=[uploaded_file, final_prompt],
                config={"max_output_tokens": MAX_OUTPUT_TOKENS, "safety_settings": SAFETY_OFF},
            )
            response_text = response.text
            logger.info(f"Gemini response received: {len(response_text)} chars")

            # 9. Parse NNN|word response
            _status("parsing")
            edited_words = self._parse_wordline_response(response_text)
            logger.info(f"Parsed {len(edited_words)} entries from Gemini response")

            # Check for truncated response
            word_count = len(raw_data)
            coverage = len(edited_words) / word_count if word_count > 0 else 1.0
            if coverage < 0.5:
                raise VerifierError(
                    f"Truncated response: got {len(edited_words)}/{word_count} "
                    f"lines ({coverage:.0%} coverage)"
                )

            # 10. Rebuild with Sonix timestamps
            verified_data, stats = self._rebuild_from_wordline(raw_data, edited_words)
            logger.info(
                f"Rebuilt {len(verified_data)} words "
                f"(corrected={stats['corrected']}, deleted={stats['deleted']})"
            )

            # Merge words with duplicate start timestamps
            verified_data = merge_duplicate_starts(verified_data)

            # Remove phantom words (empty strings from Gemini: DELETETHISWORD)
            before_count = len(verified_data)
            verified_data = [w for w in verified_data if w.get("word", "").strip()]
            phantom_count = before_count - len(verified_data)
            if phantom_count:
                logger.info(f"Removed {phantom_count} phantom word(s) (empty strings)")

            # 11. Validate format
            is_valid, error_msg = validate_transcript_json(verified_data)
            if not is_valid:
                raise VerifierError(f"Gemini returned invalid transcript: {error_msg}")

            # 12. Count changes
            changes = self._count_changes(raw_data, verified_data)
            logger.info(f"Verification complete: {changes} word(s) changed")

            # 13. Save verified result
            output_path.parent.mkdir(exist_ok=True)
            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(verified_data, f, ensure_ascii=False, indent=2)
            logger.info(f"Verified transcript saved to: {output_path}")

            return {
                "json_path": str(output_path),
                "changes_count": changes,
            }
        finally:
            # 14. Cleanup: delete uploaded file from Gemini
            try:
                self.client.files.delete(name=uploaded_file.name)
                logger.info(f"Cleaned up uploaded file: {uploaded_file.name}")
            except Exception as e:
                logger.warning(f"Failed to cleanup uploaded file: {e}")

    def _wait_for_active(self, uploaded_file, seg_label: str = "") -> object:
        """Poll Gemini File API until file state is ACTIVE or timeout."""
        elapsed = 0
        while True:
            state_str = str(uploaded_file.state)
            if "ACTIVE" in state_str:
                logger.info(f"{seg_label}file ACTIVE after {elapsed}s")
                return uploaded_file
            if "FAILED" in state_str:
                raise VerifierError(
                    f"{seg_label}file processing FAILED in Gemini "
                    f"(name: {uploaded_file.name})"
                )
            if elapsed >= PROCESSING_TIMEOUT:
                raise VerifierError(
                    f"{seg_label}file not ACTIVE after {PROCESSING_TIMEOUT}s "
                    f"(state: {state_str}, name: {uploaded_file.name})"
                )

            logger.info(
                f"{seg_label}waiting for ACTIVE "
                f"(state: {state_str}, elapsed: {elapsed}s)"
            )
            time.sleep(FILE_POLL_INTERVAL)
            elapsed += FILE_POLL_INTERVAL
            uploaded_file = self.client.files.get(name=uploaded_file.name)

        return uploaded_file

    @staticmethod
    def _load_prompt(prompt_path: Path) -> str:
        """Load and validate the prompt template file."""
        if not prompt_path.exists():
            raise VerifierError(
                f"Prompt file not found: {prompt_path}. Create or restore it."
            )

        text = prompt_path.read_text(encoding="utf-8").strip()

        if not text:
            raise VerifierError(f"Prompt file is empty: {prompt_path}")

        if "{wordlist}" not in text:
            raise VerifierError(
                f"Prompt file must contain {{wordlist}} placeholder: {prompt_path}"
            )

        return text

    @staticmethod
    def _read_scenario(scenario_path: str) -> str:
        """Read scenario .txt file. Validates existence and extension."""
        path = Path(scenario_path)

        if not path.exists():
            raise VerifierError(f"Scenario file not found: {scenario_path}")

        if path.suffix.lower() != ".txt":
            raise VerifierError(
                f"Only .txt scenario files are supported, got: {path.suffix}"
            )

        return path.read_text(encoding="utf-8")

    @staticmethod
    def _build_wordline_prompt(
        prompt_template: str,
        seg_words: list,
        scenario_text: str,
    ) -> str:
        """Build NNN|word prompt from segment words and template."""
        numbered_lines = []
        for i, w in enumerate(seg_words):
            text = w.get("word", "").strip()
            numbered_lines.append(f"{i+1:03d}|{text}")
        wordlist = "\n".join(numbered_lines)
        word_count = len(seg_words)
        word_count_padded = f"{word_count:03d}"

        result = prompt_template.replace("{wordlist}", wordlist)
        result = result.replace("{scenario_text}", scenario_text or "(not provided)")
        result = result.replace("{word_count}", str(word_count))
        result = result.replace("{word_count_padded}", word_count_padded)
        return result

    @staticmethod
    def _parse_wordline_response(response_text: str) -> dict:
        """
        Parse NNN|word response from Gemini.
        Returns dict {line_number: corrected_word}.
        """
        raw_lines = response_text.strip().split("\n")

        # Remove markdown fencing and stray tags
        cleaned = []
        for line in raw_lines:
            stripped = line.strip()
            if stripped.startswith("```"):
                continue
            if stripped.startswith("<") and stripped.endswith(">"):
                continue
            if stripped.startswith("---"):
                continue
            cleaned.append(stripped)

        # Trim trailing empty lines
        while cleaned and cleaned[-1] == "":
            cleaned.pop()

        # Parse numbered format: extract word after pipe
        edited_words = {}
        parse_errors = []
        for line in cleaned:
            if "|" in line:
                parts = line.split("|", 1)
                try:
                    num = int(parts[0].strip())
                    word = parts[1].strip() if len(parts) > 1 else ""
                    edited_words[num] = word
                except ValueError:
                    parse_errors.append(line)
            elif line.strip():
                parse_errors.append(line)

        if parse_errors:
            logger.warning(f"Wordline parse errors ({len(parse_errors)} lines):")
            for pe in parse_errors[:5]:
                logger.warning(f"  {pe}")

        if not edited_words:
            raise VerifierError("No NNN|word lines found in Gemini response")

        return edited_words

    @staticmethod
    def _rebuild_from_wordline(
        raw_words: list,
        edited_words: dict,
    ) -> tuple:
        """
        Rebuild verified JSON from raw Sonix words + Gemini NNN|word corrections.
        Timestamps and speakers come from Sonix (raw_words).
        Text comes from Gemini (edited_words).

        Returns (result_list, stats_dict).
        """
        result = []
        stats = {"unchanged": 0, "corrected": 0, "deleted": 0, "multi_word": 0, "missing": 0}

        for i, raw_w in enumerate(raw_words):
            entry = dict(raw_w)
            num = i + 1
            original_text = raw_w.get("word", "").strip()

            if num in edited_words:
                edited_text = edited_words[num]
                # Strip DELETETHISWORD from multi-word entries
                if "DELETETHISWORD" in edited_text and " " in edited_text:
                    parts = [p for p in edited_text.split() if p != "DELETETHISWORD"]
                    edited_text = " ".join(parts).strip()
                if edited_text == "DELETETHISWORD" or edited_text == "":
                    entry["word"] = ""
                    stats["deleted"] += 1
                elif " " in edited_text:
                    entry["word"] = edited_text
                    entry["_flag"] = "multi_word"
                    stats["multi_word"] += 1
                elif edited_text == original_text:
                    entry["word"] = edited_text
                    stats["unchanged"] += 1
                else:
                    entry["word"] = edited_text
                    stats["corrected"] += 1
            else:
                # Number not in response — keep original
                entry["word"] = original_text
                stats["missing"] += 1

            result.append(entry)

        return result, stats

    @staticmethod
    def _filter_duplicate_multiwords(
        result: list,
        raw_words: list,
    ) -> tuple:
        """
        Redistribute duplicate multi-word content to subsequent lines.

        When Gemini stuffs corrected words into one line (e.g. line 324 gets
        "систему хосписной или паллиативной помощи. Первым..."), detect if
        the extra words correspond to upcoming raw words. If so, redistribute
        them: keep parts[0] on current line, assign parts[1..N] to lines
        i+1, i+2, etc. — preserving Gemini's corrections (fixed endings,
        forms) while maintaining correct timestamp alignment.

        Returns (filtered_result, redistributed_count).
        """
        import re
        redistributed = 0

        for i, entry in enumerate(result):
            word = entry.get("word", "").strip()
            if " " not in word:
                continue

            parts = word.split()
            if len(parts) < 2:
                continue

            # Collect upcoming raw words (next N positions, where N = extra count + 2)
            extra = parts[1:]
            window = len(extra) + 2
            upcoming_raw = []
            for j in range(i + 1, min(i + 1 + window, len(raw_words))):
                raw_w = raw_words[j].get("word", "").strip().lower()
                raw_clean = re.sub(r'[^\w]', '', raw_w)
                upcoming_raw.append(raw_clean)

            if not upcoming_raw:
                continue

            # Count how many extra words match upcoming raw (with fuzzy window)
            match_count = 0
            for k, extra_word in enumerate(extra):
                extra_clean = re.sub(r'[^\w]', '', extra_word.lower())
                if not extra_clean:
                    continue
                for raw_clean in upcoming_raw[max(0, k-1):k+3]:
                    if extra_clean == raw_clean:
                        match_count += 1
                        break

            # If 2+ extra words match upcoming raw → it's duplication, redistribute
            if match_count >= 2:
                old_word = entry["word"]

                # Keep only first word on current line
                entry["word"] = parts[0]
                if "_flag" in entry:
                    del entry["_flag"]

                # Redistribute extra words to subsequent lines
                applied = 0
                for k, extra_word in enumerate(extra):
                    target_idx = i + 1 + k
                    if target_idx < len(result):
                        result[target_idx]["word"] = extra_word
                        applied += 1

                redistributed += 1
                logger.info(
                    f"Multi-word redistribute [{i+1}]: "
                    f'"{old_word}" → "{parts[0]}" + '
                    f"{applied} words applied to lines {i+2}..{i+1+applied}"
                )

        return result, redistributed

    @staticmethod
    def _align_wordline_response(
        raw_words: list,
        edited_words: dict,
    ) -> dict:
        """
        Detect and fix line shifts in Gemini's NNN|word response.

        When Gemini inserts an extra word (e.g. adds "а" at line 103 and shifts
        everything down), this method realigns the response back to the original
        line numbering by:
        1. Walking both sequences and finding "anchor" matches
        2. Folding inserted words into the previous line (appended with space)
        3. Returning a corrected edited_words dict

        Returns corrected edited_words dict (same format: {line_num: word}).
        """
        n = len(raw_words)
        if not edited_words:
            return edited_words

        # Build list of Gemini words in order
        gem_list = []
        for i in range(1, max(edited_words.keys()) + 1):
            gem_list.append(edited_words.get(i, ""))

        # Build list of raw words
        raw_list = [w.get("word", "").strip() for w in raw_words]

        # Quick check: is there even a shift?
        # Compare raw[i] vs gem[i] — if mostly matching, no shift
        match_count = 0
        for i in range(min(n, len(gem_list))):
            if raw_list[i] == gem_list[i]:
                match_count += 1
        match_ratio = match_count / n if n > 0 else 1.0

        if match_ratio > 0.9:
            # More than 90% exact match — no significant shift
            logger.info(
                f"Alignment check: {match_count}/{n} exact matches "
                f"({match_ratio:.0%}) — no shift detected"
            )
            return edited_words

        # Shift detected — try to realign using SequenceMatcher
        logger.warning(
            f"Alignment check: only {match_count}/{n} exact matches "
            f"({match_ratio:.0%}) — attempting realignment"
        )

        from difflib import SequenceMatcher

        # Use SequenceMatcher to find matching blocks between raw and gem
        matcher = SequenceMatcher(None, raw_list, gem_list, autojunk=False)
        opcodes = matcher.get_opcodes()

        # Build realigned dict: for each raw position, find the best gem word
        aligned = {}
        for tag, i1, i2, j1, j2 in opcodes:
            if tag == "equal":
                # Direct match — map 1:1
                for offset in range(i2 - i1):
                    raw_idx = i1 + offset
                    gem_idx = j1 + offset
                    aligned[raw_idx + 1] = gem_list[gem_idx]
            elif tag == "replace":
                # Words differ — map 1:1 where possible
                raw_span = i2 - i1
                gem_span = j2 - j1
                min_span = min(raw_span, gem_span)
                for offset in range(min_span):
                    raw_idx = i1 + offset
                    gem_idx = j1 + offset
                    aligned[raw_idx + 1] = gem_list[gem_idx]
                # Extra gem words → append to last mapped raw line
                if gem_span > raw_span:
                    last_raw = i2  # last raw index + 1
                    for extra_j in range(j1 + min_span, j2):
                        extra_word = gem_list[extra_j].strip()
                        if extra_word and extra_word != "DELETETHISWORD":
                            key = last_raw  # 1-indexed
                            if key in aligned:
                                aligned[key] = aligned[key] + " " + extra_word
                            else:
                                aligned[key] = raw_list[last_raw - 1] + " " + extra_word
                # Extra raw words → keep original
                if raw_span > gem_span:
                    for offset in range(min_span, raw_span):
                        raw_idx = i1 + offset
                        aligned[raw_idx + 1] = raw_list[raw_idx]
            elif tag == "insert":
                # Gemini inserted words not in raw — append to previous raw line
                prev_raw = i1  # 1-indexed previous raw position
                if prev_raw > 0:
                    for extra_j in range(j1, j2):
                        extra_word = gem_list[extra_j].strip()
                        if extra_word and extra_word != "DELETETHISWORD":
                            if prev_raw in aligned:
                                aligned[prev_raw] = aligned[prev_raw] + " " + extra_word
                            else:
                                aligned[prev_raw] = raw_list[prev_raw - 1] + " " + extra_word
            elif tag == "delete":
                # Raw words not in Gemini — keep original
                for offset in range(i2 - i1):
                    raw_idx = i1 + offset
                    aligned[raw_idx + 1] = raw_list[raw_idx]

        # Fill any gaps with original
        for i in range(1, n + 1):
            if i not in aligned:
                aligned[i] = raw_list[i - 1]

        # Log alignment stats
        new_match = sum(1 for i in range(n) if aligned.get(i+1, "") == raw_list[i])
        logger.info(
            f"Realignment complete: {new_match}/{n} exact matches "
            f"(was {match_count}/{n})"
        )

        return aligned

    @staticmethod
    def _compute_alignment_quality(
        raw_words: list,
        edited_words: dict,
    ) -> float:
        """
        Compute alignment quality score (0.0 to 1.0).
        Higher = better alignment. Used to decide if fallback is needed.

        Checks how well the Gemini response line numbers match the raw positions
        by comparing words at each position with a window of ±2.
        """
        n = len(raw_words)
        if not edited_words or n == 0:
            return 0.0

        # For each raw position, check if the Gemini word at that position
        # matches raw at same or nearby position (within ±2)
        aligned_count = 0
        for i in range(n):
            raw_word = raw_words[i].get("word", "").strip()
            gem_word = edited_words.get(i + 1, "")

            # Exact match at same position
            if gem_word == raw_word:
                aligned_count += 1
                continue

            # Check if gem_word matches raw at nearby positions (shift detection)
            found_nearby = False
            for offset in [-1, 1, -2, 2]:
                j = i + offset
                if 0 <= j < n:
                    nearby_raw = raw_words[j].get("word", "").strip()
                    if gem_word == nearby_raw:
                        found_nearby = True
                        break

            if found_nearby:
                aligned_count += 0.5  # partial credit for shifted match

        return aligned_count / n


    @staticmethod
    def _count_changes(original: list, verified: list) -> int:
        """Count how many words differ between original and verified transcripts."""
        changes = 0
        min_len = min(len(original), len(verified))

        for i in range(min_len):
            if original[i].get("word") != verified[i].get("word"):
                changes += 1

        # Words added or removed also count as changes
        changes += abs(len(original) - len(verified))

        return changes

    def verify_long(
        self,
        video_path: Path,
        raw_json_path: Path,
        prompt_path: Path,
        output_path: Path,
        total_duration: float,
        project_folder: Path,
        video_id: int,
        scenario_path: Optional[str] = None,
        on_status: Optional[Callable[[str], None]] = None,
        force: bool = False,
    ) -> dict:
        """
        Verify a long video by splitting at natural speech pauses,
        verifying each segment, and concatenating results.
        Supports resume: already-verified segments are skipped.

        Returns dict with keys: json_path, changes_count.
        """
        from app.services.video_splitter import (
            find_split_points, split_video, split_subtitles,
            merge_results, save_segments_meta, load_cached_segments,
            should_resplit, mark_segment_verified, cleanup_segments,
            reset_verified_flags, extract_segment_audio,
        )
        import os

        def _status(s: str):
            if on_status:
                on_status(s)

        # 1. Load prompt and raw subtitles
        prompt_template = self._load_prompt(prompt_path)

        with open(raw_json_path, "r", encoding="utf-8") as f:
            raw_data = json.load(f)
        logger.info(f"Long verify: loaded {len(raw_data)} words from RAW transcript")

        # 2. Read scenario (optional)
        scenario_text = ""
        if scenario_path:
            scenario_text = self._read_scenario(scenario_path)

        # 3. Determine segments directory
        segments_dir = project_folder / "segments" / str(video_id)

        # 4. Check cache — reuse segments if RAW hasn't changed
        needs_resplit = should_resplit(segments_dir, raw_json_path, video_id)
        if force and not needs_resplit:
            # Force retry: invalidate cache to re-split with relaxed rules
            logger.info("Force mode: invalidating segment cache")
            needs_resplit = True

        if needs_resplit:
            _status("splitting")

            # Clean old segments if any
            if segments_dir.exists():
                cleanup_segments(segments_dir)

            # Find split points at natural pauses
            split_pts = find_split_points(raw_data, total_duration, force=force)
            logger.info(f"Long verify: found {len(split_pts)} split points at pauses")

            # Split video with re-encoding
            segments = split_video(video_path, segments_dir, total_duration, split_pts)

            # Save metadata
            raw_mtime = os.path.getmtime(raw_json_path)
            save_segments_meta(
                segments_dir, video_id,
                str(raw_json_path), raw_mtime, segments
            )
        else:
            segments = load_cached_segments(segments_dir)
            logger.info(f"Long verify: reusing {len(segments)} cached segments")

            # Re-verify detection: if ALL segments already verified,
            # this is a re-verify (user clicked Verify again after "done").
            # Reset flags to re-process through Gemini, keep MP4 segments.
            if segments and all(s.verified for s in segments):
                logger.info("All segments already verified — re-verify mode, resetting flags")
                reset_verified_flags(segments_dir)
                segments = load_cached_segments(segments_dir)

        total_seg = len(segments)
        logger.info(f"Long verify: {total_seg} segments total")

        # 5. Verify each unverified segment (sequentially)
        coeff = DEFAULT_COEFF
        completed_duration = 0.0  # sum of durations of completed segments

        for seg in segments:
            seg_num = seg.index + 1
            seg_duration = seg.end - seg.start
            seg_start_ts = time.time()

            # Extended status: "verifying N/M|sub_step|seg_start_ts|coeff|total_dur|completed_dur"
            def _seg_status(sub_step: str):
                status = (
                    f"verifying {seg_num}/{total_seg}"
                    f"|{sub_step}"
                    f"|{seg_start_ts:.0f}"
                    f"|{coeff:.2f}"
                    f"|{total_duration:.1f}"
                    f"|{completed_duration:.1f}"
                )
                _status(status)

            if seg.verified:
                # Check that per-segment result file exists
                seg_result_path = segments_dir / f"seg_{seg.index:03d}_verified.json"
                if seg_result_path.exists():
                    logger.info(f"Segment {seg.index + 1}/{total_seg}: already verified, skipping")
                    completed_duration += seg_duration
                    continue

            _seg_status("uploading")
            logger.info(f"=== Segment {seg_num}/{total_seg}: {seg.start:.1f}s - {seg.end:.1f}s ===")

            # Slice subtitles for this segment
            seg_words = split_subtitles(raw_data, seg.start, seg.end)
            logger.info(f"Segment {seg_num}: {len(seg_words)} words")

            # Save raw slice for diagnostics
            seg_raw_path = segments_dir / f"seg_{seg.index:03d}_raw.json"
            with open(seg_raw_path, "w", encoding="utf-8") as f:
                json.dump(seg_words, f, ensure_ascii=False, indent=2)

            if not seg_words:
                logger.warning(f"Segment {seg_num}: no words, saving empty result")
                seg_result_path = segments_dir / f"seg_{seg.index:03d}_verified.json"
                with open(seg_result_path, "w", encoding="utf-8") as f:
                    json.dump([], f)
                mark_segment_verified(segments_dir, seg.index)
                completed_duration += seg_duration
                continue

            # Extract audio from video segment (cached)
            audio_path = extract_segment_audio(segments_dir / seg.file)

            # Build wordline prompt
            final_prompt = self._build_wordline_prompt(
                prompt_template, seg_words, scenario_text
            )

            # Verify segment with audio + wordline
            verified_words = self._verify_segment_wordline(
                audio_path=audio_path,
                prompt=final_prompt,
                seg_words=seg_words,
                seg_num=seg_num,
                total_seg=total_seg,
                on_sub_status=_seg_status,
            )

            # Update coefficient based on actual processing time
            real_time = time.time() - seg_start_ts
            if seg_duration > 0:
                coeff = real_time / seg_duration
                logger.info(f"Segment {seg_num}: coeff updated to {coeff:.2f} ({real_time:.0f}s / {seg_duration:.0f}s)")

            completed_duration += seg_duration

            # Save per-segment result immediately
            seg_result_path = segments_dir / f"seg_{seg.index:03d}_verified.json"
            with open(seg_result_path, "w", encoding="utf-8") as f:
                json.dump(verified_words, f, ensure_ascii=False, indent=2)
            logger.info(f"Segment {seg_num}: saved {len(verified_words)} words to {seg_result_path}")

            # Mark as verified in segments.json
            mark_segment_verified(segments_dir, seg.index)

        # 6. Merge all verified segment results
        _status("merging")
        segment_results = []
        segments = load_cached_segments(segments_dir)  # reload with verified flags
        for seg in segments:
            seg_result_path = segments_dir / f"seg_{seg.index:03d}_verified.json"
            with open(seg_result_path, "r", encoding="utf-8") as f:
                words = json.load(f)
            segment_results.append({"words": words, "start": seg.start})

        merged_data = merge_results(segment_results)
        logger.info(f"Long verify: merged {len(merged_data)} words from {total_seg} segments")

        # Merge words with duplicate start timestamps (can appear at segment boundaries)
        merged_data = merge_duplicate_starts(merged_data)

        # Remove phantom words (empty strings from Gemini: DELETETHISWORD)
        before_count = len(merged_data)
        merged_data = [w for w in merged_data if w.get("word", "").strip()]
        phantom_count = before_count - len(merged_data)
        if phantom_count:
            logger.info(f"Removed {phantom_count} phantom word(s) (empty strings)")

        # 7. Validate merged result
        is_valid, error_msg = validate_transcript_json(merged_data)
        if not is_valid:
            raise VerifierError(f"Merged transcript invalid: {error_msg}")

        # 8. Count changes
        changes = self._count_changes(raw_data, merged_data)
        logger.info(f"Long verify complete: {changes} word(s) changed")

        # 9. Save final result
        output_path.parent.mkdir(exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(merged_data, f, ensure_ascii=False, indent=2)
        logger.info(f"Verified transcript saved to: {output_path}")

        return {
            "json_path": str(output_path),
            "changes_count": changes,
        }

    def _run_with_timeout(self, fn, timeout_sec: float, label: str):
        """Run a blocking function with a timeout using a thread pool."""
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(fn)
        try:
            return future.result(timeout=timeout_sec)
        except FuturesTimeoutError:
            pool.shutdown(wait=False, cancel_futures=True)
            raise VerifierError(f"{label}: timeout after {timeout_sec:.0f}s")
        finally:
            pool.shutdown(wait=False)

    def _verify_segment_wordline(
        self,
        audio_path: Path,
        prompt: str,
        seg_words: list,
        seg_num: int,
        total_seg: int,
        on_sub_status: Optional[Callable[[str], None]] = None,
    ) -> list:
        """Verify a single segment using audio + NNN|word format.

        Pipeline per segment:
          1. Call Flash model → parse → align → check quality
          2. If quality < 0.3 after alignment → fallback to Pro model
          3. Rebuild JSON with Sonix timestamps

        Retry logic:
          - 429: STOP (raise immediately for manual retry)
          - 5xx/timeout/parse error: 1 additional attempt per model
          - All other errors: STOP
        """
        seg_label = f"Seg {seg_num}/{total_seg}"
        word_count = len(seg_words)

        # ── Try Flash first ──
        logger.info(f"{seg_label}: starting with {MODEL}")
        edited_words = self._call_model_for_segment(
            audio_path, prompt, seg_words, seg_num, total_seg,
            model_name=MODEL, on_sub_status=on_sub_status,
        )

        # ── Alignment check + correction ──
        quality_before = self._compute_alignment_quality(seg_words, edited_words)
        logger.info(f"{seg_label}: alignment quality (raw) = {quality_before:.2f}")

        if quality_before < 0.5:
            edited_words = self._align_wordline_response(seg_words, edited_words)
            quality_after = self._compute_alignment_quality(seg_words, edited_words)
            logger.info(f"{seg_label}: alignment quality (after fix) = {quality_after:.2f}")
        else:
            quality_after = quality_before

        # ── Fallback to Pro if still bad ──
        if quality_after < 0.3:
            logger.warning(
                f"{seg_label}: alignment quality {quality_after:.2f} too low, "
                f"falling back to {FALLBACK_MODEL}"
            )
            if on_sub_status:
                on_sub_status("fallback")

            edited_words = self._call_model_for_segment(
                audio_path, prompt, seg_words, seg_num, total_seg,
                model_name=FALLBACK_MODEL, on_sub_status=on_sub_status,
            )

            quality_pro = self._compute_alignment_quality(seg_words, edited_words)
            logger.info(f"{seg_label}: Pro alignment quality (raw) = {quality_pro:.2f}")

            if quality_pro < 0.5:
                edited_words = self._align_wordline_response(seg_words, edited_words)
                quality_pro_fixed = self._compute_alignment_quality(seg_words, edited_words)
                logger.info(
                    f"{seg_label}: Pro alignment quality (after fix) = {quality_pro_fixed:.2f}"
                )

        # ── Rebuild JSON with Sonix timestamps ──
        verified_words, stats = self._rebuild_from_wordline(seg_words, edited_words)
        logger.info(
            f"{seg_label}: rebuilt {len(verified_words)} words "
            f"(corrected={stats['corrected']}, deleted={stats['deleted']}, "
            f"multi={stats['multi_word']}, missing={stats['missing']})"
        )

        # ── Filter duplicate multi-word entries ──
        verified_words, dedup_count = self._filter_duplicate_multiwords(
            verified_words, seg_words
        )
        if dedup_count > 0:
            logger.info(
                f"{seg_label}: removed {dedup_count} duplicate multi-word entries"
            )

        return verified_words

    def _call_model_for_segment(
        self,
        audio_path: Path,
        prompt: str,
        seg_words: list,
        seg_num: int,
        total_seg: int,
        model_name: str,
        on_sub_status: Optional[Callable[[str], None]] = None,
    ) -> dict:
        """Call a specific model for one segment. Returns edited_words dict.

        Handles upload, wait, model call, parse. Retries once on 5xx/timeout.
        """
        max_attempts = 2
        last_error = None
        seg_label = f"Seg {seg_num}/{total_seg}"
        file_size_kb = audio_path.stat().st_size / 1024
        word_count = len(seg_words)

        for attempt in range(max_attempts):
            uploaded_file = None
            try:
                # ── Upload audio ──
                if on_sub_status:
                    on_sub_status("uploading")
                logger.info(
                    f"{seg_label}: uploading audio ({file_size_kb:.0f} KB, "
                    f"{model_name}, attempt {attempt + 1})"
                )
                t0 = time.time()
                uploaded_file = self._run_with_timeout(
                    lambda: self.client.files.upload(file=str(audio_path)),
                    UPLOAD_TIMEOUT,
                    f"{seg_label}: upload ({file_size_kb:.0f} KB)",
                )
                logger.info(f"{seg_label}: uploaded in {time.time() - t0:.0f}s")

                # ── Wait for ACTIVE ──
                if on_sub_status:
                    on_sub_status("processing")
                uploaded_file = self._wait_for_active(
                    uploaded_file, seg_label=f"{seg_label}: "
                )

                # ── Model call ──
                if on_sub_status:
                    on_sub_status("verifying")
                logger.info(f"{seg_label}: calling model {model_name}")
                t0 = time.time()
                # Capture model_name and uploaded_file in closure
                _model = model_name
                _file = uploaded_file
                response = self._run_with_timeout(
                    lambda: self.client.models.generate_content(
                        model=_model,
                        contents=[_file, prompt],
                        config={
                            "max_output_tokens": MAX_OUTPUT_TOKENS,
                            "safety_settings": SAFETY_OFF,
                        },
                    ),
                    MODEL_TIMEOUT,
                    f"{seg_label}: model call ({model_name})",
                )
                response_text = response.text
                if not response_text:
                    diag = []
                    try:
                        if hasattr(response, 'candidates') and response.candidates:
                            for i, c in enumerate(response.candidates):
                                diag.append(
                                    f"candidate[{i}]: finish_reason="
                                    f"{getattr(c, 'finish_reason', '?')}"
                                )
                                if hasattr(c, 'safety_ratings'):
                                    for sr in c.safety_ratings:
                                        diag.append(
                                            f"  safety: {sr.category}={sr.probability}"
                                        )
                        if hasattr(response, 'prompt_feedback'):
                            diag.append(f"prompt_feedback={response.prompt_feedback}")
                    except Exception:
                        pass
                    diag_str = "; ".join(diag) if diag else "no diagnostics available"
                    logger.error(f"{seg_label}: empty response — {diag_str}")
                    raise VerifierError(
                        f"{seg_label}: model returned empty response ({diag_str})"
                    )
                logger.info(
                    f"{seg_label}: response {len(response_text)} chars "
                    f"in {time.time() - t0:.0f}s ({model_name})"
                )

                # Save raw response for debugging
                suffix = "" if model_name == MODEL else "_pro"
                raw_path = (
                    audio_path.parent
                    / f"seg_{seg_num - 1:03d}_wordline_response{suffix}.txt"
                )
                raw_path.write_text(response_text, encoding="utf-8")

                # ── Parse NNN|word response ──
                if on_sub_status:
                    on_sub_status("parsing")
                edited_words = self._parse_wordline_response(response_text)
                logger.info(
                    f"{seg_label}: parsed {len(edited_words)} entries "
                    f"(expected {word_count}, model={model_name})"
                )

                # Check line count match
                coverage = len(edited_words) / word_count if word_count > 0 else 1.0
                if coverage < 0.5:
                    # Severely truncated — hard error, never accept
                    logger.error(
                        f"{seg_label}: TRUNCATED response — "
                        f"got {len(edited_words)}/{word_count} lines "
                        f"({coverage:.0%} coverage)"
                    )
                    raise VerifierError(
                        f"{seg_label}: truncated response "
                        f"({len(edited_words)}/{word_count} lines, "
                        f"{coverage:.0%} coverage)"
                    )
                elif len(edited_words) != word_count:
                    logger.warning(
                        f"{seg_label}: entry count mismatch — "
                        f"expected {word_count}, got {len(edited_words)}"
                    )
                    if attempt < max_attempts - 1:
                        raise VerifierError(
                            f"{seg_label}: line count mismatch "
                            f"({len(edited_words)} vs {word_count})"
                        )

                return edited_words

            except Exception as e:
                last_error = e
                error_str = str(e)

                if _is_429_error(e):
                    logger.error(f"{seg_label}: 429 rate limit — stopping")
                    raise VerifierError(
                        f"{seg_label}: API rate limit (429). "
                        f"Please wait and retry."
                    ) from e

                if _is_client_error(e):
                    logger.error(f"{seg_label}: client error — {error_str}")
                    raise VerifierError(f"{seg_label}: {error_str}") from e

                if attempt < max_attempts - 1:
                    wait_secs = 10
                    logger.warning(
                        f"{seg_label}: retryable error (attempt {attempt + 1}), "
                        f"waiting {wait_secs}s: {error_str}"
                    )
                    time.sleep(wait_secs)
                    continue

            finally:
                if uploaded_file:
                    try:
                        self.client.files.delete(name=uploaded_file.name)
                    except Exception:
                        pass

        raise VerifierError(
            f"{seg_label}: failed after {max_attempts} attempts "
            f"({model_name}): {last_error}"
        )




def _is_429_error(e: Exception) -> bool:
    """Check if exception is a 429 rate limit error."""
    error_str = str(e).lower()
    if "429" in error_str:
        return True
    if "resource_exhausted" in error_str:
        return True
    if "quota" in error_str:
        return True
    return False


def _is_client_error(e: Exception) -> bool:
    """Check if exception is a non-retryable client error (400/403)."""
    error_str = str(e)
    if "400" in error_str and "bad request" in error_str.lower():
        return True
    if "403" in error_str and ("forbidden" in error_str.lower() or "permission" in error_str.lower()):
        return True
    return False

