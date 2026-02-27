# Tests for Gemini Subtitle Verification
import json
import pytest
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.services.gemini_verifier import GeminiVerifier, VerifierError
from app.models import Project, VideoFile, VideoStatus, TranscriptionResult


# ============================================================
# Unit tests for GeminiVerifier helper methods
# ============================================================

class TestLoadPrompt:
    """Tests for GeminiVerifier._load_prompt"""

    def test_load_prompt_success(self, tmp_path):
        prompt_file = tmp_path / "prompt.txt"
        prompt_file.write_text("Check this: {wordlist}\nScenario: {scenario_text}")
        result = GeminiVerifier._load_prompt(prompt_file)
        assert "{wordlist}" in result
        assert "{scenario_text}" in result

    def test_load_prompt_missing(self, tmp_path):
        with pytest.raises(VerifierError, match="Prompt file not found"):
            GeminiVerifier._load_prompt(tmp_path / "nonexistent.txt")

    def test_load_prompt_empty(self, tmp_path):
        prompt_file = tmp_path / "prompt.txt"
        prompt_file.write_text("   ")
        with pytest.raises(VerifierError, match="Prompt file is empty"):
            GeminiVerifier._load_prompt(prompt_file)

    def test_load_prompt_no_placeholder(self, tmp_path):
        prompt_file = tmp_path / "prompt.txt"
        prompt_file.write_text("No placeholders here")
        with pytest.raises(VerifierError, match="wordlist"):
            GeminiVerifier._load_prompt(prompt_file)


class TestReadScenario:
    """Tests for GeminiVerifier._read_scenario"""

    def test_read_scenario_success(self, tmp_path):
        scenario = tmp_path / "script.txt"
        scenario.write_text("Script: Ivanov and Petrov", encoding="utf-8")
        result = GeminiVerifier._read_scenario(str(scenario))
        assert "Ivanov" in result

    def test_read_scenario_not_found(self):
        with pytest.raises(VerifierError, match="Scenario file not found"):
            GeminiVerifier._read_scenario("C:/nonexistent/script.txt")

    def test_read_scenario_wrong_extension(self, tmp_path):
        scenario = tmp_path / "script.docx"
        scenario.write_text("content")
        with pytest.raises(VerifierError, match="Only .txt"):
            GeminiVerifier._read_scenario(str(scenario))


class TestBuildWordlinePrompt:
    """Tests for GeminiVerifier._build_wordline_prompt"""

    def test_wordline_prompt_basic(self):
        template = "Check this: {wordlist}\nScript: {scenario_text}"
        data = [
            {"word": "hello", "start": 0.0, "end": 0.5, "speaker": "A", "type": "word"},
            {"word": "world", "start": 1.0, "end": 1.5, "speaker": "A", "type": "word"},
        ]
        result = GeminiVerifier._build_wordline_prompt(template, data, "My scenario")
        # Should contain NNN|word lines
        assert "001|hello" in result
        assert "002|world" in result
        assert "My scenario" in result

    def test_wordline_prompt_no_scenario(self):
        template = "Subtitles: {wordlist}\nScript: {scenario_text}"
        data = [{"word": "test", "start": 0, "end": 1, "speaker": "A", "type": "word"}]
        result = GeminiVerifier._build_wordline_prompt(template, data, "")
        assert "001|test" in result
        assert "Script: " in result

    def test_wordline_prompt_preserves_line_count(self):
        template = "Check:\n{wordlist}\n{scenario_text}"
        data = [
            {"word": f"word{i}", "start": float(i), "end": float(i) + 0.5, "speaker": "A", "type": "word"}
            for i in range(5)
        ]
        result = GeminiVerifier._build_wordline_prompt(template, data, "")
        # Count lines matching NNN|word pattern
        import re
        lines = [l for l in result.split("\n") if re.match(r"^\d{3}\|", l.strip())]
        assert len(lines) == 5


class TestParseWordlineResponse:
    """Tests for GeminiVerifier._parse_wordline_response"""

    def test_parse_clean_response(self):
        response = "001|hello\n002|world\n"
        result = GeminiVerifier._parse_wordline_response(response)
        assert result == {1: "hello", 2: "world"}

    def test_parse_with_delete_marker(self):
        response = "001|hello\n002|DELETETHISWORD\n003|world\n"
        result = GeminiVerifier._parse_wordline_response(response)
        assert result == {1: "hello", 2: "DELETETHISWORD", 3: "world"}

    def test_parse_with_fences(self):
        response = "```\n001|hello\n002|world\n```"
        result = GeminiVerifier._parse_wordline_response(response)
        assert result == {1: "hello", 2: "world"}

    def test_parse_ignores_non_numbered_lines(self):
        response = "Here is the result:\n001|hello\n002|world\nDone."
        result = GeminiVerifier._parse_wordline_response(response)
        assert result == {1: "hello", 2: "world"}

    def test_parse_empty_raises(self):
        with pytest.raises(VerifierError, match="No NNN\\|word lines"):
            GeminiVerifier._parse_wordline_response("no valid lines here")


