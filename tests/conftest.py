# Test fixtures and configuration
import pytest
import tempfile
import shutil
import os
from pathlib import Path
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient

from app.database import Base, get_db
from app.main import app
# Import models so they register with Base.metadata
from app.models import Project, VideoFile, TranscriptionResult


@pytest.fixture(scope="function")
def test_engine():
    """Create a test engine with shared in-memory SQLite"""
    # Use file-based temp database for reliable test isolation
    temp_db_fd, temp_db_path = tempfile.mkstemp(suffix=".db")
    os.close(temp_db_fd)
    
    engine = create_engine(
        f"sqlite:///{temp_db_path}",
        connect_args={"check_same_thread": False}
    )
    
    # Create all tables
    Base.metadata.create_all(bind=engine)
    
    yield engine
    
    # Cleanup
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    try:
        os.unlink(temp_db_path)
    except:
        pass


@pytest.fixture(scope="function")
def test_db(test_engine):
    """Create a test database session"""
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    db = TestSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="function")
def client(test_engine):
    """Create a test client with overridden database dependency"""
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    
    def override_get_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()
    
    app.dependency_overrides[get_db] = override_get_db
    
    with TestClient(app) as test_client:
        yield test_client
    
    app.dependency_overrides.clear()


@pytest.fixture(scope="function")
def temp_project_folder():
    """Create a temporary folder for project tests"""
    temp_dir = tempfile.mkdtemp(prefix="test_project_")
    temp_path = Path(temp_dir)
    
    # Create inbox subfolder
    inbox = temp_path / "inbox"
    inbox.mkdir()
    
    yield temp_path
    
    # Cleanup
    shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.fixture(scope="function")
def temp_project_with_videos(temp_project_folder):
    """Create a temporary folder with fake MP4 files"""
    inbox = temp_project_folder / "inbox"
    
    # Create some fake MP4 files
    for i in range(3):
        (inbox / f"video_{i}.mp4").write_text("fake video content")
    
    yield temp_project_folder
