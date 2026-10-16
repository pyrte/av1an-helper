"""Cli integration contracts."""
from __future__ import annotations
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from av1an_helper_core import cli, media, planning, retained, workflows
from av1an_helper_core.models import EncodeError
from tests.support.paths import SCRIPTS


class CliIntegration(unittest.TestCase):
    def setUp(self):
        for executable in ("av1an", "ffmpeg", "ffprobe", "SvtAv1EncApp"):
            if not shutil.which(executable):
                self.skipTest("Missing " + executable)
        self.temp = tempfile.TemporaryDirectory(prefix="av1an-cli-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "input ['] ü.mkv"
        self.output = self.root / "encoded output.mkv"
        self.command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=192x112:rate=24:duration=0.5",
                      "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.5",
                      "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=0.5",
                      "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "ffv1", "-c:a", "flac",
                      "-metadata:s:a:0", "title=First", "-metadata:s:a:1", "title=Second",
                      "-disposition:a:0", "0", "-disposition:a:1", "default", str(self.source)])

    def command(self, args, expected=0, cwd=None):
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180, cwd=cwd)
        self.assertEqual(result.returncode, expected, result.stdout[-4000:] + result.stderr[-6000:])
        return result

    def encode_args(self, *extra):
        return ["encode", str(self.source), "-o", str(self.output), "--crf", "35.00", "--speed", "12",
                "--workers", "1", "--threads", "2", "--chunk-method", "hybrid", "--concat", "ffmpeg", *extra]

    def failed_run(self):
        config = planning.plan_request(cli.parse_request(self.encode_args(
            "--audio", "opus", "--audio-tracks", "1,0", "--keep-temp"))).jobs[0]
        with patch.object(workflows, "publish", side_effect=EncodeError("simulated publication failure")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = workflows.execute_job(config)
        self.assertEqual(result.exit_code, 1)
        self.assertFalse(result.media_published)
        self.assertIsNotNone(result.workdir)
        self.assertEqual(retained.read_state(result.workdir)["stage"], "failed")
        return result.workdir

    def quiet_main(self, args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli.main(args)

    def test_both_launchers_work_outside_repository_with_unicode_paths(self):
        external = self.root / "another working directory"
        external.mkdir()
        for index, script in enumerate(SCRIPTS):
            output = self.root / f"launcher {index}.mkv"
            args = self.encode_args("--audio", "opus", "--audio-tracks", "1", "--bit-depth", "8")
            args[args.index(str(self.output))] = str(output)
            self.command([sys.executable, str(script.resolve()), *args], cwd=external)
            info = media.probe(output, shutil.which("ffprobe"))
            self.assertEqual(media.streams(info, "video")[0]["codec_name"], "av1")
            self.assertEqual(media.streams(info, "video")[0]["pix_fmt"], "yuv420p")
            self.assertEqual(media.streams(info, "audio")[0]["tags"]["title"], "Second")
            self.assertFalse(list(self.root.glob(".launcher*.encode-*")))

    def test_canonical_dry_runs_create_no_media_reports_or_manifests(self):
        directory = self.root / "new directory.v2"
        before = set(self.root.rglob("*"))
        args = self.encode_args("--audio-tracks", "none", "--film-grain", "8", "--grain-denoise", "--vmaf", "--dry-run")
        self.assertEqual(self.quiet_main(args), 0)
        self.assertEqual(before, set(self.root.rglob("*")))
        self.command([sys.executable, str(SCRIPTS[1]), "encode", str(self.source), "--output-dir", str(directory),
                      "--crf", "35", "--speed", "12", "--dry-run"])
        self.assertFalse(directory.exists())

    def test_short_recovery_preserves_retained_files_and_never_encodes(self):
        work = self.failed_run()
        before = {item: hashlib.sha256(item.read_bytes()).hexdigest() for item in work.rglob("*") if item.is_file()}
        with patch.object(workflows, "run_av1an", side_effect=AssertionError("recovery encoded")), \
             patch.object(workflows, "audio_preflight", side_effect=AssertionError("recovery transcoded audio")), \
             patch.object(workflows, "prepare_selection", side_effect=AssertionError("recovery repeated selection")):
            self.assertEqual(self.quiet_main(["recover", str(work), "-o", str(self.output)]), 0)
        self.assertEqual(before, {item: hashlib.sha256(item.read_bytes()).hexdigest() for item in work.rglob("*") if item.is_file()})
        info = media.probe(self.output, shutil.which("ffprobe"))
        self.assertEqual([track["tags"]["title"] for track in media.streams(info, "audio")], ["Second", "First"])
        self.assertEqual([track["codec_name"] for track in media.streams(info, "audio")], ["opus", "opus"])

    def test_short_resume_uses_saved_tokens_and_original_vmaf_reference(self):
        work = self.failed_run()
        manifest_before = (work / retained.MANIFEST_NAME).read_bytes()
        chunks_before = {item: (hashlib.sha256(item.read_bytes()).hexdigest(), item.stat().st_mtime_ns)
                         for item in (work / "av1an" / "encode").iterdir() if item.is_file()}
        encoder = shutil.which("SvtAv1EncApp")
        shim_dir = self.root / "shim"
        shim_dir.mkdir()
        marker = self.root / "unexpected-encoder-call"
        shim = shim_dir / "SvtAv1EncApp"
        # Capability/version queries delegate; actual encoder execution is recorded and fails.
        shim.write_text("#!" + sys.executable + "\nimport os, sys\nfrom pathlib import Path\n"
                        + "if sys.argv[1:] in (['--help'], ['--version']):\n    os.execv(" + repr(encoder) + ", [" + repr(encoder) + ", *sys.argv[1:]])\n"
                        + "Path(" + repr(str(marker)) + ").write_text(repr(sys.argv[1:]))\nraise SystemExit(99)\n")
        shim.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(shim_dir) + os.pathsep + os.environ["PATH"]}), \
             patch.object(workflows, "grain_preflight", side_effect=AssertionError("resume grain preflight encoded")):
            self.assertEqual(self.quiet_main(["resume", str(work), "--concat", "ffmpeg", "--vmaf", "--vmaf-threads", "2"]), 0)
        self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")
        self.assertEqual((work / retained.MANIFEST_NAME).read_bytes(), manifest_before)
        self.assertEqual(chunks_before, {item: (hashlib.sha256(item.read_bytes()).hexdigest(), item.stat().st_mtime_ns)
                                        for item in (work / "av1an" / "encode").iterdir() if item.is_file()})
        summary = json.loads(self.output.with_name(self.output.stem + ".vmaf.summary.json").read_text())
        self.assertEqual(summary["reference_path"], str(self.source))
        self.assertEqual(summary["statistics"]["frame_count"], 12)
        self.assertEqual(summary["grain"]["requested_level"], 0)

    def test_vmaf_failure_retains_published_media_then_standalone_analysis_succeeds(self):
        config = planning.plan_request(cli.parse_request(self.encode_args("--vmaf", "--vmaf-threads", "2"))).jobs[0]
        with patch.object(workflows, "run_vmaf", side_effect=EncodeError("simulated analysis failure")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = workflows.execute_job(config)
        self.assertEqual(result.exit_code, 1)
        self.assertTrue(result.media_published)
        self.assertEqual(result.failure_stage, "vmaf")
        before = self.source.read_bytes(), self.output.read_bytes()
        self.command([sys.executable, str(SCRIPTS[0]), "vmaf", str(self.source), str(self.output), "--threads", "2"])
        self.assertEqual(before, (self.source.read_bytes(), self.output.read_bytes()))
        self.command([sys.executable, str(SCRIPTS[0]), "vmaf", str(self.source), str(self.output), "--threads", "2"], expected=1)
        self.assertEqual(before, (self.source.read_bytes(), self.output.read_bytes()))

    def test_legacy_recovery_still_works_without_manifest_and_changed_source_is_protected(self):
        work = self.failed_run()
        protected = self.root / "protected.mkv"
        protected.write_bytes(b"previous output")
        before = protected.read_bytes()
        old_mtime = self.source.stat().st_mtime_ns
        os.utime(self.source, ns=(self.source.stat().st_atime_ns, old_mtime + 1_000_000))
        self.assertEqual(self.quiet_main(["recover", str(work), "-o", str(protected), "--overwrite"]), 1)
        self.assertEqual(protected.read_bytes(), before)
        (work / retained.MANIFEST_NAME).unlink()
        self.assertEqual(self.quiet_main(["recover", str(work), "-o", str(self.output)]), 1)
        self.assertEqual(self.quiet_main(["-i", str(work / "selected-input.mkv"), "-o", str(self.output),
                                         "--recover-workdir", str(work), "--audio", "opus"]), 0)
