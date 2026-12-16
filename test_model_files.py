import hashlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import check_model_files as audit


class ModelFilesTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.blobs = self.root / "blobs"
        self.blobs.mkdir()
        self.manifest_path = self.root / audit.MANIFEST_PATH
        self.manifest_path.parent.mkdir(parents=True)

        model_bytes = b"synthetic model data"
        self.model = self.store_blob(model_bytes, "application/vnd.ollama.image.model")
        self.config = self.store_blob(b"{}", "application/vnd.docker.container.image.v1+json")
        self.manifest = {
            "schemaVersion": 2,
            "mediaType": audit.MANIFEST_MEDIA_TYPE,
            "config": self.config,
            "layers": [self.model],
        }
        self.manifest_bytes = json.dumps(self.manifest).encode()
        self.pinned = hashlib.sha256(self.manifest_bytes).hexdigest()
        patcher = patch("check_model_files.MODEL_DIGEST", self.pinned)
        patcher.start()
        self.addCleanup(patcher.stop)

    def store_blob(self, data, media_type):
        digest = hashlib.sha256(data).hexdigest()
        (self.blobs / f"sha256-{digest}").write_bytes(data)
        return {"mediaType": media_type, "digest": f"sha256:{digest}", "size": len(data)}

    def migrated_manifest(self):
        reference = self.store_blob(self.manifest_bytes, audit.MANIFEST_MEDIA_TYPE)
        return {**self.manifest, "layers": [self.model, reference]}

    def test_reads_pinned_original_and_supported_local_manifest(self):
        manifests = [self.manifest_bytes, json.dumps(self.migrated_manifest()).encode()]
        for contents in manifests:
            with self.subTest(migrated=contents != self.manifest_bytes):
                self.manifest_path.write_bytes(contents)
                self.assertEqual(audit.verify_model_files(self.root), (2, 22))

    def test_detects_same_size_change_to_model_data(self):
        self.manifest_path.write_bytes(self.manifest_bytes)
        model_path = self.blobs / self.model["digest"].replace(":", "-")
        model_path.write_bytes(b"x" * self.model["size"])
        with self.assertRaisesRegex(ValueError, "SHA-256 слоя"):
            audit.verify_model_files(self.root)

    def test_detects_missing_or_truncated_layer(self):
        self.manifest_path.write_bytes(self.manifest_bytes)
        config_path = self.blobs / self.config["digest"].replace(":", "-")
        config_path.write_bytes(b"{")
        with self.assertRaisesRegex(ValueError, "Размер слоя"):
            audit.verify_model_files(self.root)
        config_path.unlink()
        with self.assertRaises(FileNotFoundError):
            audit.verify_model_files(self.root)

    def test_detects_changed_local_manifest_despite_original_reference(self):
        manifest = self.migrated_manifest()
        manifest["layers"][0] = self.store_blob(b"other model", self.model["mediaType"])
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "отличается от закреплённого"):
            audit.verify_model_files(self.root)

    def test_upstream_verification_fetches_only_the_public_manifest(self):
        with patch("check_model_files.build_opener") as build:
            open_request = build.return_value.open
            open_request.return_value = io.BytesIO(self.manifest_bytes)
            self.assertEqual(audit.verify_registry_manifest(), len(self.manifest_bytes))
        open_request.assert_called_once()
        request = open_request.call_args.args[0]
        self.assertEqual(
            request.full_url, "https://registry.ollama.ai/v2/library/qwen2.5/manifests/1.5b"
        )
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertIsNone(request.get_header("Authorization"))

    def test_upstream_verification_rejects_registry_drift_and_oversize(self):
        cases = (
            (b'{"schemaVersion":2}', "отличается от закреплённой версии"),
            (b"x" * (audit.MAX_MANIFEST_BYTES + 1), "превышает допустимый размер"),
        )
        for contents, expected_error in cases:
            with self.subTest(expected_error=expected_error):
                with patch("check_model_files.build_opener") as build:
                    build.return_value.open.return_value = io.BytesIO(contents)
                    with self.assertRaisesRegex(ValueError, expected_error):
                        audit.verify_registry_manifest()
