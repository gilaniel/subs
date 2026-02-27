# Tests for Video Splitter — pause-based segmentation v3
import pytest
import json
import os
from pathlib import Path

from app.services.video_splitter import (
    find_split_points, split_subtitles, merge_results,
    save_segments_meta, load_segments_meta, load_cached_segments,
    should_resplit, mark_segment_verified, reset_verified_flags,
    extract_segment_audio,
    Segment, MAX_SEGMENT_SEC, MIN_SPLIT_SEC, MIN_PAUSE_SEC,
)
from unittest.mock import patch, MagicMock


# ============================================================
# find_split_points tests
# ============================================================

class TestFindSplitPoints:
    """Tests for finding split points at natural pauses."""

    def _make_words(self, timestamps):
        """Helper: create word list from (start, end) tuples."""
        return [
            {"word": f"w{i}", "start": s, "end": e, "speaker": "A", "type": "word"}
            for i, (s, e) in enumerate(timestamps)
        ]

    def test_short_video_no_splits(self):
        """Video shorter than 10 minutes -> no split points."""
        words = self._make_words([(0, 1), (2, 3), (100, 101)])
        result = find_split_points(words, total_duration=500)
        assert result == []

    def test_exactly_10min_no_splits(self):
        """Video exactly 10 minutes -> no split points needed."""
        words = self._make_words([(0, 1), (100, 101), (599, 600)])
        result = find_split_points(words, total_duration=600)
        assert result == []

    def test_finds_pause_near_10min(self):
        """Should find pause >3s near the 10-minute mark, scanning backward."""
        # Dense words with <3s gaps, plus one 5s pause at 571-576
        words = self._make_words(
            [(i*3, i*3+1) for i in range(191)]  # 0,1  3,4  6,7 ... 570,571
            + [(576, 577)]  # 5s gap here (571->576)
            + [(i*3+579, i*3+580) for i in range(50)]  # 579+ dense
        )
        result = find_split_points(words, total_duration=800)
        assert len(result) >= 1
        assert result[0] == pytest.approx(573.5, abs=0.1)

    def test_prefers_closest_to_10min(self):
        """When multiple pauses >3s, take the one closest to 10 minutes (first from top)."""
        # Dense words with two intentional pauses: at 500-504 and 579-583
        words = self._make_words(
            [(i*3, i*3+1) for i in range(167)]  # 0..500 (end=500)
            + [(504, 505)]  # 4s gap at 500->504
            + [(i*3+507, i*3+508) for i in range(24)]  # 507..579 (end=579)
            + [(583, 584)]  # 4s gap at 579->583
            + [(i*3+586, i*3+587) for i in range(60)]  # 586+ dense
        )
        result = find_split_points(words, total_duration=800)
        assert len(result) >= 1
        # Should pick pause closest to 600
        assert result[0] == pytest.approx(581.0, abs=1.0)

    def test_no_pause_raises_error(self):
        """No pause >3s in search window -> RuntimeError."""
        # All words tightly packed with 1s gaps (< 3s)
        words = self._make_words([(i * 2, i * 2 + 1) for i in range(800)])
        with pytest.raises(RuntimeError, match="No pause"):
            find_split_points(words, total_duration=1800)

    def test_force_uses_1s_pause(self):
        """Force mode: falls back to >=1s pauses."""
        # 1s gaps everywhere (no 3s pauses) — normal fails, force succeeds
        words = self._make_words([(i * 2, i * 2 + 1) for i in range(1200)])
        result = find_split_points(words, total_duration=2500, force=True)
        assert len(result) >= 1

    def test_force_uses_max_gap(self):
        """Force mode: falls back to max gap when no >=1s pause."""
        # 0.5s gaps everywhere — no 1s pause either
        words = self._make_words([(i, i + 0.5) for i in range(0, 2000)])
        result = find_split_points(words, total_duration=2100, force=True)
        assert len(result) >= 1

    def test_force_still_fails_no_gaps(self):
        """Force mode: still raises if literally zero gaps (back-to-back words)."""
        words = self._make_words([(i * 2, i * 2 + 2) for i in range(800)])
        with pytest.raises(RuntimeError, match="No pause"):
            find_split_points(words, total_duration=1800, force=True)
    def test_multiple_splits(self):
        """30-min video should produce multiple split points."""
        # Words every 50s, with a 5s pause every ~550s
        words = []
        t = 0
        for i in range(36):  # 36 words over 1800s
            words.append({"word": f"w{i}", "start": t, "end": t + 1,
                          "speaker": "A", "type": "word"})
            t += 50
        # Insert pauses > 3s near target split points
        # Near 550: insert 4s gap
        words_with_pauses = []
        for i, w in enumerate(words):
            words_with_pauses.append(w)
            # After words near 500s and 1050s, insert extra pause
        # Simpler approach: words with natural 50s gaps already exceed 3s
        result = find_split_points(words, total_duration=1800)
        assert len(result) >= 2  # 1800/600 ≈ 3 segments -> at least 2 splits

    def test_split_points_sorted(self):
        """All split points should be in ascending order."""
        # Words every 50s with 4s gaps (all > 3s)
        words = self._make_words([(i * 50, i * 50 + 1) for i in range(60)])
        result = find_split_points(words, total_duration=3000)
        assert result == sorted(result)

    def test_remainder_under_10min_not_split(self):
        """If remainder after last split is <=10 min, no additional split."""
        # 15-min video: should split once, remainder ~7min
        words = self._make_words([
            (0, 1), (100, 101), (300, 301),
            (548, 549),  # word ends at 549
            # GAP: 549 -> 553 = 4s pause
            (553, 554),
            (650, 651), (800, 801), (899, 900),
        ])
        result = find_split_points(words, total_duration=900)
        assert len(result) == 1  # only one split, remainder fits


