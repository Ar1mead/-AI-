"""Start the QQBOT operator review panel.

Usage (from project root):
    "E:\\QQBOT\\VoiceStudio\\venv\\Scripts\\python.exe" scripts/review_panel.py

Then open http://127.0.0.1:8765 in a browser. Ctrl+C to stop.
Binds to loopback only; no external network access.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qqbot_host.review_ui import serve  # noqa: E402

if __name__ == "__main__":
    serve(
        queue_path=ROOT / ".qqbot-data" / "review_queue.json",
        settings_path=ROOT / ".qqbot-data" / "review_settings.json",
    )
