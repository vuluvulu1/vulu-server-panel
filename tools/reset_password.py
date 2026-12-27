"""Unutulan panel şifresini sıfırlar. Asıl kod app/reset_password.py içindedir (indirilen pakette de bulunsun diye)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.reset_password import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
