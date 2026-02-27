# TranscriptionResult model
from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, Boolean
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.database import Base


class TranscriptionResult(Base):
    __tablename__ = "transcription_results"

    id = Column(Integer, primary_key=True, index=True)
    video_file_id = Column(Integer, ForeignKey("video_files.id"), nullable=False, unique=True)
    json_path = Column(String(500), nullable=False)  # Path to JSON file on disk
    provider = Column(String(50), default="sonix")  # sonix, whisper, etc.
    vtt_exported = Column(Boolean, default=False)
    json_exported = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    video = relationship("VideoFile", back_populates="transcription")

    def __repr__(self):
        return f"<TranscriptionResult(id={self.id}, provider='{self.provider}')>"
