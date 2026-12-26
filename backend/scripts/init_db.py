"""Initialize database and create tables."""
import sys
from pathlib import Path

# Allow `python scripts/init_db.py` from backend/ (script dir, not the
# backend root, is what Python puts on sys.path).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import Base, engine
from app.models import Transaction, Prediction, AuditLog

if __name__ == "__main__":
    print("Creating database tables...")
    Base.metadata.create_all(bind=engine)
    print("Database tables created successfully!")

