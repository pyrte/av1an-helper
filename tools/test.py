#!/usr/bin/env python3
"""Run units by default; --integration and --all require complete media coverage."""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
MEDIA_TOOLS = ("av1an", "ffmpeg", "ffprobe", "SvtAv1EncApp", "aomenc", "mkvmerge")


def command_output(command: list[str]) -> tuple[int, str]:
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, errors="replace", timeout=15, check=False)
        return result.returncode, (result.stdout + result.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)


def integration_environment() -> tuple[dict[str, str], list[str]]:
    versions, errors = {}, []
    for name in MEDIA_TOOLS:
        executable = shutil.which(name)
        if not executable:
            errors.append(f"Missing executable: {name}")
            continue
        option = "-version" if name in {"ffmpeg", "ffprobe"} else "--help" if name == "aomenc" else "--version"
        _, output = command_output([executable, option])
        versions[name] = output[:1000]
    if shutil.which("ffmpeg"):
        for arguments, capability in [(["-encoders"], "libaom-av1"), (["-encoders"], "libopus"),
                                      (["-filters"], "libvmaf"), (["-bsfs"], "trace_headers"),
                                      (["-h", "decoder=libdav1d"], "filmgrain")]:
            code, output = command_output(["ffmpeg", "-hide_banner", *arguments])
            if code or capability not in output:
                errors.append(f"FFmpeg lacks required capability: {capability}")
    return versions, errors


def test_ids(suite: unittest.TestSuite) -> list[str]:
    ids = []
    for case in suite:
        ids.extend(test_ids(case) if isinstance(case, unittest.TestSuite) else [case.id()])
    return ids


class Tee:
    def __init__(self, console, logfile):
        self.console, self.logfile = console, logfile

    def write(self, value):
        self.console.write(value)
        self.logfile.write(value)

    def flush(self):
        self.console.flush()
        self.logfile.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--integration", action="store_true", help="run real media integrations only")
    modes.add_argument("--all", action="store_true", help="run units and real integrations")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "test-output")
    args = parser.parse_args(argv)
    mode = "all" if args.all else "integration" if args.integration else "unit"
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suites = ("unit", "integration") if args.all else (mode,)
    suite = unittest.TestSuite(loader.discover(str(ROOT / "tests" / name), top_level_dir=str(ROOT)) for name in suites)
    ids = test_ids(suite)
    versions, environment_errors = integration_environment() if mode != "unit" else ({}, [])
    args.output_dir.mkdir(parents=True, exist_ok=True)
    commit_code, commit = command_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"])
    _, changes = command_output(["git", "-C", str(ROOT), "status", "--porcelain"])
    started = time.monotonic()
    result = None
    with (args.output_dir / f"{mode}.log").open("w", encoding="utf-8") as logfile:
        tee = Tee(sys.stderr, logfile)
        if environment_errors:
            tee.write("Integration environment is incomplete:\n" + "\n".join(environment_errors) + "\n")
        else:
            with redirect_stdout(tee), redirect_stderr(tee):
                result = unittest.TextTestRunner(stream=tee, verbosity=2).run(suite)
    elapsed = time.monotonic() - started
    skipped = [] if result is None else [{"test": case.id(), "reason": reason} for case, reason in result.skipped]
    complete = bool(result and ids and result.testsRun == len(ids) and not (mode != "unit" and skipped))
    success = bool(complete and result.wasSuccessful())
    report = {
        "status": "passed" if success else "failed", "suite": mode,
        "commit": commit if not commit_code else None, "working_tree_dirty": bool(changes),
        "command": [sys.executable, str(Path(__file__).resolve()), *(sys.argv[1:] if argv is None else argv)],
        "python": sys.version, "platform": platform.platform(), "tool_versions": versions,
        "tool_paths": {name: shutil.which(name) for name in MEDIA_TOOLS} if mode != "unit" else {},
        "selected": len(ids), "tests_run": result.testsRun if result else 0,
        "skipped": skipped, "environment_errors": environment_errors, "elapsed_seconds": round(elapsed, 3),
        "failures": [] if result is None else [{"test": case.id(), "traceback": detail} for case, detail in result.failures],
        "errors": [] if result is None else [{"test": case.id(), "traceback": detail} for case, detail in result.errors],
        "test_ids": ids,
    }
    destination = args.output_dir / f"{mode}.json"
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(destination)
    summary = (f"### {mode.title()} tests: {report['status']}\n\n"
               f"Selected: {len(ids)}; executed: {report['tests_run']}; skipped: {len(skipped)}; "
               f"failures: {len(report['failures'])}; errors: {len(report['errors'])}.\n\n"
               f"Commit: `{report['commit']}`; duration: {elapsed:.3f}s.\n")
    (args.output_dir / f"{mode}.md").write_text(summary, encoding="utf-8")
    print(f"Report: {destination}")
    if not complete and not environment_errors:
        print("Requested coverage was incomplete (empty selection, missing executions, or skipped integration cases).", file=sys.stderr)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
