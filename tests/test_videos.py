# Tests for Videos Router
import pytest


class TestListVideos:
    """Tests for GET /api/videos/project/{project_id}"""
    
    def test_list_videos_empty(self, client, temp_project_folder):
        """Should return empty list when no videos"""
        # Create project
        create_response = client.post("/api/projects", json={
            "name": "Empty Project",
            "folder_path": str(temp_project_folder)
        })
        project_id = create_response.json()["id"]
        
        response = client.get(f"/api/videos/project/{project_id}")
        assert response.status_code == 200
        assert response.json() == []
    
    def test_list_videos_with_data(self, client, temp_project_with_videos):
        """Should return list of videos after scan"""
        # Create project and scan
        create_response = client.post("/api/projects", json={
            "name": "Video Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")
        
        response = client.get(f"/api/videos/project/{project_id}")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 3
        assert all(v["status"] == "new" for v in data)
    
    def test_list_videos_with_status_filter(self, client, temp_project_with_videos):
        """Should filter videos by status"""
        # Create project and scan
        create_response = client.post("/api/projects", json={
            "name": "Video Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")
        
        # Filter by "done" status - should be empty
        response = client.get(f"/api/videos/project/{project_id}?status=done")
        assert response.status_code == 200
        assert response.json() == []
        
        # Filter by "new" status - should have all videos
        response = client.get(f"/api/videos/project/{project_id}?status=new")
        assert response.status_code == 200
        assert len(response.json()) == 3
    
    def test_list_videos_project_not_found(self, client):
        """Should return 404 when project does not exist"""
        response = client.get("/api/videos/project/999")
        assert response.status_code == 404


class TestGetVideo:
    """Tests for GET /api/videos/{video_id}"""
    
    def test_get_video_success(self, client, temp_project_with_videos):
        """Should return video by ID"""
        # Create project and scan
        create_response = client.post("/api/projects", json={
            "name": "Video Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")
        
        # Get videos to find an ID
        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]
        
        response = client.get(f"/api/videos/{video_id}")
        assert response.status_code == 200
        assert response.json()["id"] == video_id
        assert response.json()["status"] == "new"
    
    def test_get_video_not_found(self, client):
        """Should return 404 when video does not exist"""
        response = client.get("/api/videos/999")
        assert response.status_code == 404


class TestGetVideoStatus:
    """Tests for GET /api/videos/{video_id}/status"""
    
    def test_get_video_status(self, client, temp_project_with_videos):
        """Should return video processing status"""
        # Create project and scan
        create_response = client.post("/api/projects", json={
            "name": "Video Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")
        
        # Get videos to find an ID
        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]
        
        response = client.get(f"/api/videos/{video_id}/status")
        assert response.status_code == 200
        assert response.json()["status"] == "new"


class TestProcessVideo:
    """Tests for POST /api/videos/{video_id}/process"""
    
    def test_process_video_success(self, client, temp_project_with_videos, monkeypatch):
        """Should start processing a video"""
        # Mock the background task to prevent real Sonix/FFmpeg calls
        monkeypatch.setattr("app.routers.videos.process_video_task", lambda video_id: None)

        # Create project and scan
        create_response = client.post("/api/projects", json={
            "name": "Video Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")
        
        # Get videos to find an ID
        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]
        
        # Start processing
        response = client.post(f"/api/videos/{video_id}/process", json={
            "language": "ru"
        })
        
        assert response.status_code == 200
        assert response.json()["status"] == "processing"
        
        # Verify status changed
        status_response = client.get(f"/api/videos/{video_id}/status")
        assert status_response.json()["status"] == "processing"
    
    def test_process_video_already_processing(self, client, temp_project_with_videos, monkeypatch):
        """Should return 400 when video is already processing"""
        monkeypatch.setattr("app.routers.videos.process_video_task", lambda video_id: None)

        # Create project and scan
        create_response = client.post("/api/projects", json={
            "name": "Video Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")
        
        # Get videos to find an ID
        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]
        
        # Start processing first time
        client.post(f"/api/videos/{video_id}/process", json={"language": "ru"})
        
        # Try to process again
        response = client.post(f"/api/videos/{video_id}/process", json={"language": "ru"})
        
        assert response.status_code == 400
        assert "already being processed" in response.json()["detail"]
    
    def test_process_video_not_found(self, client):
        """Should return 404 when video does not exist"""
        response = client.post("/api/videos/999/process", json={"language": "ru"})
        assert response.status_code == 404


class TestUpdateLanguage:
    """Tests for PATCH /api/videos/{video_id}/language"""

    def test_update_language_success(self, client, temp_project_with_videos):
        """Should update language and return success"""
        create_response = client.post("/api/projects", json={
            "name": "Lang Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")

        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]

        response = client.patch(f"/api/videos/{video_id}/language", json={"language": "en"})
        assert response.status_code == 200
        assert response.json()["language"] == "en"

        # Verify persisted
        video = client.get(f"/api/videos/{video_id}").json()
        assert video["language"] == "en"

    def test_update_language_invalid(self, client, temp_project_with_videos):
        """Should reject invalid language code"""
        create_response = client.post("/api/projects", json={
            "name": "Lang Project 2",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")

        videos = client.get(f"/api/videos/project/{project_id}").json()
        video_id = videos[0]["id"]

        response = client.patch(f"/api/videos/{video_id}/language", json={"language": "de"})
        assert response.status_code == 422

    def test_update_language_not_found(self, client):
        """Should return 404 for non-existent video"""
        response = client.patch("/api/videos/999/language", json={"language": "en"})
        assert response.status_code == 404


class TestResetVideo:
    """Tests for POST /api/videos/{video_id}/reset"""

    def _create_and_scan(self, client, folder):
        """Helper: create project, scan inbox, return (project_id, video_id)"""
        resp = client.post("/api/projects", json={
            "name": "Reset Project",
            "folder_path": str(folder)
        })
        project_id = resp.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")
        videos = client.get(f"/api/videos/project/{project_id}").json()
        return project_id, videos[0]["id"]

    def test_reset_video_success(self, client, temp_project_with_videos, monkeypatch):
        """Should reset a processing video back to new"""
        monkeypatch.setattr("app.routers.videos.process_video_task", lambda video_id: None)
        _, video_id = self._create_and_scan(client, temp_project_with_videos)

        # Put video into processing state
        client.post(f"/api/videos/{video_id}/process", json={"language": "ru"})
        assert client.get(f"/api/videos/{video_id}/status").json()["status"] == "processing"

        # Reset
        response = client.post(f"/api/videos/{video_id}/reset")
        assert response.status_code == 200
        assert response.json()["message"] == "Video reset to new"

        # Verify status is new
        assert client.get(f"/api/videos/{video_id}/status").json()["status"] == "new"

    def test_reset_video_clears_error(self, client, temp_project_with_videos, test_db):
        """Should clear error state and message"""
        _, video_id = self._create_and_scan(client, temp_project_with_videos)

        # Manually set error status via DB
        from app.models import VideoFile, VideoStatus
        video = test_db.query(VideoFile).filter(VideoFile.id == video_id).first()
        video.status = VideoStatus.ERROR.value
        video.error_message = "Test error"
        test_db.commit()

        # Reset
        response = client.post(f"/api/videos/{video_id}/reset")
        assert response.status_code == 200

        # Verify error is cleared
        video_data = client.get(f"/api/videos/{video_id}").json()
        assert video_data["status"] == "new"
        assert video_data["error_message"] is None

    def test_reset_video_not_found(self, client):
        """Should return 404 for non-existent video"""
        response = client.post("/api/videos/999/reset")
        assert response.status_code == 404


class TestStreamVideo:
    """Tests for GET /api/videos/{video_id}/stream"""

    def _create_and_scan(self, client, folder):
        """Helper: create project, scan inbox, return (project_id, video_id)"""
        resp = client.post("/api/projects", json={
            "name": "Stream Project",
            "folder_path": str(folder)
        })
        project_id = resp.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")
        videos = client.get(f"/api/videos/project/{project_id}").json()
        return project_id, videos[0]["id"]

    def test_stream_video_full(self, client, temp_project_with_videos):
        """Should stream full video file with Accept-Ranges header"""
        _, video_id = self._create_and_scan(client, temp_project_with_videos)

        response = client.get(f"/api/videos/{video_id}/stream")
        assert response.status_code == 200
        assert response.headers.get("accept-ranges") == "bytes"
        assert response.headers.get("content-type") == "video/mp4"
        assert len(response.content) > 0

    def test_stream_video_range(self, client, temp_project_with_videos):
        """Should return 206 with partial content for Range request"""
        _, video_id = self._create_and_scan(client, temp_project_with_videos)

        response = client.get(
            f"/api/videos/{video_id}/stream",
            headers={"Range": "bytes=0-5"}
        )
        assert response.status_code == 206
        assert "content-range" in response.headers
        assert response.headers["content-range"].startswith("bytes 0-5/")
        assert len(response.content) == 6

    def test_stream_video_not_found(self, client):
        """Should return 404 for non-existent video"""
        response = client.get("/api/videos/999/stream")
        assert response.status_code == 404


class TestGetWaveform:
    """Tests for GET /api/videos/{video_id}/waveform"""

    def _create_and_scan(self, client, folder):
        """Helper: create project, scan inbox, return (project_id, first_video)"""
        resp = client.post("/api/projects", json={
            "name": "Waveform Project",
            "folder_path": str(folder)
        })
        project_id = resp.json()["id"]
        client.post(f"/api/projects/{project_id}/scan")
        videos = client.get(f"/api/videos/project/{project_id}").json()
        return project_id, videos[0]

    def test_get_waveform_cached(self, client, temp_project_with_videos):
        """Should return cached waveform data without calling FFmpeg"""
        import json
        _, video = self._create_and_scan(client, temp_project_with_videos)
        video_id = video["id"]
        stem = video["filename"].replace(".mp4", "")

        # Pre-create cache file
        output_dir = temp_project_with_videos / "output"
        output_dir.mkdir(exist_ok=True)
        cache_data = {"peaks": [[-0.1, 0.2], [-0.05, 0.15]], "duration": 10.0, "count": 2}
        cache_file = output_dir / f"{stem}_waveform.json"
        with open(cache_file, "w") as f:
            json.dump(cache_data, f)

        response = client.get(f"/api/videos/{video_id}/waveform")
        assert response.status_code == 200
        data = response.json()
        assert data["peaks"] == [[-0.1, 0.2], [-0.05, 0.15]]
        assert data["duration"] == 10.0
        assert data["count"] == 2

    def test_get_waveform_not_found(self, client):
        """Should return 404 for non-existent video"""
        response = client.get("/api/videos/999/waveform")
        assert response.status_code == 404

    def test_get_waveform_file_missing(self, client, temp_project_with_videos):
        """Should return 404 when video file is missing from disk"""
        _, video = self._create_and_scan(client, temp_project_with_videos)
        video_id = video["id"]

        # Delete the actual fake mp4 file from disk
        import os
        file_path = temp_project_with_videos / "inbox" / video["filename"]
        os.remove(file_path)

        response = client.get(f"/api/videos/{video_id}/waveform")
        assert response.status_code == 404
