#!/usr/bin/env python3
"""Tests for the per-level CI build summary."""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("ci-summary.py")
SPEC = importlib.util.spec_from_file_location("ci_summary", SCRIPT)
SUMMARY = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = SUMMARY
SPEC.loader.exec_module(SUMMARY)

A = "a" * 16
B = "b" * 16


def job(level, arch, cid, conclusion, steps=None, extra=""):
    return {
        "name": f"build_level{level} / build ({arch}, {cid}, {extra}pkg)",
        "conclusion": conclusion,
        "html_url": f"https://example.invalid/{level}/{arch}/{cid}",
        "steps": [{"name": n, "conclusion": c} for n, c in (steps or {}).items()],
    }


class SummaryTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(SUMMARY.classify(job(1, "arm64", A, "success", {"Build packages": "success"}))[0], "built")
        self.assertEqual(SUMMARY.classify(job(1, "arm64", A, "success", {"Build packages": "skipped"}))[0], "current")
        self.assertEqual(SUMMARY.classify(job(1, "arm64", A, "failure", {"Build packages": "failure"})), ("failed", "build"))
        self.assertEqual(
            SUMMARY.classify(job(1, "arm64", A, "failure", {
                "Build packages": "skipped",
                "Fail components blocked by a failed dependency": "failure"}))[0],
            "blocked")
        self.assertEqual(
            SUMMARY.classify(job(1, "arm64", A, "failure", {"Check the download of earlier levels' packages": "failure"})),
            ("failed", "Check the download of earlier levels' packages"))
        self.assertEqual(SUMMARY.classify(job(1, "arm64", A, "cancelled"))[0], "cancelled")

    def test_render_groups_by_level(self):
        outputs = {
            "level1_matrix": json.dumps({"include": [
                {"arch": "x86_64", "component_id": A, "packages": "zlib", "dependencies": ""},
                {"arch": "arm64", "component_id": A, "packages": "zlib", "dependencies": ""},
            ]}),
            "level2_matrix": json.dumps({"include": [
                {"arch": "x86_64", "component_id": B, "packages": "curl", "dependencies": A},
            ]}),
            "level3_matrix": "",
        }
        jobs = [
            job(1, "x86_64", A, "success", {"Build packages": "success"}),
            job(1, "arm64", A, "success", {"Build packages": "skipped"}),
            # A long, truncated job name still matches on arch and component.
            job(2, "x86_64", B, "failure", {"Build packages": "failure"}, extra="x" * 200 + "..."),
        ]
        text = SUMMARY.render(SUMMARY.level_matrices(outputs), jobs)
        self.assertIn("## Build Level 1 Summary", text)
        self.assertIn("## Build Level 2 Summary", text)
        self.assertNotIn("Build Level 3", text)
        self.assertLess(text.index("Build Level 1"), text.index("Build Level 2"))
        self.assertIn("| ✅ built | x86_64 | `zlib` |", text)
        self.assertIn("1 job(s) already up to date", text)
        self.assertIn("| ❌ failed | x86_64 | `curl` |", text)
        self.assertIn("✅ 1 built", text.splitlines()[2])

    def test_missing_job_is_not_run(self):
        outputs = {"level1_matrix": json.dumps({"include": [
            {"arch": "x86_64", "component_id": A, "packages": "zlib", "dependencies": ""}]})}
        text = SUMMARY.render(SUMMARY.level_matrices(outputs), [])
        self.assertIn("⚪ 1 not run", text)



class InitOutputsTests(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ("INIT_OUTPUTS", "INIT_OUTPUTS_FILE")}

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_reads_file_larger_than_one_env_var(self):
        # A full run's matrices pass 128 KiB, the kernel's limit on a single
        # environment string, so the workflow hands them over as a file.
        big = {"level1_matrix": json.dumps({"include": [{"packages": "x" * 200000}]})}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(big, handle)
        try:
            os.environ["INIT_OUTPUTS_FILE"] = handle.name
            os.environ["INIT_OUTPUTS"] = "{}"
            self.assertEqual(json.loads(SUMMARY.read_init_outputs()), big)
        finally:
            os.unlink(handle.name)

    def test_falls_back_to_env(self):
        os.environ.pop("INIT_OUTPUTS_FILE", None)
        os.environ["INIT_OUTPUTS"] = '{"a": "1"}'
        self.assertEqual(SUMMARY.read_init_outputs(), '{"a": "1"}')

if __name__ == "__main__":
    unittest.main()
