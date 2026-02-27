# Tests for Sonix service and exports
import pytest
import json
import tempfile
from pathlib import Path
from app.services.sonix import SonixClient


class TestSonixConvert:
    """Tests for SonixClient.convert_to_standard()"""

    def test_convert_basic(self):
        """Should convert Sonix format to standard word-level format"""
        sonix_data = {
            "transcript": [
                {
                    "speaker": "Speaker 1",
                    "words": [
                        {"text": "Hello", "start_time": 0.5, "end_time": 1.0},
                        {"text": "world", "start_time": 1.1, "end_time": 1.5},
                    ]
                }
            ]
        }

        result = SonixClient.convert_to_standard(sonix_data)

        assert len(result) == 2
        assert result[0] == {
            "word": "Hello",
            "start": 0.5,
            "end": 1.0,
            "speaker": "Speaker 1",
            "type": "word"
        }
        assert result[1]["word"] == "world"

    def test_convert_multiple_speakers(self):
        """Should handle multiple speakers"""
        sonix_data = {
            "transcript": [
                {
                    "speaker": "Speaker A",
                    "words": [
                        {"text": "Hi", "start_time": 0.0, "end_time": 0.5},
                    ]
                },
                {
                    "speaker": "Speaker B",
                    "words": [
                        {"text": "Hey", "start_time": 0.6, "end_time": 1.0},
                    ]
                }
            ]
        }

        result = SonixClient.convert_to_standard(sonix_data)

        assert len(result) == 2
        assert result[0]["speaker"] == "Speaker A"
        assert result[1]["speaker"] == "Speaker B"

    def test_convert_skips_words_without_timestamps(self):
        """Should skip words with missing timestamps"""
        sonix_data = {
            "transcript": [
                {
                    "speaker": "Speaker 1",
                    "words": [
                        {"text": "Good", "start_time": 0.0, "end_time": 0.3},
                        {"text": "broken", "start_time": None, "end_time": None},
                        {"text": "end", "start_time": 0.5, "end_time": 0.8},
                    ]
                }
            ]
        }

        result = SonixClient.convert_to_standard(sonix_data)

        assert len(result) == 2
        assert result[0]["word"] == "Good"
        assert result[1]["word"] == "end"

    def test_convert_empty_transcript(self):
        """Should return empty list for empty transcript"""
        assert SonixClient.convert_to_standard({}) == []
        assert SonixClient.convert_to_standard({"transcript": []}) == []

    def test_convert_default_speaker(self):
        """Should default to speaker_0 when speaker is missing"""
        sonix_data = {
            "transcript": [
                {
                    "words": [
                        {"text": "test", "start_time": 0.0, "end_time": 0.5},
                    ]
                }
            ]
        }

        result = SonixClient.convert_to_standard(sonix_data)
        assert result[0]["speaker"] == "speaker_0"


class TestRawJsonExport:
    """Tests for GET /api/exports/{video_id}/raw-json"""

    def test_raw_json_no_video(self, client):
        """Should return 404 for non-existent video"""
        response = client.get("/api/exports/999/raw-json")
        assert response.status_code == 404

    def test_raw_json_no_transcription(self, client, temp_project_with_videos):
        """Should return 400 when video has no transcription"""
        # Create project and scan
        create_response = client.post("/api/projects", json={
            "name": "Test Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")

        # Get a video
        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]

        response = client.get(f"/api/exports/{video_id}/raw-json")
        assert response.status_code == 400

    def test_raw_json_success(self, client, temp_project_with_videos, test_db):
        """Should return JSON file when transcription exists"""
        from app.models import VideoFile, TranscriptionResult

        # Create project and scan
        create_response = client.post("/api/projects", json={
            "name": "Test Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")

        # Get a video
        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]
        video_stem = Path(videos[0]["filename"]).stem

        # Create a fake transcription JSON file with correct naming convention
        output_dir = temp_project_with_videos / "output"
        output_dir.mkdir(exist_ok=True)
        json_file = output_dir / f"{video_stem}_sonix.json"
        test_data = [{"word": "test", "start": 0.0, "end": 0.5, "speaker": "s0", "type": "word"}]
        json_file.write_text(json.dumps(test_data), encoding='utf-8')

        # Manually add transcription record to DB
        video = test_db.query(VideoFile).filter(VideoFile.id == video_id).first()
        video.status = "done"
        tr = TranscriptionResult(
            video_file_id=video_id,
            json_path=str(json_file),
            provider="sonix"
        )
        test_db.add(tr)
        test_db.commit()

        # Download raw JSON
        response = client.get(f"/api/exports/{video_id}/raw-json")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 1
        assert data[0]["word"] == "test"


