"""Production launcher.

Reads the port from the PORT env var (injected by Railway and most cloud hosts)
in Python, so it works even when the platform exec's the start command without a
shell — i.e. no reliance on `$PORT` expansion. Falls back to 8000 locally.
"""
import os

import uvicorn

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port)
