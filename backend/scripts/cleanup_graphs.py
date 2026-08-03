import sys
import os
import sqlite3

# Ensure backend directory is in path so we can import app modules
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.core.config import get_settings
from app.db.database import get_db

def cleanup_duplicates():
    print("Cleaning up duplicate graph templates...")
    db = get_db()
    with db.connect() as conn:
        conn.execute("DELETE FROM knowledge_templates WHERE template_type = 'graph'")
    print("All graph templates deleted.")

if __name__ == "__main__":
    cleanup_duplicates()
