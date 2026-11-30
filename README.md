# NoteNest audio-to-sheet backend

A Flask service that downloads a YouTube audio track, estimates pitches with Basic Pitch, and exports the MIDI score to PDF with MuseScore.

## Requirements

- Python 3.10–3.11 (Basic Pitch dependency compatibility)
- `yt-dlp`
- Spotify Basic Pitch CLI (`basic-pitch`)
- MuseScore CLI (`mscore`)

Install Python dependencies in a virtual environment:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

The API listens on port 5001 by default. Configure `PORT` and `CORS_ORIGINS` for deployment. Runtime state is written beneath `instance/`; do not commit this directory.

## Processing workflow

```mermaid
flowchart TD
  Client -->|POST /transcribe| API[Flask API]
  API --> Validate[Validate HTTPS YouTube URL]
  Validate --> Job[Create persistent SQLite job]
  Job --> Worker[Background worker]
  Worker --> YTDLP[yt-dlp downloads audio]
  YTDLP --> Pitch[Basic Pitch creates MIDI]
  Pitch --> Score[MuseScore exports PDF]
  Score --> Done[Persist completed / failed state]
  Client -->|GET /jobs/:id| Status[Job status]
  Client -->|GET /download/:id| PDF[PDF download by opaque job ID]
```

Each job gets a random 128-bit identifier and a private workspace under `instance/jobs/<job-id>/`. No command is assembled from shell text: each tool is invoked with an argument list and `shell=False` (the Python default). The service accepts HTTPS YouTube URLs only.

## API

### Submit a transcription

`POST /transcribe`

```json
{ "url": "https://www.youtube.com/watch?v=..." }
```

Returns HTTP 202:

```json
{
  "jobId": "32-character-hex-id",
  "status": "queued",
  "statusUrl": "/jobs/32-character-hex-id"
}
```

### Check status

`GET /jobs/<job-id>`

Statuses: `queued`, `downloading`, `transcribing`, `rendering`, `completed`, `failed`. A completed response includes a `downloadUrl`; a failed response includes a sanitized error.

### Download result

`GET /download/<job-id>`

Only a completed job's generated PDF can be downloaded. Clients cannot supply filesystem paths.

## Operational limitations

The SQLite job record persists across restarts, but the worker runs in a daemon thread in the web process. For production or multiple Gunicorn workers, move execution to a dedicated queue (for example Celery/RQ) and use a shared database/object store. Add authentication, per-user quotas, retention/cleanup and SSRF/network-egress controls before exposing this service publicly.
