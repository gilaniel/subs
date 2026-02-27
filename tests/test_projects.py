# Tests for Projects Router
import pytest


class TestListProjects:
    """Tests for GET /api/projects"""
    
    def test_list_projects_empty(self, client):
        """Should return empty list when no projects exist"""
        response = client.get("/api/projects")
        assert response.status_code == 200
        assert response.json() == []
    
    def test_list_projects_with_data(self, client, temp_project_folder):
        """Should return list of projects"""
        # Create a project first
        client.post("/api/projects", json={
            "name": "Test Project",
            "folder_path": str(temp_project_folder)
        })
        
        response = client.get("/api/projects")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 1
        assert data[0]["name"] == "Test Project"


class TestCreateProject:
    """Tests for POST /api/projects"""
    
    def test_create_project_success(self, client, temp_project_folder):
        """Should create project with valid data"""
        response = client.post("/api/projects", json={
            "name": "My Project",
            "folder_path": str(temp_project_folder)
        })
        
        assert response.status_code == 201
        data = response.json()
        assert data["name"] == "My Project"
        assert data["folder_path"] == str(temp_project_folder)
        assert data["video_count"] == 0
        assert "id" in data
    
    def test_create_project_invalid_folder(self, client):
        """Should return 400 when folder does not exist"""
        response = client.post("/api/projects", json={
            "name": "Bad Project",
            "folder_path": "C:/non/existent/path"
        })
        
        assert response.status_code == 400
        assert "does not exist" in response.json()["detail"]
    
    def test_create_project_duplicate_folder(self, client, temp_project_folder):
        """Should return 400 when folder already used by another project"""
        # Create first project
        client.post("/api/projects", json={
            "name": "First Project",
            "folder_path": str(temp_project_folder)
        })
        
        # Try to create second with same folder
        response = client.post("/api/projects", json={
            "name": "Second Project",
            "folder_path": str(temp_project_folder)
        })
        
        assert response.status_code == 400
        assert "already exists" in response.json()["detail"]


class TestGetProject:
    """Tests for GET /api/projects/{id}"""
    
    def test_get_project_success(self, client, temp_project_folder):
        """Should return project by ID"""
        # Create project
        create_response = client.post("/api/projects", json={
            "name": "Test Project",
            "folder_path": str(temp_project_folder)
        })
        project_id = create_response.json()["id"]
        
        # Get project
        response = client.get(f"/api/projects/{project_id}")
        assert response.status_code == 200
        assert response.json()["name"] == "Test Project"
    
    def test_get_project_not_found(self, client):
        """Should return 404 when project does not exist"""
        response = client.get("/api/projects/999")
        assert response.status_code == 404


class TestUpdateProject:
    """Tests for PUT /api/projects/{id}"""
    
    def test_update_project_name(self, client, temp_project_folder):
        """Should update project name"""
        # Create project
        create_response = client.post("/api/projects", json={
            "name": "Old Name",
            "folder_path": str(temp_project_folder)
        })
        project_id = create_response.json()["id"]
        
        # Update name
        response = client.put(f"/api/projects/{project_id}", json={
            "name": "New Name"
        })
        
        assert response.status_code == 200
        assert response.json()["name"] == "New Name"
    
    def test_update_project_not_found(self, client):
        """Should return 404 when project does not exist"""
        response = client.put("/api/projects/999", json={"name": "Test"})
        assert response.status_code == 404


class TestDeleteProject:
    """Tests for DELETE /api/projects/{id}"""
    
    def test_delete_project_success(self, client, temp_project_folder):
        """Should delete project"""
        # Create project
        create_response = client.post("/api/projects", json={
            "name": "To Delete",
            "folder_path": str(temp_project_folder)
        })
        project_id = create_response.json()["id"]
        
        # Delete
        response = client.delete(f"/api/projects/{project_id}")
        assert response.status_code == 204
        
        # Verify deleted
        get_response = client.get(f"/api/projects/{project_id}")
        assert get_response.status_code == 404
    
    def test_delete_project_not_found(self, client):
        """Should return 404 when project does not exist"""
        response = client.delete("/api/projects/999")
        assert response.status_code == 404


class TestScanInbox:
    """Tests for POST /api/projects/{id}/scan"""
    
    def test_scan_inbox_with_videos(self, client, temp_project_with_videos):
        """Should find MP4 files in inbox"""
        # Create project
        create_response = client.post("/api/projects", json={
            "name": "Video Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        
        # Scan inbox
        response = client.post(f"/api/projects/{project_id}/scan")
        assert response.status_code == 200
        data = response.json()
        assert data["new_videos"] == 3
        assert data["total_videos"] == 3
    
    def test_scan_inbox_no_duplicates(self, client, temp_project_with_videos):
        """Should not add duplicate videos on rescan"""
        # Create project
        create_response = client.post("/api/projects", json={
            "name": "Video Project",
            "folder_path": str(temp_project_with_videos)
        })
        project_id = create_response.json()["id"]
        
        # First scan
        client.post(f"/api/projects/{project_id}/scan")
        
        # Second scan - should find no new videos
        response = client.post(f"/api/projects/{project_id}/scan")
        data = response.json()
        assert data["new_videos"] == 0
        assert data["total_videos"] == 3