class TestValidateTranscript:
    """Tests for validate_transcript_json()"""

    def test_validate_valid_transcript(self):
        """Valid transcript array should pass"""
        from app.services.transcript_validator import validate_transcript_json

        data = [
            {"word": "Hello", "start": 0.5, "end": 1.0, "speaker": "Speaker 1", "type": "word"},
            {"word": "world", "start": 1.1, "end": 1.5, "speaker": "Speaker 1", "type": "word"},
        ]
        is_valid, error = validate_transcript_json(data)
        assert is_valid is True
        assert error is None

    def test_validate_not_list(self):
        """Non-list input should fail"""
        from app.services.transcript_validator import validate_transcript_json

        is_valid, error = validate_transcript_json({"transcript": []})
        assert is_valid is False
        assert "list" in error.lower()

    def test_validate_empty_list(self):
        """Empty list should fail"""
        from app.services.transcript_validator import validate_transcript_json

        is_valid, error = validate_transcript_json([])
        assert is_valid is False
        assert "empty" in error.lower()

    def test_validate_missing_keys(self):
        """Items missing required keys should fail"""
        from app.services.transcript_validator import validate_transcript_json

        data = [{"word": "test", "start": 0.0}]  # missing end, speaker, type
        is_valid, error = validate_transcript_json(data)
        assert is_valid is False
        assert "missing" in error.lower()

    def test_validate_bad_types(self):
        """Wrong types (start as string) should fail"""
        from app.services.transcript_validator import validate_transcript_json

        data = [{"word": "test", "start": "abc", "end": 1.0, "speaker": "s", "type": "word"}]
        is_valid, error = validate_transcript_json(data)
        assert is_valid is False
        assert "start" in error.lower()

    def test_validate_end_before_start(self):
        """end < start should fail"""
        from app.services.transcript_validator import validate_transcript_json

        data = [{"word": "test", "start": 2.0, "end": 1.0, "speaker": "s", "type": "word"}]
        is_valid, error = validate_transcript_json(data)
        assert is_valid is False
        assert "end" in error.lower()



# ── Minutes Generator unit tests ─────────────────────────────────────

