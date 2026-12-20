"""Mirror observations must not imply CI coverage for an unobserved head."""
import contextlib
import http.client
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _ambient_env  # noqa: E402

SPEC = importlib.util.spec_from_file_location("mirror_freshness", Path(__file__).resolve().parents[1] / "scripts/check-mirror-freshness.py")
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)


class TestMirrorFreshness(unittest.TestCase):
    def row(self, sha="a", date="2026-09-05T12:00:00Z"):
        return {"sha": sha * 40, "date": date}

    def test_equal_and_frozen_mirror(self):
        source = self.row()
        result, code = CHECK.compare(source, source, 24, "2026-09-06T12:00:00Z")
        self.assertEqual((result["status"], code), ("equal", 0))
        self.assertEqual(result["source_commit_age_hours"], 24)
        self.assertEqual(result["source_ref_freshness"], "not_checked")
        result, code = CHECK.compare(source, self.row("b", "2026-08-23T12:00:00Z"), 24)
        self.assertEqual((result["status"], code), ("lag_exceeds_threshold", 1))
        self.assertEqual(result["commit_date_gap_hours"], 312)
        self.assertEqual(result["ci_coverage"], "not_checked")

    def test_different_sha_never_becomes_equal_from_dates(self):
        for date in ("2026-09-04T12:00:00Z", "2026-09-05T12:00:00Z", "2026-09-06T12:00:00Z"):
            with self.subTest(date=date):
                result, code = CHECK.compare(self.row(), self.row("b", date), 24)
                self.assertEqual((result["status"], code), ("different_heads", 1))

    def test_invalid_evidence_and_threshold_refused(self):
        for threshold in (-1, float("nan"), float("inf")):
            with self.subTest(threshold=threshold), self.assertRaises(ValueError):
                CHECK.compare(self.row(), self.row(), threshold)
        for bad in ({"sha": "x", "date": "2026-09-05T12:00:00Z"}, self.row(date="2026-09-05T12:00:00")):
            with self.assertRaises(ValueError):
                CHECK.compare(self.row(), bad, 24)

    def test_unknown_errors_are_redacted(self):
        for error in (urllib.error.URLError("private payload"), KeyError("private payload"),
                      http.client.IncompleteRead(b"private payload", 100)):
            out = io.StringIO()
            with mock.patch.object(CHECK, "source_head", return_value=self.row()), mock.patch.object(CHECK, "mirror_head", side_effect=error), contextlib.redirect_stdout(out):
                code = CHECK.main(["--mirror", "owner/repo", "--max-gap-hours", "24"])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(out.getvalue())["status"], "unknown")
            self.assertNotIn("private payload", out.getvalue())

    def test_public_request_is_bounded_and_branch_encoded(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({"sha": "a" * 40, "commit": {"committer": {"date": "2026-09-05T12:00:00Z"}}}).encode()
        with mock.patch.object(CHECK.urllib.request, "urlopen", return_value=response) as request:
            self.assertEqual(CHECK.mirror_head("owner/repo", "feature/check"), self.row())
        argv, kwargs = request.call_args
        self.assertTrue(argv[0].full_url.endswith("feature%2Fcheck"))
        self.assertFalse(argv[0].has_header("Authorization"))
        self.assertEqual(kwargs["timeout"], 15)

    def test_local_ref_is_read_without_moving_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], stderr=subprocess.DEVNULL, text=True).strip()
            git("init")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-m", "fixture")
            before = git("rev-parse", "HEAD")
            source = CHECK.source_head(tmp, "HEAD")
            self.assertEqual(source["sha"], before)
            self.assertEqual(source["source_ref"], git("symbolic-ref", "HEAD"))
            self.assertEqual(source["requested_ref"], "HEAD")
            for ref in ("HEAD", before):
                with self.subTest(ref=ref):
                    out = io.StringIO()
                    with mock.patch.object(CHECK, "mirror_head", return_value={"sha": before, "date": source["date"]}), contextlib.redirect_stdout(out):
                        code = CHECK.main(["--repo", tmp, "--source-ref", ref, "--mirror", "owner/repo", "--max-gap-hours", "24"])
                    result = json.loads(out.getvalue())
                    self.assertEqual((result["status"], code), ("equal", 0))
                    self.assertEqual(result["source"]["requested_ref"], ref)
                    self.assertEqual(result["source"]["source_ref"], source["source_ref"] if ref == "HEAD" else before)
                    self.assertEqual(result["source"]["date"], source["date"])
                    expected_age = (CHECK.timestamp(result["observed_at"]) - CHECK.timestamp(source["date"])).total_seconds() / 3600
                    self.assertEqual(result["source_commit_age_hours"], round(expected_age, 3))
                    self.assertEqual(result["source_ref_freshness"], "not_checked")
            self.assertEqual(git("rev-parse", "HEAD"), before)


if __name__ == "__main__":
    unittest.main()