# ============================================================
# split_subtitles tests
# ============================================================

class TestSplitSubtitles:
    """Tests for subtitle slicing by time range (clean cut)."""

    def _make_words(self, pairs):
        return [
            {"word": f"w{i}", "start": s, "end": e, "speaker": "A", "type": "word"}
            for i, (s, e) in enumerate(pairs)
        ]

    def test_full_range(self):
        words = self._make_words([(0, 1), (2, 3), (4, 5)])
        result = split_subtitles(words, 0, 10)
        assert len(result) == 3

    def test_partial_range(self):
        words = self._make_words([(0, 1), (5, 6), (10, 11)])
        result = split_subtitles(words, 4, 8)
        assert len(result) == 1
        assert result[0]["word"] == "w1"

    def test_timestamp_adjustment(self):
        words = self._make_words([(10, 11), (15, 16)])
        result = split_subtitles(words, 10, 20)
        assert result[0]["start"] == 0.0
        assert result[0]["end"] == 1.0
        assert result[1]["start"] == 5.0

    def test_empty_range(self):
        words = self._make_words([(0, 1), (2, 3)])
        result = split_subtitles(words, 10, 20)
        assert result == []

    def test_preserves_all_fields(self):
        words = [{"word": "test", "start": 5, "end": 6, "speaker": "B", "type": "punctuation"}]
        result = split_subtitles(words, 0, 10)
        assert result[0]["word"] == "test"
        assert result[0]["speaker"] == "B"


# ============================================================
# merge_results tests
# ============================================================

class TestMergeResults:
    """Tests for merging segment results (simple concat with offset)."""

    def _make_words(self, pairs):
        return [
            {"word": f"w{i}", "start": s, "end": e, "speaker": "A", "type": "word"}
            for i, (s, e) in enumerate(pairs)
        ]

    def test_single_segment(self):
        words = self._make_words([(0, 1), (5, 6)])
        result = merge_results([{"words": words, "start": 0.0}])
        assert len(result) == 2
        assert result[0]["start"] == 0
        assert result[1]["start"] == 5

    def test_two_segments_offset(self):
        words0 = self._make_words([(0, 1), (100, 101)])
        words1 = self._make_words([(0, 1), (200, 201)])
        result = merge_results([
            {"words": words0, "start": 0.0},
            {"words": words1, "start": 540.0},
        ])
        assert len(result) == 4
        # Segment 1 words offset by 540
        assert result[2]["start"] == 540
        assert result[3]["start"] == 740

    def test_sorted_by_start(self):
        words0 = self._make_words([(10, 11), (200, 201)])
        words1 = self._make_words([(50, 51)])
        result = merge_results([
            {"words": words0, "start": 0.0},
            {"words": words1, "start": 300.0},
        ])
        starts = [w["start"] for w in result]
        assert starts == sorted(starts)

    def test_empty_segment_skipped(self):
        words0 = self._make_words([(0, 1)])
        result = merge_results([
            {"words": words0, "start": 0.0},
            {"words": [], "start": 540.0},
        ])
        assert len(result) == 1


# ============================================================
# segments.json persistence tests
# ============================================================

