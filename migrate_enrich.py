"""One-time migration: add enrich_status and enrich_error columns to video_files."""
import sqlite3

conn = sqlite3.connect("subs.db")
cur = conn.cursor()

# Check existing columns
cur.execute("PRAGMA table_info(video_files)")
existing = {r[1] for r in cur.fetchall()}

if "enrich_status" not in existing:
    cur.execute("ALTER TABLE video_files ADD COLUMN enrich_status VARCHAR(20) DEFAULT 'idle'")
    print("Added: enrich_status")
else:
    print("Already exists: enrich_status")

if "enrich_error" not in existing:
    cur.execute("ALTER TABLE video_files ADD COLUMN enrich_error VARCHAR(1000)")
    print("Added: enrich_error")
else:
    print("Already exists: enrich_error")

conn.commit()
conn.close()
print("Migration complete.")
