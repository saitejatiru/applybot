"""Vercel Python Serverless Function entrypoint for ApplyBot UI and APIs."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("VERCEL", "1")

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auth_store as auth  # noqa: E402
import ui_server as ui  # noqa: E402

auth.ensure_default_accounts()


class handler(ui.ApplyBotUIHandler):
    """Vercel @vercel/python BaseHTTPRequestHandler entrypoint."""
