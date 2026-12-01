"""Tests for bundle module."""

import json
import tempfile
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jev_evidence.bundle import (  # noqa: E402
    BundleManifest,
    create_bundle,
    extract_bundle,
    verify_bundle,
    iter_bundle_files,
    bundle_to_json,
)


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmpdir.name) / "11111111-1111-4111-8111-111111111111"
        self.run_dir.mkdir()

        # Create sample files
        (self.run_dir / "events.jsonl").write_text(
            '{"event_id": "1", "event_type": "run_started"}\n'
            '{"event_id": "2", "event_type": "decision"}\n'
        )
        (self.run_dir / "manifest.json").write_text(
            json.dumps({
                "schema_version": 1,
                "evidence_version": "jev-evidence-v1",
                "run_id": "11111111-1111-4111-8111-111111111111",
                "mode": "jev_sorengame_experiment",
                "status": "completed",
                "started_at": "2026-01-01T00:00:00Z",
                "finished_at": "2026-01-01T01:00:00Z",
                "config": {"model": "jev-1.13.0"},
            })
        )
        (self.run_dir / "report.json").write_text(
            json.dumps({
                "schema_version": 1,
                "evidence_version": "jev-evidence-v1",
                "run_id": "11111111-1111-4111-8111-111111111111",
                "status": "completed",
                "finished_at": "2026-01-01T01:00:00Z",
                "summary": {"pure_jev": True},
            })
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_create_bundle_gz(self):
        bundle_path = Path(self.tmpdir.name) / "bundle.tar.gz"
        manifest = create_bundle(self.run_dir, bundle_path, compression="gz")

        self.assertTrue(bundle_path.exists())
        self.assertEqual(manifest.run_id, self.run_dir.name)
        self.assertEqual(manifest.file_count, 3)
        self.assertGreater(manifest.total_bytes, 0)
        # Files are prefixed with run_id in the archive
        expected_files = {
            f"{self.run_dir.name}/events.jsonl",
            f"{self.run_dir.name}/manifest.json",
            f"{self.run_dir.name}/report.json",
        }
        self.assertEqual(set(manifest.files), expected_files)

    def test_create_bundle_no_compression(self):
        bundle_path = Path(self.tmpdir.name) / "bundle.tar"
        manifest = create_bundle(self.run_dir, bundle_path, compression=None)

        self.assertTrue(bundle_path.exists())
        self.assertEqual(manifest.file_count, 3)

    def test_verify_bundle(self):
        bundle_path = Path(self.tmpdir.name) / "bundle.tar.gz"
        create_bundle(self.run_dir, bundle_path, compression="gz")

        manifest = verify_bundle(bundle_path)

        self.assertEqual(manifest.run_id, self.run_dir.name)
        self.assertEqual(manifest.file_count, 3)
        self.assertGreater(manifest.total_bytes, 0)

    def test_extract_bundle(self):
        bundle_path = Path(self.tmpdir.name) / "bundle.tar.gz"
        create_bundle(self.run_dir, bundle_path, compression="gz")

        extract_dir = Path(self.tmpdir.name) / "extracted"
        extracted_run_dir = extract_bundle(bundle_path, extract_dir)

        self.assertTrue(extracted_run_dir.is_dir())
        self.assertTrue((extracted_run_dir / "events.jsonl").exists())
        self.assertTrue((extracted_run_dir / "manifest.json").exists())
        self.assertTrue((extracted_run_dir / "report.json").exists())

    def test_iter_bundle_files(self):
        bundle_path = Path(self.tmpdir.name) / "bundle.tar.gz"
        create_bundle(self.run_dir, bundle_path, compression="gz")

        files = list(iter_bundle_files(bundle_path))
        self.assertEqual(len(files), 3)

        # Files are prefixed with run_id in the archive
        expected_names = {
            f"{self.run_dir.name}/events.jsonl",
            f"{self.run_dir.name}/manifest.json",
            f"{self.run_dir.name}/report.json",
        }
        names = {name for name, _ in files}
        self.assertEqual(names, expected_names)

        for name, content in files:
            self.assertIsInstance(content, bytes)
            self.assertGreater(len(content), 0)

    def test_bundle_to_json(self):
        bundle_path = Path(self.tmpdir.name) / "bundle.tar.gz"
        create_bundle(self.run_dir, bundle_path, compression="gz")

        data = bundle_to_json(bundle_path)

        self.assertIn("manifest", data)
        self.assertIn("files", data)
        self.assertEqual(len(data["files"]), 3)

        # Check base64 encoding
        import base64
        for name, encoded in data["files"].items():
            decoded = base64.b64decode(encoded)
            self.assertIsInstance(decoded, bytes)
            self.assertGreater(len(decoded), 0)

    def test_bundle_manifest_to_from_dict(self):
        manifest = BundleManifest(
            run_id="test-run",
            created_at="2026-01-01T00:00:00Z",
            file_count=3,
            total_bytes=1024,
            files=("events.jsonl", "manifest.json", "report.json"),
        )

        d = manifest.to_dict()
        self.assertEqual(d["run_id"], "test-run")
        self.assertEqual(d["file_count"], 3)

        restored = BundleManifest.from_dict(d)
        self.assertEqual(restored.run_id, manifest.run_id)
        self.assertEqual(restored.file_count, manifest.file_count)


if __name__ == "__main__":
    unittest.main()