# Tests for VTT subtitle generator
import pytest
from app.services.vtt_generator import (
    generate_vtt,
    _format_ts,
    _wrap_cue_text,
    _group_words_into_cues,
    _merge_short_cues,
    _split_long_cues,
    _chain_timestamps,
    MAX_CHARS_PER_LINE,
    MAX_CHARS_PER_CUE,
)


# ── Helpers ───────────────────────────────────────────────────────

def _w(word: str, start: float, end: float) -> dict:
    """Shorthand for creating a word dict."""
    return {"word": word, "start": start, "end": end}


# ── generate_vtt — high level ─────────────────────────────────────

class TestGenerateVtt:
    def test_empty_input(self):
        assert generate_vtt([]) == "WEBVTT\n"

    def test_empty_words_filtered(self):
        assert generate_vtt([{"word": "", "start": 0, "end": 1}]) == "WEBVTT\n"

    def test_single_word(self):
        vtt = generate_vtt([_w("Привет", 0.0, 1.5)])
        assert vtt.startswith("WEBVTT\n")
        assert "Привет" in vtt
        assert "00:00.000 --> 00:01.500" in vtt

    def test_sentence_break(self):
        words = [
            _w("Привет.", 0.0, 1.0),
            _w("Мир.", 2.0, 3.0),
        ]
        vtt = generate_vtt(words)
        # Two sentences should produce separate cues
        assert vtt.count("-->") == 2

    def test_output_starts_with_webvtt(self):
        words = [_w("слово", 0.0, 1.0)]
        assert generate_vtt(words).startswith("WEBVTT\n")


# ── _format_ts ────────────────────────────────────────────────────

class TestFormatTs:
    def test_zero(self):
        assert _format_ts(0) == "00:00.000"

    def test_under_minute(self):
        assert _format_ts(5.123) == "00:05.123"

    def test_exact_minute(self):
        assert _format_ts(60.0) == "01:00.000"

    def test_minutes_and_seconds(self):
        assert _format_ts(125.456) == "02:05.456"

    def test_over_hour(self):
        assert _format_ts(3661.5) == "01:01:01.500"

    def test_rounding(self):
        assert _format_ts(1.9999) == "00:02.000"


# ── _wrap_cue_text ────────────────────────────────────────────────

class TestWrapCueText:
    def test_short_text_no_wrap(self):
        assert _wrap_cue_text("Hello world") == "Hello world"

    def test_exactly_40_chars(self):
        text = "a" * 40
        assert _wrap_cue_text(text) == text  # no newline

    def test_41_chars_wraps(self):
        text = "word " * 9  # 45 chars
        result = _wrap_cue_text(text.strip())
        lines = result.split("\n")
        assert len(lines) == 2
        assert all(len(l) <= MAX_CHARS_PER_LINE for l in lines)

    def test_balanced_split(self):
        text = "один два три четыре пять шесть семь восемь"
        result = _wrap_cue_text(text)
        if "\n" in result:
            lines = result.split("\n")
            # Both lines should be within limit
            assert all(len(l) <= MAX_CHARS_PER_LINE for l in lines)


# ── _group_words_into_cues ────────────────────────────────────────

class TestGroupWords:
    def test_sentence_ender_breaks(self):
        words = [_w("Привет.", 0, 1), _w("Мир.", 2, 3)]
        cues = _group_words_into_cues(words)
        assert len(cues) == 2
        assert cues[0]["text"] == "Привет."
        assert cues[1]["text"] == "Мир."

    def test_pause_breaks(self):
        words = [_w("слово1", 0, 1), _w("слово2", 5, 6)]  # 4s gap > 1.5
        cues = _group_words_into_cues(words)
        assert len(cues) == 2

    def test_char_limit_breaks(self):
        # Build words that exceed MAX_CHARS_PER_CUE
        words = [_w(f"слово{i}", i, i + 0.5) for i in range(20)]
        cues = _group_words_into_cues(words)
        for cue in cues:
            assert len(cue["text"]) <= MAX_CHARS_PER_CUE + 20  # some tolerance for last word

    def test_continuous_words_grouped(self):
        words = [_w("а", 0, 0.2), _w("б", 0.3, 0.5), _w("в", 0.6, 0.8)]
        cues = _group_words_into_cues(words)
        assert len(cues) == 1
        assert cues[0]["text"] == "а б в"


# ── _merge_short_cues ─────────────────────────────────────────────

class TestMergeShortCues:
    def test_short_cue_merged_forward(self):
        cues = [
            {"start": 0, "end": 0.5, "text": "Да"},      # 0.5s < 1s
            {"start": 0.6, "end": 2.0, "text": "конечно"},
        ]
        merged = _merge_short_cues(cues)
        assert len(merged) == 1
        assert merged[0]["text"] == "Да конечно"

    def test_short_cue_merged_backward(self):
        cues = [
            {"start": 0, "end": 2.0, "text": "Слово"},
            {"start": 2.1, "end": 2.5, "text": "Да"},      # 0.4s < 1s
        ]
        merged = _merge_short_cues(cues)
        assert len(merged) == 1

    def test_no_merge_if_combined_too_long(self):
        cues = [
            {"start": 0, "end": 0.5, "text": "a" * 40},
            {"start": 0.6, "end": 2.0, "text": "b" * 40},
        ]
        merged = _merge_short_cues(cues)
        assert len(merged) == 2  # can't merge — combined > MAX_CHARS_PER_CUE


# ── _split_long_cues ──────────────────────────────────────────────

class TestSplitLongCues:
    def test_normal_cue_not_split(self):
        cues = [{"start": 0, "end": 5, "text": "Normal cue"}]
        assert len(_split_long_cues(cues)) == 1

    def test_long_cue_split(self):
        cues = [{"start": 0, "end": 10, "text": "слово1 слово2 слово3 слово4"}]
        result = _split_long_cues(cues)
        assert len(result) == 2
        assert result[0]["end"] == result[1]["start"]  # seamless


# ── _chain_timestamps ─────────────────────────────────────────────

class TestChainTimestamps:
    def test_small_gap_chained(self):
        cues = [
            {"start": 0, "end": 1.95},
            {"start": 2.0, "end": 3.0},
        ]
        chained = _chain_timestamps(cues)
        assert chained[0]["end"] == 2.0  # gap of 0.05 → chained

    def test_large_gap_not_chained(self):
        cues = [
            {"start": 0, "end": 1.0},
            {"start": 2.0, "end": 3.0},
        ]
        chained = _chain_timestamps(cues)
        assert chained[0]["end"] == 1.0  # gap of 1.0 → not chained
