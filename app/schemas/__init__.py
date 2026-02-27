# Pydantic schemas for API
from pydantic import BaseModel, Field
from datetime import datetime
from typing import Optional, List
from enum import Enum


# === Status Enum ===
class VideoStatusEnum(str, Enum):
    new = "new"
    processing = "processing"
    done = "done"
    error = "error"


# === Project Schemas ===
class ProjectBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    folder_path: str = Field(..., min_length=1, max_length=500)


class ProjectCreate(ProjectBase):
    pass


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    folder_path: Optional[str] = Field(None, min_length=1, max_length=500)


class ProjectResponse(ProjectBase):
    id: int
    created_at: datetime
    updated_at: Optional[datetime] = None
    video_count: int = 0

    class Config:
        from_attributes = True


# === VideoFile Schemas ===
class VideoFileBase(BaseModel):
    filename: str
    relative_path: str
    status: VideoStatusEnum = VideoStatusEnum.new
    language: str = "ru"


class VideoFileResponse(VideoFileBase):
    id: int
    project_id: int
    discovered_at: datetime
    processed_at: Optional[datetime] = None
    error_message: Optional[str] = None
    has_transcription: bool = False
    file_size: Optional[int] = None
    duration: Optional[float] = None
    codec: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    scenario_path: Optional[str] = None
    verify_status: str = "idle"
    verify_error: Optional[str] = None
    proof_status: str = "not_started"
    proof_edit_count: int = 0
    enrich_status: str = "idle"
    enrich_error: Optional[str] = None

    class Config:
        from_attributes = True


# === Transcription Schemas ===
class TranscriptionResponse(BaseModel):
    id: int
    video_file_id: int
    json_path: str
    provider: str
    vtt_exported: bool
    json_exported: bool
    created_at: datetime

    class Config:
        from_attributes = True


# === Processing Schemas ===
class ProcessRequest(BaseModel):
    language: str = Field(default="ru", pattern="^(ru|en|fr)$")


class ProcessStatus(BaseModel):
    status: VideoStatusEnum
    progress: Optional[int] = None
    error_message: Optional[str] = None


# === Language Update ===
class UpdateLanguageRequest(BaseModel):
    language: str = Field(..., pattern="^(ru|en|fr)$")


# === Scenario ===
class UpdateScenarioRequest(BaseModel):
    scenario_path: Optional[str] = None  # null = clear


# === Verification ===
class VerifyResponse(BaseModel):
    message: str
    json_path: str
    changes_count: int
