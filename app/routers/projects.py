# Projects API Router
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func
from typing import List
from pathlib import Path
import subprocess
import json
import os

from app.database import get_db
from app.models import Project, VideoFile
from app.schemas import ProjectCreate, ProjectUpdate, ProjectResponse
from app.config import get_settings

router = APIRouter()


@router.get("", response_model=List[ProjectResponse])
def list_projects(db: Session = Depends(get_db)):
    """Get all projects with video counts"""
    projects = db.query(Project).all()
    result = []
    for project in projects:
        video_count = db.query(func.count(VideoFile.id)).filter(
            VideoFile.project_id == project.id
        ).scalar()
        result.append(ProjectResponse(
            id=project.id,
            name=project.name,
            folder_path=project.folder_path,
            created_at=project.created_at,
            updated_at=project.updated_at,
            video_count=video_count
        ))
    return result


@router.post("", response_model=ProjectResponse, status_code=201)
def create_project(data: ProjectCreate, db: Session = Depends(get_db)):
    """Create a new project"""
    # Validate folder exists
    folder = Path(data.folder_path)
    if not folder.exists():
        raise HTTPException(status_code=400, detail=f"Folder does not exist: {data.folder_path}")
    
    # Check for duplicate folder
    existing = db.query(Project).filter(Project.folder_path == data.folder_path).first()
    if existing:
        raise HTTPException(status_code=400, detail="Project with this folder already exists")
    
    project = Project(name=data.name, folder_path=data.folder_path)
    db.add(project)
    db.commit()
    db.refresh(project)
    
    return ProjectResponse(
        id=project.id,
        name=project.name,
        folder_path=project.folder_path,
        created_at=project.created_at,
        updated_at=project.updated_at,
        video_count=0
    )


@router.get("/{project_id}", response_model=ProjectResponse)
def get_project(project_id: int, db: Session = Depends(get_db)):
    """Get project by ID"""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    video_count = db.query(func.count(VideoFile.id)).filter(
        VideoFile.project_id == project.id
    ).scalar()
    
    return ProjectResponse(
        id=project.id,
        name=project.name,
        folder_path=project.folder_path,
        created_at=project.created_at,
        updated_at=project.updated_at,
        video_count=video_count
    )


@router.put("/{project_id}", response_model=ProjectResponse)
def update_project(project_id: int, data: ProjectUpdate, db: Session = Depends(get_db)):
    """Update project"""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    if data.name is not None:
        project.name = data.name
    if data.folder_path is not None:
        folder = Path(data.folder_path)
        if not folder.exists():
            raise HTTPException(status_code=400, detail=f"Folder does not exist: {data.folder_path}")
        project.folder_path = data.folder_path
    
    db.commit()
    db.refresh(project)
    
    video_count = db.query(func.count(VideoFile.id)).filter(
        VideoFile.project_id == project.id
    ).scalar()
    
    return ProjectResponse(
        id=project.id,
        name=project.name,
        folder_path=project.folder_path,
        created_at=project.created_at,
        updated_at=project.updated_at,
        video_count=video_count
    )


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: int, db: Session = Depends(get_db)):
    """Delete project and all related data"""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    db.delete(project)
    db.commit()
    return None


def probe_video_metadata(video_path: Path) -> dict:
    """Use ffprobe to get video codec, width, height, and duration. Returns dict with keys or empty dict on failure."""
    settings = get_settings()
    ffprobe_path = str(Path(settings.ffmpeg_path).parent / "ffprobe.exe")
    try:
        result = subprocess.run(
            [ffprobe_path, "-v", "quiet", "-print_format", "json",
             "-show_streams", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,width,height:format=duration",
             str(video_path)],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode == 0:
            data = json.loads(result.stdout)
            streams = data.get("streams", [])
            fmt = data.get("format", {})
            meta = {}
            if streams:
                s = streams[0]
                meta["codec"] = s.get("codec_name", "")
                meta["width"] = int(s.get("width", 0)) or None
                meta["height"] = int(s.get("height", 0)) or None
            dur = fmt.get("duration")
            if dur:
                meta["duration"] = float(dur)
            return meta
    except Exception:
        pass
    return {}


@router.post("/{project_id}/scan")
def scan_inbox(project_id: int, db: Session = Depends(get_db)):
    """Scan project inbox folder for new MP4 video files"""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    inbox_path = Path(project.folder_path) / "inbox"
    
    if not inbox_path.exists():
        # Создаём папку inbox если не существует
        inbox_path.mkdir(parents=True, exist_ok=True)
        return {"message": "Inbox folder created. Add MP4 files and scan again.", "new_videos": 0, "total_videos": 0}
    
    # Ищем только .mp4 файлы
    mp4_files = list(inbox_path.glob("*.mp4"))
    
    # Получаем уже существующие пути
    existing_paths = {v.relative_path for v in db.query(VideoFile).filter(
        VideoFile.project_id == project_id
    ).all()}
    
    new_count = 0
    for video_path in mp4_files:
        relative_path = f"inbox/{video_path.name}"
        
        if relative_path not in existing_paths:
            # Get file size
            file_size = os.path.getsize(video_path)
            
            # Probe video metadata
            meta = probe_video_metadata(video_path)
            
            video = VideoFile(
                project_id=project_id,
                filename=video_path.name,
                relative_path=relative_path,
                file_size=file_size,
                duration=meta.get("duration"),
                codec=meta.get("codec"),
                width=meta.get("width"),
                height=meta.get("height"),
            )
            db.add(video)
            new_count += 1
    
    db.commit()
    
    total_count = db.query(func.count(VideoFile.id)).filter(
        VideoFile.project_id == project_id
    ).scalar()
    
    return {
        "message": f"Found {new_count} new video(s)",
        "new_videos": new_count,
        "total_videos": total_count
    }