class TestRebuildFromWordline:
    """Tests for GeminiVerifier._rebuild_from_wordline"""

    def test_rebuild_no_changes(self):
        seg_words = [
            {"word": "hello", "start": 1.0, "end": 1.5, "speaker": "A", "type": "word"},
            {"word": "world", "start": 2.0, "end": 2.5, "speaker": "A", "type": "word"},
        ]
        edited = {1: "hello", 2: "world"}
        result, stats = GeminiVerifier._rebuild_from_wordline(seg_words, edited)
        assert len(result) == 2
        assert result[0]["word"] == "hello"
        assert result[0]["start"] == 1.0
        assert stats["corrected"] == 0
        assert stats["deleted"] == 0

    def test_rebuild_with_correction(self):
        seg_words = [
            {"word": "helo", "start": 1.0, "end": 1.5, "speaker": "A", "type": "word"},
        ]
        edited = {1: "hello"}
        result, stats = GeminiVerifier._rebuild_from_wordline(seg_words, edited)
        assert result[0]["word"] == "hello"
        assert result[0]["start"] == 1.0  # Sonix timestamp preserved
        assert stats["corrected"] == 1

    def test_rebuild_with_deletion(self):
        seg_words = [
            {"word": "hello", "start": 1.0, "end": 1.5, "speaker": "A", "type": "word"},
            {"word": "uh", "start": 2.0, "end": 2.2, "speaker": "A", "type": "word"},
            {"word": "world", "start": 3.0, "end": 3.5, "speaker": "A", "type": "word"},
        ]
        edited = {1: "hello", 2: "DELETETHISWORD", 3: "world"}
        result, stats = GeminiVerifier._rebuild_from_wordline(seg_words, edited)
        # All 3 entries returned; deleted word has empty string
        assert len(result) == 3
        assert result[0]["word"] == "hello"
        assert result[1]["word"] == ""  # marked for deletion
        assert result[2]["word"] == "world"
        assert stats["deleted"] == 1

    def test_rebuild_shorter_edited(self):
        """When Gemini returns fewer lines than expected, missing entries are kept as-is."""
        seg_words = [
            {"word": "a", "start": 1.0, "end": 1.5, "speaker": "A", "type": "word"},
            {"word": "b", "start": 2.0, "end": 2.5, "speaker": "A", "type": "word"},
            {"word": "c", "start": 3.0, "end": 3.5, "speaker": "A", "type": "word"},
        ]
        edited = {1: "alpha"}  # Only 1 line returned
        result, stats = GeminiVerifier._rebuild_from_wordline(seg_words, edited)
        assert len(result) == 3  # all 3 kept
        assert result[0]["word"] == "alpha"
        assert result[1]["word"] == "b"  # kept as-is
        assert result[2]["word"] == "c"  # kept as-is
        assert stats["missing"] == 2


class TestCountChanges:
    """Tests for GeminiVerifier._count_changes"""

    def test_count_no_changes(self):
        original = [{"word": "a"}, {"word": "b"}, {"word": "c"}]
        verified = [{"word": "a"}, {"word": "b"}, {"word": "c"}]
        assert GeminiVerifier._count_changes(original, verified) == 0

    def test_count_word_changes(self):
        original = [{"word": "helo"}, {"word": "wrld"}]
        verified = [{"word": "hello"}, {"word": "world"}]
        assert GeminiVerifier._count_changes(original, verified) == 2

    def test_count_length_difference(self):
        original = [{"word": "a"}, {"word": "b"}, {"word": "c"}]
        verified = [{"word": "a"}, {"word": "b"}]
        assert GeminiVerifier._count_changes(original, verified) == 1


