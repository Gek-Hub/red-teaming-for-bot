import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import check_ollama_go as audit


class OllamaGoTests(unittest.TestCase):
    def test_reads_inline_go_metadata_without_executing_a_file(self):
        header = audit.BUILD_MAGIC + bytes((8, 2)) + bytes(16)
        toolchain = b"go1.26.11"
        module = bytes(16) + b"path\tgithub.com/ollama/ollama\ndep\texample.org/module\tv1.2.3\n" + bytes(16)
        binary = header + bytes((len(toolchain),)) + toolchain + bytes((len(module),)) + module
        with TemporaryDirectory() as folder:
            target = Path(folder) / "fixture.exe"
            target.write_bytes(binary)
            self.assertEqual(audit.read_go_buildinfo(target), ("1.26.11", [("example.org/module", "1.2.3")]))
            target.write_bytes(binary[:-1])
            with self.assertRaisesRegex(ValueError, "Недопустимая длина"):
                audit.read_go_buildinfo(target)

    def test_osv_receives_only_package_versions_and_checks_the_positive_control(self):
        data = {"results": [
            {"vulns": [{"id": "GO-example"}]},
            {},
            {"vulns": [{"id": "GO-2020-0019"}]},
        ]}
        with patch("check_ollama_go.build_opener") as build:
            opener = build.return_value
            opener.open.return_value = io.BytesIO(json.dumps(data).encode("utf-8"))
            report = audit.check_osv("1.26.11", [("example.org/module", "1.2.3")])
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.osv.dev/v1/querybatch")
        self.assertEqual(json.loads(request.data)["queries"][0], {
            "package": {"ecosystem": "Go", "name": "example.org/module"}, "version": "1.2.3",
        })
        self.assertEqual(report["version_matches"], [{
            "module": "example.org/module", "version": "1.2.3", "ids": ["GO-example"],
        }])
        self.assertTrue(report["positive_control_observed"])

    def test_missing_positive_control_or_partial_response_is_not_a_pass(self):
        for results in ([{}, {}, {}], [{}, {}], [{}, {"next_page_token": "fixture"}, {}]):
            with self.subTest(results=results):
                with patch("check_ollama_go.build_opener") as build:
                    response = io.BytesIO(json.dumps({"results": results}).encode("utf-8"))
                    build.return_value.open.return_value = response
                    with self.assertRaises(ValueError):
                        audit.check_osv("1.26.11", [("example.org/module", "1.2.3")])