class TestSegmentsPersistence:
    """Tests for segments.json save/load/cache."""

    def test_save_and_load(self, tmp_path):
        segments = [
            Segment(index=0, file="seg_000.mp4", start=0.0, end=524.0),
            Segment(index=1, file="seg_001.mp4", start=524.0, end=1000.0),
        ]
        save_segments_meta(tmp_path, video_id=42, raw_path="output/raw.json",
                           raw_mtime=1739265600.0, segments=segments)

        meta = load_segments_meta(tmp_path)
        assert meta is not None
        assert meta["video_id"] == 42
        assert len(meta["segments"]) == 2
        assert meta["segments"][0]["file"] == "seg_000.mp4"
        assert meta["segments"][1]["verified"] == False

    def test_load_missing_returns_none(self, tmp_path):
        assert load_segments_meta(tmp_path) is None

    def test_load_cached_segments(self, tmp_path):
        segments = [
            Segment(index=0, file="seg_000.mp4", start=0.0, end=500.0, verified=True),
            Segment(index=1, file="seg_001.mp4", start=500.0, end=1000.0, verified=False),
        ]
        save_segments_meta(tmp_path, video_id=1, raw_path="r.json",
                           raw_mtime=100.0, segments=segments)

        loaded = load_cached_segments(tmp_path)
        assert len(loaded) == 2
        assert loaded[0].verified == True
        assert loaded[1].verified == False

    def test_mark_segment_verified(self, tmp_path):
        segments = [
            Segment(index=0, file="seg_000.mp4", start=0.0, end=500.0),
            Segment(index=1, file="seg_001.mp4", start=500.0, end=1000.0),
        ]
        save_segments_meta(tmp_path, video_id=1, raw_path="r.json",
                           raw_mtime=100.0, segments=segments)

        mark_segment_verified(tmp_path, 0)

        meta = load_segments_meta(tmp_path)
        assert meta["segments"][0]["verified"] == True
        assert meta["segments"][1]["verified"] == False

    def test_reset_verified_flags(self, tmp_path):
        """Reset all verified flags and delete result files."""
        segments = [
            Segment(index=0, file="seg_000.mp4", start=0.0, end=500.0, verified=True),
            Segment(index=1, file="seg_001.mp4", start=500.0, end=1000.0, verified=True),
        ]
        save_segments_meta(tmp_path, video_id=1, raw_path="r.json",
                           raw_mtime=100.0, segments=segments)
        # Create per-segment verified result files
        (tmp_path / "seg_000_verified.json").write_text('{}')
        (tmp_path / "seg_001_verified.json").write_text('{}')

        reset_verified_flags(tmp_path)

        meta = load_segments_meta(tmp_path)
        assert meta["segments"][0]["verified"] == False
        assert meta["segments"][1]["verified"] == False
        assert not (tmp_path / "seg_000_verified.json").exists()
        assert not (tmp_path / "seg_001_verified.json").exists()


class TestShouldResplit:
    """Tests for cache invalidation logic."""

    def _setup_cache(self, tmp_path, raw_path, video_id=1):
        """Create a valid cache with matching mtime."""
        raw_file = Path(raw_path)
        raw_file.parent.mkdir(parents=True, exist_ok=True)
        raw_file.write_text('[]', encoding='utf-8')

        segments = [
            Segment(index=0, file="seg_000.mp4", start=0.0, end=500.0),
        ]
        # Create the segment file so it exists
        seg_dir = tmp_path / "segments"
        seg_dir.mkdir(exist_ok=True)
        (seg_dir / "seg_000.mp4").write_bytes(b"fake")

        raw_mtime = os.path.getmtime(raw_file)
        save_segments_meta(seg_dir, video_id=video_id, raw_path=str(raw_file),
                           raw_mtime=raw_mtime, segments=segments)
        return seg_dir, raw_file

    def test_no_cache_needs_split(self, tmp_path):
        raw_file = tmp_path / "raw.json"
        raw_file.write_text('[]')
        seg_dir = tmp_path / "segments"
        assert should_resplit(seg_dir, raw_file, video_id=1) == True

    def test_valid_cache_no_resplit(self, tmp_path):
        seg_dir, raw_file = self._setup_cache(tmp_path, str(tmp_path / "raw.json"))
        assert should_resplit(seg_dir, raw_file, video_id=1) == False

    def test_mtime_changed_needs_resplit(self, tmp_path):
        seg_dir, raw_file = self._setup_cache(tmp_path, str(tmp_path / "raw.json"))
        # Modify raw file -> mtime changes
        import time
        time.sleep(0.1)
        raw_file.write_text('[{"word": "new"}]')
        assert should_resplit(seg_dir, raw_file, video_id=1) == True

    def test_wrong_video_id_needs_resplit(self, tmp_path):
        seg_dir, raw_file = self._setup_cache(tmp_path, str(tmp_path / "raw.json"), video_id=1)
        assert should_resplit(seg_dir, raw_file, video_id=99) == True

    def test_missing_segment_file_needs_resplit(self, tmp_path):
        seg_dir, raw_file = self._setup_cache(tmp_path, str(tmp_path / "raw.json"))
        # Delete segment file
        (seg_dir / "seg_000.mp4").unlink()
        assert should_resplit(seg_dir, raw_file, video_id=1) == True


