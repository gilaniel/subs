"""Recreate the database with the updated schema."""
from app.database import engine, Base
# Import all models to register them
from app.models import Project, VideoFile, TranscriptionResult

print("Dropping all tables...")
Base.metadata.drop_all(bind=engine)
print("Creating all tables with new schema...")
Base.metadata.create_all(bind=engine)
print("Done! Database recreated with updated schema.")
