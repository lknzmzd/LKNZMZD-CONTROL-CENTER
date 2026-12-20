import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app import app, load_registry


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = {"id": "test", "name": "Test", "category": "Engineering", "description": "Example"}

    def write(self, records, name="projects.example.json"):
        (self.root / name).write_text(json.dumps(records), encoding="utf-8")

    def test_example(self):
        self.write([self.project])
        result = load_registry(self.root)
        self.assertEqual(result.source, "example")
        self.assertEqual(result.projects[0].health, "unmonitored")

    def test_local_overrides_example(self):
        self.write([self.project])
        self.write([], "projects.local.json")
        self.assertEqual(load_registry(self.root).source, "local")
        self.assertEqual(load_registry(self.root).projects, [])

    def test_duplicate_rejected(self):
        self.write([self.project, self.project])
        with self.assertRaises(ValueError):
            load_registry(self.root)

    def test_invalid_id(self):
        self.write([{**self.project, "id": "../escape"}])
        with self.assertRaises(ValueError):
            load_registry(self.root)

    def test_health_cannot_be_forged(self):
        self.write([{**self.project, "health": "online"}])
        with self.assertRaises(ValueError):
            load_registry(self.root)

    def test_invalid_local_does_not_fall_back(self):
        self.write([self.project])
        (self.root / "projects.local.json").write_text("invalid")
        with self.assertRaises(ValueError):
            load_registry(self.root)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_health(self):
        self.assertEqual(self.client.get("/api/health").json()["version"], "0.3.0")

    def test_registry(self):
        response = self.client.get("/api/projects")
        self.assertEqual(response.status_code, 200)
        self.assertIn("projects", response.json())
        self.assertTrue(all(p["health"] == "unmonitored" for p in response.json()["projects"]))

    def test_registry_failure_redacted(self):
        with patch("backend.app.load_registry", side_effect=ValueError("private path")):
            response = self.client.get("/api/projects")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private path", response.text)

    def test_read_only(self):
        self.assertEqual(self.client.post("/api/projects", json={}).status_code, 405)
