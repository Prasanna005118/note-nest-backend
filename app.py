from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, jsonify, request, send_file
from flask_cors import CORS

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
JOBS_DIR = INSTANCE_DIR / "jobs"
DB_PATH = INSTANCE_DIR / "jobs.sqlite3"
MAX_CONTENT_LENGTH = 16 * 1024

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH
CORS(app, resources={r"/*": {"origins": [origin.strip() for origin in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",") if origin.strip()]}})

_jobs_lock = threading.Lock()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize_store() -> None:
    INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                error TEXT,
                result_name TEXT
            )
        """)
        connection.commit()


def update_job(job_id: str, *, status: str, error: str | None = None,
               result_name: str | None = None) -> None:
    with sqlite3.connect(DB_PATH) as connection:
        connection.execute(
            "UPDATE jobs SET status = ?, updated_at = ?, error = ?, result_name = ? WHERE id = ?",
            (status, utc_now(), error, result_name, job_id),
        )
        connection.commit()


def read_job(job_id: str) -> dict | None:
    with sqlite3.connect(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return dict(row) if row else None


def validate_source_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("url must be a valid YouTube URL")
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    allowed = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}
    if parsed.scheme != "https" or host not in allowed:
        raise ValueError("Only HTTPS YouTube URLs are supported")
    if host.endswith("youtube.com") and not parsed.path.startswith(("/watch", "/shorts/", "/live/")):
        raise ValueError("Unsupported YouTube URL")
    if host.endswith("youtu.be") and not parsed.path.strip("/"):
        raise ValueError("YouTube video ID is missing")
    return value


def run_process(args: list[str]) -> None:
    subprocess.run(args, check=True, capture_output=True, text=True, timeout=20 * 60)


def process_job(job_id: str, source_url: str) -> None:
    workspace = JOBS_DIR / job_id
    workspace.mkdir(parents=True, exist_ok=False)
    try:
        update_job(job_id, status="downloading")
        audio_template = str(workspace / "source.%(ext)s")
        run_process([
            "yt-dlp", "--no-playlist", "-f", "bestaudio",
            "-o", audio_template, source_url,
        ])
        audio_files = [p for p in workspace.iterdir() if p.is_file() and p.name.startswith("source.")]
        if not audio_files:
            raise FileNotFoundError("Audio download did not produce an output file")
        audio_file = audio_files[0]

        update_job(job_id, status="transcribing")
        run_process(["basic-pitch", str(workspace), str(audio_file)])
        midi_files = list(workspace.glob("*.mid"))
        if not midi_files:
            raise FileNotFoundError("Pitch inference did not produce a MIDI file")
        midi_file = midi_files[0]

        update_job(job_id, status="rendering")
        pdf_file = workspace / f"{job_id}.pdf"
        run_process(["mscore", "--export-to", str(pdf_file), "--force", str(midi_file)])
        if not pdf_file.is_file():
            raise FileNotFoundError("MuseScore did not produce a PDF")
        update_job(job_id, status="completed", result_name=pdf_file.name)
    except subprocess.TimeoutExpired:
        update_job(job_id, status="failed", error="Processing timed out")
    except subprocess.CalledProcessError as exc:
        # Do not persist raw command output; it can contain private URLs or paths.
        update_job(job_id, status="failed", error=f"Processing command failed ({Path(exc.cmd[0]).name})")
    except Exception as exc:
        update_job(job_id, status="failed", error=type(exc).__name__)


@app.errorhandler(413)
def request_too_large(_error):
    return jsonify({"error": "Request body is too large"}), 413


@app.post("/transcribe")
def transcribe():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "A JSON object is required"}), 400
    try:
        source_url = validate_source_url(payload.get("url"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    job_id = uuid.uuid4().hex
    created_at = utc_now()
    with sqlite3.connect(DB_PATH) as connection:
        connection.execute(
            "INSERT INTO jobs (id, status, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (job_id, "queued", created_at, created_at),
        )
        connection.commit()

    worker = threading.Thread(target=process_job, args=(job_id, source_url), daemon=True)
    worker.start()
    return jsonify({"jobId": job_id, "status": "queued", "statusUrl": f"/jobs/{job_id}"}), 202


@app.get("/jobs/<job_id>")
def job_status(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        return jsonify({"error": "Invalid job ID"}), 400
    job = read_job(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    response = {
        "jobId": job["id"],
        "status": job["status"],
        "createdAt": job["created_at"],
        "updatedAt": job["updated_at"],
    }
    if job["error"]:
        response["error"] = job["error"]
    if job["status"] == "completed":
        response["downloadUrl"] = f"/download/{job_id}"
    return jsonify(response)


@app.get("/download/<job_id>")
def download_pdf(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        return jsonify({"error": "Invalid job ID"}), 400
    job = read_job(job_id)
    if not job or job["status"] != "completed" or not job["result_name"]:
        return jsonify({"error": "Completed job not found"}), 404
    expected_name = f"{job_id}.pdf"
    if job["result_name"] != expected_name:
        return jsonify({"error": "Invalid result reference"}), 404
    pdf_path = (JOBS_DIR / job_id / expected_name).resolve()
    if not pdf_path.is_relative_to(JOBS_DIR.resolve()) or not pdf_path.is_file():
        return jsonify({"error": "Result file not found"}), 404
    return send_file(pdf_path, as_attachment=True, download_name="transcription.pdf", mimetype="application/pdf")


initialize_store()

if __name__ == "__main__":
    app.run(port=int(os.getenv("PORT", "5001")))
