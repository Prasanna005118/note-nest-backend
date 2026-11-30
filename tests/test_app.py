import tempfile
import unittest
from pathlib import Path

import app as service


class NoteNestApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        service.INSTANCE_DIR = root
        service.JOBS_DIR = root / "jobs"
        service.DB_PATH = root / "jobs.sqlite3"
        service.initialize_store()
        self.client = service.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_accepts_youtube_watch_url(self):
        self.assertEqual(
            service.validate_source_url("https://www.youtube.com/watch?v=abc123"),
            "https://www.youtube.com/watch?v=abc123",
        )

    def test_rejects_non_youtube_and_non_https_urls(self):
        for url in ("http://youtube.com/watch?v=x", "https://example.com/video", "file:///etc/passwd"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    service.validate_source_url(url)

    def test_transcribe_rejects_invalid_json_and_url(self):
        self.assertEqual(self.client.post("/transcribe", json=[]).status_code, 400)
        self.assertEqual(self.client.post("/transcribe", json={"url": "https://example.com"}).status_code, 400)

    def test_status_does_not_accept_path_traversal_or_unknown_jobs(self):
        self.assertEqual(self.client.get("/jobs/../../etc/passwd").status_code, 404)
        self.assertEqual(self.client.get("/download/" + "a" * 32).status_code, 404)


if __name__ == "__main__":
    unittest.main()