class TestMinutesGenerator:
    """Tests for app.services.minutes_generator"""

    def test_speaker_blocks(self):
        """Words grouped by speaker with blank lines between blocks"""
        from app.services.minutes_generator import generate_minutes

        words = [
            {"word": "Hello", "start": 0.0, "end": 0.5, "speaker": "Speaker1"},
            {"word": "world", "start": 0.6, "end": 1.0, "speaker": "Speaker1"},
            {"word": "Hi", "start": 1.5, "end": 2.0, "speaker": "Speaker2"},
            {"word": "there", "start": 2.1, "end": 2.5, "speaker": "Speaker2"},
        ]
        result = generate_minutes(words)
        lines = result.split("\n")

        assert lines[0] == "Speaker1: Hello world"
        assert lines[1] == ""  # blank line between speakers
        assert lines[2] == "Speaker2: Hi there"

    def test_30s_markers(self):
        """[HH:MM:SS] markers at 30s boundaries"""
        from app.services.minutes_generator import generate_minutes

        words = [
            {"word": "start", "start": 0.0, "end": 0.5, "speaker": "A"},
            {"word": "middle", "start": 29.5, "end": 29.9, "speaker": "A"},
            {"word": "after30", "start": 30.1, "end": 30.5, "speaker": "A"},
            {"word": "before60", "start": 59.0, "end": 59.5, "speaker": "A"},
            {"word": "after60", "start": 60.2, "end": 60.7, "speaker": "A"},
        ]
        result = generate_minutes(words)

        assert "[00:00:30]" in result
        assert "[00:01:00]" in result
        # No marker at 0:00:00
        assert "[00:00:00]" not in result
        # Marker appears before the word
        assert "[00:00:30] after30" in result
        assert "[00:01:00] after60" in result

    def test_marker_with_speaker_change(self):
        """Marker works correctly when crossing 30s at speaker boundary"""
        from app.services.minutes_generator import generate_minutes

        words = [
            {"word": "Hello", "start": 0.0, "end": 0.5, "speaker": "A"},
            {"word": "Привет", "start": 31.0, "end": 31.5, "speaker": "B"},
        ]
        result = generate_minutes(words)
        lines = result.split("\n")

        assert lines[0] == "A: Hello"
        assert "[00:00:30] Привет" in lines[2]

    def test_empty_words(self):
        """Empty word list returns empty string"""
        from app.services.minutes_generator import generate_minutes
        assert generate_minutes([]) == ""

    def test_hour_marker_format(self):
        """Markers past 1 hour formatted correctly"""
        from app.services.minutes_generator import generate_minutes

        words = [
            {"word": "start", "start": 0.0, "end": 0.5, "speaker": "A"},
            {"word": "late", "start": 3601.0, "end": 3601.5, "speaker": "A"},
        ]
        result = generate_minutes(words)
        assert "[01:00:00]" in result


class TestMinutesExportEndpoint:
    """Tests for GET /api/exports/{video_id}/minutes"""

    def test_minutes_no_transcription(self, client, temp_project_with_videos):
        """Minutes export without transcription should return 400"""
        create_resp = client.post("/api/projects", json={
            "name": "Test Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_resp.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")

        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]

        response = client.get(f"/api/exports/{video_id}/minutes")
        assert response.status_code == 400
        assert "No transcription" in response.json()["detail"]

    def test_minutes_success(self, client, test_db, temp_project_with_videos):
        """Minutes export with valid transcription returns text/plain"""
        from app.models import VideoFile, TranscriptionResult
        from app.models.project import Project

        create_resp = client.post("/api/projects", json={
            "name": "Test Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_resp.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")

        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]

        # Create verified JSON
        video = test_db.query(VideoFile).filter(VideoFile.id == video_id).first()
        stem = Path(video.filename).stem
        project = test_db.query(Project).filter(Project.id == video.project_id).first()
        output_dir = Path(project.folder_path) / "output"
        output_dir.mkdir(exist_ok=True)

        verified_path = output_dir / f"{stem}_verified.json"
        verified_data = [
            {"word": "Привет", "start": 0.0, "end": 0.5, "speaker": "Speaker1", "type": "word"},
            {"word": "мир", "start": 0.6, "end": 1.0, "speaker": "Speaker1", "type": "word"},
            {"word": "Здравствуйте", "start": 31.0, "end": 31.5, "speaker": "Speaker2", "type": "word"},
        ]
        verified_path.write_text(json.dumps(verified_data), encoding="utf-8")

        # Create transcription record
        video.transcription = TranscriptionResult(
            json_path=str(verified_path),
            provider="verified"
        )
        test_db.commit()

        response = client.get(f"/api/exports/{video_id}/minutes")
        assert response.status_code == 200
        assert "text/plain" in response.headers["content-type"]

        text = response.text
        assert "Speaker1:" in text
        assert "Speaker2:" in text
        assert "Привет" in text
        assert "[00:00:30]" in text
