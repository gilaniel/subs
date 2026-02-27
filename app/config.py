# Subtitle Dashboard Configuration
from pydantic_settings import BaseSettings
from functools import lru_cache
from pathlib import Path


class Settings(BaseSettings):
    # API Keys
    sonix_api_key: str = ""
    gemini_api_key: str = ""
    
    # Database
    database_url: str = "sqlite:///./subs.db"
    
    # FFmpeg
    ffmpeg_path: str = "./ffmpeg.exe"
    
    # Paths
    base_dir: Path = Path(__file__).parent.parent

    # Video Splitter
    max_segment_sec: int = 420       # 7 min — max segment length for splitting
    min_split_sec: int = 240         # 4 min — earliest point to search for split
    
    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


@lru_cache
def get_settings() -> Settings:
    return Settings()
