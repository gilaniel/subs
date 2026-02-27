# Sonix API Client
import httpx
import logging
from typing import Optional
from app.config import get_settings

logger = logging.getLogger(__name__)

SONIX_BASE_URL = "https://api.sonix.ai/v1"


class SonixError(Exception):
    """Custom exception for Sonix API errors"""
    pass


class SonixClient:
    """Wrapper for Sonix.ai REST API"""

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or get_settings().sonix_api_key
        if not self.api_key:
            raise SonixError("SONIX_API_KEY is not configured")
        self.headers = {"Authorization": f"Bearer {self.api_key}"}

    def upload_file(self, file_path: str, language: str = "ru") -> str:
        """
        Upload a media file to Sonix for transcription.
        Returns the media_id.
        """
        logger.info(f"Uploading file to Sonix: {file_path}")
        with open(file_path, 'rb') as f:
            files = {'file': f}
            data = {'language': language}
            response = httpx.post(
                f"{SONIX_BASE_URL}/media",
                headers=self.headers,
                files=files,
                data=data,
                timeout=1800.0  # 30 min timeout for large files
            )

        if response.status_code != 200:
            raise SonixError(f"Upload failed ({response.status_code}): {response.text}")

        media_id = response.json()['id']
        logger.info(f"File uploaded. Media ID: {media_id}")
        return media_id

    def check_status(self, media_id: str) -> str:
        """
        Check transcription status.
        Returns: 'completed', 'failed', or other (still processing).
        """
        response = httpx.get(
            f"{SONIX_BASE_URL}/media/{media_id}",
            headers=self.headers,
            timeout=30.0
        )

        if response.status_code != 200:
            raise SonixError(f"Status check failed ({response.status_code}): {response.text}")

        return response.json()['status']

    def get_transcript(self, media_id: str) -> dict:
        """
        Download the raw transcript JSON from Sonix.
        """
        logger.info(f"Downloading transcript for media {media_id}")
        response = httpx.get(
            f"{SONIX_BASE_URL}/media/{media_id}/transcript.json",
            headers=self.headers,
            timeout=300.0  # 5 min for large transcripts
        )

        if response.status_code != 200:
            raise SonixError(f"Transcript download failed ({response.status_code}): {response.text}")

        return response.json()

    @staticmethod
    def convert_to_standard(sonix_data: dict) -> list:
        """
        Convert Sonix raw JSON to our standard word-level format.

        Output format: [{word, start, end, speaker, type}, ...]
        """
        standard_format = []
        transcript = sonix_data.get('transcript', [])

        for entry in transcript:
            speaker_name = entry.get('speaker', 'speaker_0')
            words = entry.get('words', [])

            for w in words:
                text = w.get('text')
                start = w.get('start_time')
                end = w.get('end_time')

                # Skip words without timestamps
                if start is None or end is None:
                    continue

                item = {
                    "word": text,
                    "start": float(start),
                    "end": float(end),
                    "speaker": speaker_name,
                    "type": "word"
                }
                standard_format.append(item)

        return standard_format
