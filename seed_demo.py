"""Create two DEMO users for trying the system. Run explicitly: python seed_demo.py

Demo-only accounts (change/remove before any real use):
  alice / demo12345   bob / demo12345
"""
import sqlite3
from werkzeug.security import generate_password_hash

from app import DATABASE, init_db, now_iso

init_db()
db = sqlite3.connect(DATABASE)
for username, email, display in [
    ("alice", "alice@example.com", "Alice Demo"),
    ("bob", "bob@example.com", "Bob Demo"),
]:
    db.execute(
        "INSERT OR IGNORE INTO users (username, email, password_hash, display_name, created_at) VALUES (?,?,?,?,?)",
        (username, email, generate_password_hash("demo12345"), display, now_iso()),
    )
db.commit()
db.close()
print("Demo users ready: alice/demo12345 and bob/demo12345 (demo only)")
