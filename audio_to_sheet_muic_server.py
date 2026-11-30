"""Compatibility entry point for the NoteNest transcription API."""

from app import app

if __name__ == "__main__":
    app.run(port=5001)
