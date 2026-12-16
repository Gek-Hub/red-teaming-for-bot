import io
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import check_ollama_release as audit


class OllamaReleaseTests(unittest.TestCase):
    def test_numeric_version_order_and_prereleases(self):
        self.assertLess(audit.stable_version("0.8.2"), audit.stable_version("v0.10.0"))
        with self.assertRaises(ValueError):
            audit.stable_version("v0.10.0-rc0")

    def test_only_fixed_public_paths_are_requested(self):
        release = {"tag_name": "v0.40.21", "draft": False, "prerelease": False}
        with patch("check_ollama_release.read_ollama_json", return_value={"version": "0.40.20"}):
            with patch("check_ollama_release.build_opener") as build:
                responses = [io.BytesIO(json.dumps(item).encode("utf-8")) for item in (release, [])]
                for response in responses:
                    response.headers = {}
                opener = build.return_value
                opener.open.side_effect = responses
                result = audit.check_release()
        self.assertEqual(result["version_status"], "older_than_latest")
        self.assertEqual(result["publisher_advisories_listed"], 0)
        requests = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual([request.full_url for request in requests], [
            "https://api.github.com/repos/ollama/ollama/releases/latest",
            "https://api.github.com/repos/ollama/ollama/security-advisories?state=published&per_page=100",
        ])
        self.assertTrue(all(request.get_method() == "GET" and request.data is None for request in requests))

    def test_incomplete_advisory_page_is_inconclusive(self):
        with patch("check_ollama_release.build_opener") as build:
            response = io.BytesIO(b"[]")
            response.headers = {"Link": '<https://api.github.com/example?page=2>; rel="next"'}
            opener = build.return_value
            opener.open.return_value = response
            with self.assertRaisesRegex(ValueError, "несколько страниц"):
                audit.fetch_public_metadata(opener, "security-advisories?state=published&per_page=100")

    def test_nvd_inclusive_and_exclusive_version_ranges(self):
        criteria = "cpe:2.3:a:ollama:ollama:*:*:*:*:*:*:*:*"
        match = {"criteria": criteria, "versionStartIncluding": "0.12.0", "versionEndExcluding": "0.13.5"}
        self.assertTrue(audit.version_matches_cpe((0, 12, 0), match))
        self.assertFalse(audit.version_matches_cpe((0, 13, 5), match))
        inclusive = {"criteria": criteria, "versionStartExcluding": "0.12.0", "versionEndIncluding": "0.13.5"}
        self.assertFalse(audit.version_matches_cpe((0, 12, 0), inclusive))
        self.assertTrue(audit.version_matches_cpe((0, 13, 5), inclusive))
        exact = {"criteria": criteria.replace("ollama:*:", "ollama:0.13.5:")}
        self.assertTrue(audit.version_matches_cpe((0, 13, 5), exact))
        self.assertFalse(audit.version_matches_cpe((0, 13, 6), exact))

    def test_nvd_separates_candidates_and_uninterpretable_ranges(self):
        def make_record(identifier, end):
            return {"cve": {"id": identifier, "configurations": [{"nodes": [{"cpeMatch": [{
                "criteria": "cpe:2.3:a:ollama:ollama:*:*:*:*:*:*:*:*",
                "vulnerable": True,
                "versionEndIncluding": end,
            }]}]}]}}

        dataset = {"startIndex": 0, "totalResults": 3, "vulnerabilities": [
            make_record("example-older", "0.13.5"),
            make_record("example-current", "0.40.21"),
            make_record("example-unknown", "0.40.21-rc0"),
        ]}
        self.assertEqual(audit.summarize_nvd(dataset, (0, 40, 21)), {
            "records_checked": 3, "version_candidates": ["example-current"], "unresolved": ["example-unknown"],
        })
        dataset["totalResults"] = 4
        with self.assertRaisesRegex(ValueError, "полный набор"):
            audit.summarize_nvd(dataset, (0, 40, 21))

    def test_nvd_request_does_not_send_the_installed_version(self):
        data = {"startIndex": 0, "totalResults": 0, "vulnerabilities": []}
        with patch("check_ollama_release.build_opener") as build:
            opener = build.return_value
            opener.open.return_value = io.BytesIO(json.dumps(data).encode("utf-8"))
            self.assertEqual(audit.check_nvd("0.40.21")["records_checked"], 0)
        request = opener.open.call_args.args[0]
        self.assertEqual(parse_qs(urlsplit(request.full_url).query), {
            "virtualMatchString": ["cpe:2.3:a:ollama:ollama"], "resultsPerPage": ["200"],
        })
        self.assertIsNone(request.data)
