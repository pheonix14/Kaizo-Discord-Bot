"""Vercel serverless entrypoint for the `kserver/` control panel."""

import sys
from pathlib import Path

KSERVER_ROOT = Path(__file__).resolve().parent.parent
if str(KSERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(KSERVER_ROOT))

from app import app  # noqa: E402, F401
