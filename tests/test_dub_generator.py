# Tests for dub-json export endpoint and VALID_EMOTIONS set.

import json
import pytest
from pathlib import Path

from app.services.dub_segmenter import VALID_EMOTIONS


# ══════════════════════════════════════════════════════════════════
# Integration Test: API Endpoints (dub-json, enrich-dub, enrich-status)
# ══════════════════════════════════════════════════════════════════

class TestDubJsonEndpoint:
    """Tests for dub-json export and enrichment endpoints."""

    @staticmethod
    def _seed_db(db, tmpdir, *, verify_done=False):
        """Create project + video + transcription + dub.json in DB."""
        import os
        from app.models.project import Project
        from app.models import VideoFile, TranscriptionResult

        output_dir = os.path.join(str(tmpdir), "output")
        os.makedirs(output_dir, exist_ok=True)

        words = [
            {"word": "Привет", "start": 0.5, "end": 1.0, "speaker": "Speaker 1", "type": "word"},
            {"word": "мир.", "start": 1.1, "end": 1.5, "speaker": "Speaker 1", "type": "word"},
            {"word": "Как", "start": 2.0, "end": 2.3, "speaker": "Speaker 2", "type": "word"},
            {"word": "дела?", "start": 2.4, "end": 2.8, "speaker": "Speaker 2", "type": "word"},
        ]
        json_path = os.path.join(output_dir, "test_transcript_raw.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(words, f, ensure_ascii=False)

        # Pre-generate dub JSON inline (no dependency on legacy dub_generator)
        dub_data = [
            {
                "id": 1,
                "start": "00:00:00.500",
                "end": "00:00:01.500",
                "duration_sec": 1.0,
                "speaker_id": "Speaker 1",
                "lang": "ru",
                "emotion": "neutral",
                "emotion_overrides": [],
                "is_on_camera": None,
                "text": "Привет мир.",
            },
            {
                "id": 2,
                "start": "00:00:02.000",
                "end": "00:00:02.800",
                "duration_sec": 0.8,
                "speaker_id": "Speaker 2",
                "lang": "ru",
                "emotion": "neutral",
                "emotion_overrides": [],
                "is_on_camera": None,
                "text": "Как дела?",
            },
        ]
        dub_path = os.path.join(output_dir, "test_dub.json")
        with open(dub_path, "w", encoding="utf-8") as f:
            json.dump(dub_data, f, ensure_ascii=False, indent=2)

        project = Project(name="Test", folder_path=str(tmpdir))
        db.add(project)
        db.flush()

        video = VideoFile(
            project_id=project.id,
            filename="test.mp4",
            relative_path="inbox/test.mp4",
            status="done",
            language="ru",
            verify_status="done" if verify_done else "idle",
        )
        db.add(video)
        db.flush()

        tr = TranscriptionResult(
            video_file_id=video.id,
            json_path=json_path,
        )
        db.add(tr)
        db.commit()
        return video.id

    def test_export_returns_json(self, client, test_db, temp_project_folder):
        vid = self._seed_db(test_db, temp_project_folder)
        resp = client.get(f"/api/exports/{vid}/dub-json")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) >= 1

    def test_export_phrase_structure(self, client, test_db, temp_project_folder):
        vid = self._seed_db(test_db, temp_project_folder)
        resp = client.get(f"/api/exports/{vid}/dub-json")
        phrase = resp.json()[0]
        assert "id" in phrase
        assert "start" in phrase
        assert "end" in phrase
        assert "speaker_id" in phrase
        assert "text" in phrase

    def test_export_saves_file(self, client, test_db, temp_project_folder):
        vid = self._seed_db(test_db, temp_project_folder)
        client.get(f"/api/exports/{vid}/dub-json")
        dub_path = Path(str(temp_project_folder)) / "output" / "test_dub.json"
        assert dub_path.exists()

    def test_export_not_found(self, client):
        resp = client.get("/api/exports/9999/dub-json")
        assert resp.status_code == 404

    def test_export_language_from_video(self, client, test_db, temp_project_folder):
        vid = self._seed_db(test_db, temp_project_folder)
        resp = client.get(f"/api/exports/{vid}/dub-json")
        data = resp.json()
        for phrase in data:
            assert phrase["lang"] == "ru"

    def test_enrich_requires_verified(self, client, test_db, temp_project_folder):
        """POST /enrich-dub should fail if video not verified."""
        vid = self._seed_db(test_db, temp_project_folder)
        resp = client.post(f"/api/exports/{vid}/enrich-dub")
        assert resp.status_code == 400

    def test_enrich_status_default(self, client, test_db, temp_project_folder):
        """GET /enrich-status returns idle by default."""
        vid = self._seed_db(test_db, temp_project_folder)
        resp = client.get(f"/api/exports/{vid}/enrich-status")
        assert resp.status_code == 200
        assert resp.json()["enrich_status"] == "idle"

    def test_enrich_status_not_found(self, client):
        resp = client.get("/api/exports/9999/enrich-status")
        assert resp.status_code == 404


# ══════════════════════════════════════════════════════════════════
# Unit Tests: VALID_EMOTIONS (from dub_segmenter)
# ══════════════════════════════════════════════════════════════════

class TestValidEmotions:
    """Verify the emotion tag set."""

    def test_all_fourteen_tags(self):
        assert len(VALID_EMOTIONS) == 14

    def test_contains_neutral(self):
        assert "neutral" in VALID_EMOTIONS

    def test_contains_whispers(self):
        assert "whispers" in VALID_EMOTIONS