class TestMergeDuplicateStarts:
    """Tests for merge_duplicate_starts"""

    def test_merge_same_speaker(self):
        """Words with same start and same speaker should be merged"""
        from app.services.transcript_validator import merge_duplicate_starts
        words = [
            {"word": "лучших", "start": 299.6, "end": 300.17, "speaker": "S2", "type": "word"},
            {"word": "охотников", "start": 299.6, "end": 300.17, "speaker": "S2", "type": "word"},
        ]
        result = merge_duplicate_starts(words)
        assert len(result) == 1
        assert result[0]["word"] == "лучших охотников"
        assert result[0]["start"] == 299.6
        assert result[0]["end"] == 300.17
        assert result[0]["speaker"] == "S2"

    def test_skip_different_speakers(self):
        """Words with same start but different speakers should NOT be merged"""
        from app.services.transcript_validator import merge_duplicate_starts
        words = [
            {"word": "hello", "start": 1.0, "end": 1.5, "speaker": "A", "type": "word"},
            {"word": "world", "start": 1.0, "end": 1.5, "speaker": "B", "type": "word"},
        ]
        result = merge_duplicate_starts(words)
        assert len(result) == 2

    def test_no_duplicates(self):
        """No duplicate starts → output identical to input"""
        from app.services.transcript_validator import merge_duplicate_starts
        words = [
            {"word": "one", "start": 1.0, "end": 1.5, "speaker": "A", "type": "word"},
            {"word": "two", "start": 2.0, "end": 2.5, "speaker": "A", "type": "word"},
            {"word": "three", "start": 3.0, "end": 3.5, "speaker": "A", "type": "word"},
        ]
        result = merge_duplicate_starts(words)
        assert len(result) == 3
        assert [w["word"] for w in result] == ["one", "two", "three"]

    def test_mixed_merge_and_skip(self):
        """Some groups merge, others skip, others pass through"""
        from app.services.transcript_validator import merge_duplicate_starts
        words = [
            {"word": "a", "start": 1.0, "end": 1.5, "speaker": "S1", "type": "word"},
            {"word": "b", "start": 1.0, "end": 1.5, "speaker": "S1", "type": "word"},
            {"word": "c", "start": 2.0, "end": 2.5, "speaker": "S1", "type": "word"},
            {"word": "d", "start": 3.0, "end": 3.5, "speaker": "S1", "type": "word"},
            {"word": "e", "start": 3.0, "end": 3.5, "speaker": "S2", "type": "word"},
        ]
        result = merge_duplicate_starts(words)
        # group at 1.0: same speaker → merge to "a b"
        # group at 2.0: single → pass
        # group at 3.0: diff speakers → skip (keep both)
        assert len(result) == 4
        assert result[0]["word"] == "a b"
        assert result[1]["word"] == "c"
        assert result[2]["word"] == "d"
        assert result[3]["word"] == "e"

    def test_max_end_taken(self):
        """Merged word should take max(end) from group"""
        from app.services.transcript_validator import merge_duplicate_starts
        words = [
            {"word": "foo", "start": 5.0, "end": 5.5, "speaker": "X", "type": "word"},
            {"word": "bar", "start": 5.0, "end": 6.0, "speaker": "X", "type": "word"},
        ]
        result = merge_duplicate_starts(words)
        assert len(result) == 1
        assert result[0]["end"] == 6.0
        assert result[0]["word"] == "foo bar"


# ============================================================
# API endpoint tests
# ============================================================

class TestScenarioEndpoint:
    """Tests for PATCH /api/videos/{id}/scenario"""

    def _create_test_video(self, client, tmp_path):
        """Helper: create a project + video in DB"""
        inbox = tmp_path / "inbox"
        inbox.mkdir(exist_ok=True)
        fake_video = inbox / "test.mp4"
        fake_video.write_text("fake video")

        # Create project
        res = client.post("/api/projects/", json={
            "name": "Test Project",
            "folder_path": str(tmp_path)
        })
        project_id = res.json()["id"]

        # Scan to discover video
        client.post(f"/api/projects/{project_id}/scan")

        # Get video list
        res = client.get(f"/api/videos/project/{project_id}")
        videos = res.json()
        return videos[0] if videos else None

    def test_set_scenario_success(self, client, tmp_path):
        video = self._create_test_video(client, tmp_path)
        assert video is not None

        scenario = tmp_path / "script.txt"
        scenario.write_text("Test scenario content")

        res = client.patch(
            f"/api/videos/{video['id']}/scenario",
            json={"scenario_path": str(scenario)}
        )
        assert res.status_code == 200
        assert res.json()["scenario_path"] == str(scenario)

    def test_set_scenario_file_not_found(self, client, tmp_path):
        video = self._create_test_video(client, tmp_path)
        res = client.patch(
            f"/api/videos/{video['id']}/scenario",
            json={"scenario_path": "C:/nonexistent/file.txt"}
        )
        assert res.status_code == 400
        assert "not found" in res.json()["detail"]

    def test_set_scenario_wrong_extension(self, client, tmp_path):
        video = self._create_test_video(client, tmp_path)
        bad_file = tmp_path / "script.docx"
        bad_file.write_text("content")
        res = client.patch(
            f"/api/videos/{video['id']}/scenario",
            json={"scenario_path": str(bad_file)}
        )
        assert res.status_code == 400
        assert ".txt" in res.json()["detail"]

    def test_clear_scenario(self, client, tmp_path):
        video = self._create_test_video(client, tmp_path)

        # First set a scenario
        scenario = tmp_path / "script.txt"
        scenario.write_text("content")
        client.patch(
            f"/api/videos/{video['id']}/scenario",
            json={"scenario_path": str(scenario)}
        )

        # Then clear it
        res = client.patch(
            f"/api/videos/{video['id']}/scenario",
            json={"scenario_path": None}
        )
        assert res.status_code == 200
        assert res.json()["scenario_path"] is None


class TestVerifyEndpoint:
    """Tests for POST /api/videos/{id}/verify"""

    def test_verify_no_video(self, client):
        res = client.post("/api/videos/99999/verify")
        assert res.status_code == 404

    def test_verify_no_transcription(self, client, tmp_path):
        """Video exists but has no transcription yet → 400"""
        inbox = tmp_path / "inbox"
        inbox.mkdir(exist_ok=True)
        (inbox / "test.mp4").write_text("fake")

        res = client.post("/api/projects/", json={
            "name": "P", "folder_path": str(tmp_path)
        })
        project_id = res.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")

        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]

        res = client.post(f"/api/videos/{video_id}/verify")
        assert res.status_code == 400
        assert "No transcription" in res.json()["detail"]

