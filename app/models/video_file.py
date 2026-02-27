# VideoFile model
from sqlalchemy import Column, Integer, Float, String, DateTime, ForeignKey, Enum
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.database import Base
import enum


class VideoStatus(str, enum.Enum):
    NEW = "new"
    PROCESSING = "processing"
    DONE = "done"
    ERROR = "error"


class VideoFile(Base):
    __tablename__ = "video_files"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)
    filename = Column(String(255), nullable=False)
    relative_path = Column(String(500), nullable=False)
    status = Column(String(20), default=VideoStatus.NEW.value)
    language = Column(String(10), default="ru")  # ru or en
    discovered_at = Column(DateTime(timezone=True), server_default=func.now())
    processed_at = Column(DateTime(timezone=True), nullable=True)
    error_message = Column(String(1000), nullable=True)
    sonix_media_id = Column(String(100), nullable=True)
    scenario_path = Column(String(500), nullable=True)  # path to .txt scenario file
    verify_status = Column(String(20), default="idle")   # idle/uploading/waiting/verifying/done/error
    verify_error = Column(String(1000), nullable=True)
    proof_status = Column(String(20), default="not_started")  # not_started/in_progress/approved
    proof_edit_count = Column(Integer, default=0)
    enrich_status = Column(String(20), default="idle")    # idle/enriching N/M/done/error
    enrich_error = Column(String(1000), nullable=True)

    # Video metadata (populated during scan via ffprobe)
    file_size = Column(Integer, nullable=True)       # bytes
    duration = Column(Float, nullable=True)          # seconds
    codec = Column(String(50), nullable=True)        # e.g. "h264", "hevc"
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)

    # Relationships
    project = relationship("Project", back_populates="videos")
    transcription = relationship("TranscriptionResult", back_populates="video", uselist=False, cascade="all, delete-orphan")

    def __repr__(self):
        return f"<VideoFile(id={self.id}, filename='{self.filename}', status='{self.status}')>"