# ============================================================
# extract_segment_audio tests
# ============================================================

class TestExtractSegmentAudio:
    """Tests for extract_segment_audio (FFmpeg mocked)"""

    @patch("app.services.video_splitter.subprocess.run")
    @patch("app.services.video_splitter.get_settings")
    def test_extracts_audio_creates_m4a(self, mock_settings, mock_run, tmp_path):
        """Should produce .m4a alongside .mp4 and call FFmpeg"""
        mock_settings.return_value.ffmpeg_path = "ffmpeg"
        mock_run.return_value = MagicMock(returncode=0, stderr="")

        seg = tmp_path / "seg_000.mp4"
        seg.write_text("fake video")
        expected_audio = tmp_path / "seg_000.m4a"

        # Simulate FFmpeg creating the file
        def fake_run(cmd, **kwargs):
            expected_audio.write_text("fake audio")
            return MagicMock(returncode=0, stderr="")
        mock_run.side_effect = fake_run

        result = extract_segment_audio(seg)
        assert result == expected_audio
        assert expected_audio.exists()
        # Verify FFmpeg was called with correct args
        cmd = mock_run.call_args[0][0]
        assert "-vn" in cmd
        assert "aac" in cmd
        assert str(expected_audio) in cmd

    @patch("app.services.video_splitter.subprocess.run")
    @patch("app.services.video_splitter.get_settings")
    def test_uses_cache_when_m4a_newer(self, mock_settings, mock_run, tmp_path):
        """Should skip FFmpeg if .m4a exists and is newer than .mp4"""
        mock_settings.return_value.ffmpeg_path = "ffmpeg"

        seg = tmp_path / "seg_000.mp4"
        seg.write_text("fake video")
        audio = tmp_path / "seg_000.m4a"
        # Create m4a AFTER mp4 so it's newer
        import time; time.sleep(0.05)
        audio.write_text("cached audio")

        result = extract_segment_audio(seg)
        assert result == audio
        mock_run.assert_not_called()  # FFmpeg not invoked

    @patch("app.services.video_splitter.subprocess.run")
    @patch("app.services.video_splitter.get_settings")
    def test_re_extracts_when_mp4_newer(self, mock_settings, mock_run, tmp_path):
        """Should re-extract when .mp4 is newer than existing .m4a"""
        mock_settings.return_value.ffmpeg_path = "ffmpeg"

        audio = tmp_path / "seg_000.m4a"
        audio.write_text("old audio")
        import time; time.sleep(0.05)
        seg = tmp_path / "seg_000.mp4"
        seg.write_text("new video")  # mp4 is newer

        def fake_run(cmd, **kwargs):
            audio.write_text("fresh audio")
            return MagicMock(returncode=0, stderr="")
        mock_run.side_effect = fake_run

        result = extract_segment_audio(seg)
        assert result == audio
        mock_run.assert_called_once()

    @patch("app.services.video_splitter.subprocess.run")
    @patch("app.services.video_splitter.get_settings")
    def test_raises_when_ffmpeg_fails(self, mock_settings, mock_run, tmp_path):
        """Should raise RuntimeError if FFmpeg doesn't produce output"""
        mock_settings.return_value.ffmpeg_path = "ffmpeg"
        mock_run.return_value = MagicMock(returncode=1, stderr="error")

        seg = tmp_path / "seg_000.mp4"
        seg.write_text("fake video")

        with pytest.raises(RuntimeError, match="FFmpeg did not produce"):
            extract_segment_audio(seg)

    @patch("app.services.video_splitter.subprocess.run")
    @patch("app.services.video_splitter.get_settings")
    def test_output_path_matches_input_stem(self, mock_settings, mock_run, tmp_path):
        """Output .m4a should have same stem and parent as input .mp4"""
        mock_settings.return_value.ffmpeg_path = "ffmpeg"
        seg = tmp_path / "seg_001.mp4"
        seg.write_text("fake")
        expected = tmp_path / "seg_001.m4a"

        def fake_run(cmd, **kwargs):
            expected.write_text("audio")
            return MagicMock(returncode=0, stderr="")
        mock_run.side_effect = fake_run

        result = extract_segment_audio(seg)
        assert result.stem == "seg_001"
        assert result.suffix == ".m4a"
        assert result.parent == seg.parent
