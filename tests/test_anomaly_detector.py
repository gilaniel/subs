"""Tests for anomaly detector service."""
import pytest
from app.services.anomaly_detector import detect_anomalies, _is_substantial_change


class TestSubstantialChange:
    """Tests for the _is_substantial_change filter."""

    def test_identical_words(self):
        assert _is_substantial_change("привет", "привет") is False

    def test_punctuation_only(self):
        """Adding a comma is not substantial."""
        assert _is_substantial_change("привет", "привет,") is False

    def test_ending_change(self):
        """Russian ending change (last 2 chars) is not substantial."""
        assert _is_substantial_change("красивой", "красивый") is False
        assert _is_substantial_change("большого", "большому") is False

    def test_substantial_change(self):
        """Core word changed — IS substantial."""
        assert _is_substantial_change("возвращамся", "возвращаемся") is True

    def test_completely_different(self):
        assert _is_substantial_change("кошка", "собака") is True

    def test_empty_to_word(self):
        assert _is_substantial_change("", "слово") is True

    def test_word_to_empty(self):
        assert _is_substantial_change("слово", "") is True

    def test_short_word_change(self):
        """Short words (<=2 chars) — any change is substantial."""
        assert _is_substantial_change("да", "но") is True


class TestDetectAnomalies:
    """Tests for the main detect_anomalies function."""

    def test_empty_input(self):
        assert detect_anomalies([]) == []

    def test_zero_duration(self):
        words = [{"start": 1.0, "end": 1.0, "word": "test"}]
        result = detect_anomalies(words)
        assert len(result) == 1
        assert result[0]["type"] == "zero_duration"
        assert result[0]["severity"] == "error"

    def test_negative_duration(self):
        words = [{"start": 2.0, "end": 1.0, "word": "test"}]
        result = detect_anomalies(words)
        assert len(result) == 1
        assert result[0]["type"] == "zero_duration"

    def test_high_cps(self):
        # 10 chars in 0.01 seconds = CPS 1000
        words = [{"start": 1.0, "end": 1.01, "word": "abcdefghij"}]
        result = detect_anomalies(words)
        assert any(a["type"] == "high_cps" for a in result)

    def test_normal_cps_no_anomaly(self):
        # 5 chars in 1 second = CPS 5
        words = [{"start": 1.0, "end": 2.0, "word": "hello"}]
        result = detect_anomalies(words)
        assert len(result) == 0

    def test_multi_word(self):
        words = [{"start": 1.0, "end": 2.0, "word": "hello world"}]
        result = detect_anomalies(words)
        assert len(result) == 1
        assert result[0]["type"] == "multi_word"
        assert result[0]["severity"] == "attention"

    def test_duplicate_start(self):
        words = [
            {"start": 1.0, "end": 1.5, "word": "hello"},
            {"start": 1.0, "end": 2.0, "word": "world"},
        ]
        result = detect_anomalies(words)
        assert any(a["type"] == "duplicate_start" for a in result)

    def test_word_corrected_substantial(self):
        verified = [{"start": 1.0, "end": 2.0, "word": "возвращаемся"}]
        raw = [{"start": 1.0, "end": 2.0, "word": "возвращамся"}]
        result = detect_anomalies(verified, raw)
        assert any(a["type"] == "word_corrected" for a in result)

    def test_word_corrected_trivial_ignored(self):
        """Ending-only change should NOT produce an anomaly."""
        verified = [{"start": 1.0, "end": 2.0, "word": "красивый"}]
        raw = [{"start": 1.0, "end": 2.0, "word": "красивой"}]
        result = detect_anomalies(verified, raw)
        assert not any(a["type"] == "word_corrected" for a in result)

    def test_empty_words_skipped(self):
        words = [{"start": 1.0, "end": 2.0, "word": ""}]
        result = detect_anomalies(words)
        assert len(result) == 0

    def test_sorted_by_start(self):
        words = [
            {"start": 5.0, "end": 5.0, "word": "late"},
            {"start": 1.0, "end": 1.0, "word": "early"},
        ]
        result = detect_anomalies(words)
        assert result[0]["start"] <= result[-1]["start"]
