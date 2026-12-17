#!/usr/bin/env python3
"""Write one combined summary per build level for a CI run.

Every matrix job of every level writes its own step summary, so a run with
hundreds of jobs has hundreds of summaries. This reads the run's jobs from the
Actions API, groups them by build level and writes a "Build Level N Summary"
section per level to $GITHUB_STEP_SUMMARY.

Inputs (environment):
  INIT_OUTPUTS_FILE  path to the JSON of needs.init.outputs (holds levelN_matrix)
  INIT_OUTPUTS       the same JSON inline, used when INIT_OUTPUTS_FILE is unset
  GITHUB_TOKEN       token with actions: read
  GITHUB_REPOSITORY  owner/repo
  GITHUB_RUN_ID      the run to summarize
  GITHUB_API_URL     API base (defaults to https://api.github.com)
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from typing import Any

JOB_NAME = re.compile(r"^build_level(\d+) / [^(]*\((x86_64|arm64), ([0-9a-f]{16})\b")

# Display order and labels of the job outcomes.
OUTCOMES = [
    ("failed", "❌", "failed"),
    ("blocked", "⏭️", "blocked by a failed dependency"),
    ("cancelled", "🚫", "cancelled"),
    ("built", "✅", "built"),
    ("current", "♻️", "already up to date"),
    ("not_run", "⚪", "not run"),
]


def step_conclusions(job: dict[str, Any]) -> dict[str, str]:
    return {step["name"]: step.get("conclusion") or "" for step in job.get("steps") or []}


def classify(job: dict[str, Any]) -> tuple[str, str]:
    """Return (outcome, detail) for one matrix job."""
    conclusion = job.get("conclusion") or job.get("status") or ""
    steps = step_conclusions(job)
    if conclusion == "cancelled":
        return "cancelled", ""
    if conclusion == "skipped":
        return "not_run", ""
    if steps.get("Fail components blocked by a failed dependency") == "failure":
        return "blocked", ""
    if steps.get("Build packages") == "failure":
        return "failed", "build"
    if conclusion == "failure":
        failed = [name for name, result in steps.items() if result == "failure"]
        return "failed", failed[0] if failed else ""
    if steps.get("Build packages") == "success":
        return "built", ""
    if conclusion == "success":
        return "current", ""
    return "not_run", conclusion


def level_matrices(init_outputs: dict[str, Any]) -> dict[int, list[dict[str, str]]]:
    levels: dict[int, list[dict[str, str]]] = {}
    for key, value in init_outputs.items():
        match = re.fullmatch(r"level(\d+)_matrix", key)
        if not match or not value:
            continue
        matrix = json.loads(value) if isinstance(value, str) else value
        if isinstance(matrix, dict) and matrix.get("include"):
            levels[int(match.group(1))] = matrix["include"]
    return levels


def render(levels: dict[int, list[dict[str, str]]], jobs: list[dict[str, Any]]) -> str:
    by_key: dict[tuple[int, str, str], dict[str, Any]] = {}
    for job in jobs:
        match = JOB_NAME.match(job.get("name", ""))
        if match:
            by_key[(int(match.group(1)), match.group(2), match.group(3))] = job

    sections: list[str] = []
    totals = {key: 0 for key, _, _ in OUTCOMES}
    for level in sorted(levels):
        rows: dict[str, list[tuple[str, str, str, str]]] = {key: [] for key, _, _ in OUTCOMES}
        for entry in levels[level]:
            job = by_key.get((level, entry["arch"], entry["component_id"]))
            if job is None:
                outcome, detail, url = "not_run", "", ""
            else:
                outcome, detail = classify(job)
                url = job.get("html_url") or ""
            rows[outcome].append((entry["arch"], entry["packages"], detail, url))
            totals[outcome] += 1

        counts = " · ".join(
            f"{icon} {len(rows[key])} {label}" for key, icon, label in OUTCOMES if rows[key]
        )
        lines = [f"## Build Level {level} Summary", "", counts or "no jobs", ""]
        notable = [key for key in ("failed", "blocked", "cancelled", "built") if rows[key]]
        if notable:
            lines += ["| Status | Arch | Packages | Job |", "|---|---|---|---|"]
            for key in notable:
                icon = next(i for k, i, _ in OUTCOMES if k == key)
                for arch, packages, detail, url in sorted(rows[key], key=lambda r: (r[1], r[0])):
                    status = f"{icon} {key}" + (f" ({detail})" if detail and detail != "build" else "")
                    link = f"[log]({url})" if url else ""
                    lines.append(f"| {status} | {arch} | `{packages}` | {link} |")
            lines.append("")
        for key in ("current", "not_run"):
            if rows[key]:
                label = next(l for k, _, l in OUTCOMES if k == key)
                names = sorted({packages for _, packages, _, _ in rows[key]})
                lines += [
                    f"<details><summary>{len(rows[key])} job(s) {label}</summary>",
                    "",
                    ", ".join(f"`{name}`" for name in names),
                    "",
                    "</details>",
                    "",
                ]
        sections.append("\n".join(lines))

    overall = " · ".join(
        f"{icon} {totals[key]} {label}" for key, icon, label in OUTCOMES if totals[key]
    )
    header = ["# Build summary", "", overall or "no build jobs in this run", ""]
    return "\n".join(header) + "\n" + "\n".join(sections)


def fetch_jobs() -> list[dict[str, Any]]:
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    repo = os.environ["GITHUB_REPOSITORY"]
    run_id = os.environ["GITHUB_RUN_ID"]
    token = os.environ["GITHUB_TOKEN"]
    jobs: list[dict[str, Any]] = []
    page = 1
    while True:
        request = urllib.request.Request(
            f"{api}/repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100&page={page}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            batch = json.load(response).get("jobs", [])
        jobs += batch
        if len(batch) < 100:
            return jobs
        page += 1


def read_init_outputs() -> str:
    """Return the init outputs JSON, from a file when one is given."""
    path = os.environ.get("INIT_OUTPUTS_FILE")
    if path:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    return os.environ.get("INIT_OUTPUTS", "")


def main() -> int:
    levels = level_matrices(json.loads(read_init_outputs() or "{}"))
    text = render(levels, fetch_jobs())
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
