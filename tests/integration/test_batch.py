"""Batch integration regressions."""
from __future__ import annotations
import hashlib
import shutil
import sys
from av1an_helper_core import media as helper_media
from tests.support.helper_integration import HelperIntegrationCase as _HelperIntegrationCase


class BatchIntegration(_HelperIntegrationCase):
    def test_22_specific_file_to_output_directory(self):
        directory = self.root / "one file output"
        before = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.run_command([sys.executable, str(self.script), "-i", str(self.source), "--output-dir", str(directory),
                          "--output-suffix", "_svt", "--crf", "35", "--speed", "12", "--workers", "1",
                          "--audio", "opus", "--audio-tracks", "2"])
        output = directory / (self.source.stem + "_svt.mkv")
        self.assert_video_packets(output)
        info = helper_media.probe(output, shutil.which("ffprobe"))
        self.assertEqual(len(helper_media.streams(info, "audio")), 1)
        self.assertEqual(len(info["chapters"]), 2)
        self.assertEqual(len(helper_media.streams(info, "subtitle")), 1)
        self.assertEqual(len(helper_media.streams(info, "attachment")), 1)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), before)

    def test_23_recursive_directory_batch_and_output_exclusion(self):
        source = self.root / "recursive batch inputs"
        for season in ("Season 1", "Season 2"):
            (source / season).mkdir(parents=True)
            shutil.copy2(self.source, source / season / "Episode 01.MKV")
        (source / ".old.encode-files").mkdir()
        shutil.copy2(self.source, source / ".old.encode-files" / "selected-input.mkv")
        output = source / "encoded"
        output.mkdir()
        (output / "previous.mkv").write_bytes(b"Do not encode or modify this output")
        result = self.run_command([sys.executable, str(self.script), "--input-dir", str(source), "--output-dir", str(output),
                                   "--recursive", "--output-suffix", "", "--crf", "35", "--speed", "12", "--workers", "1"])
        self.assertIn("2 succeeded, 0 failed", result.stdout)
        for season in ("Season 1", "Season 2"):
            self.assert_video_packets(output / season / "Episode 01.mkv")
            self.assertEqual(hashlib.sha256((source / season / "Episode 01.MKV").read_bytes()).hexdigest(),
                             hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual((output / "previous.mkv").read_bytes(), b"Do not encode or modify this output")

    def test_24_directory_batch_continues_after_bad_media_and_supports_fail_fast(self):
        source = self.root / "mixed batch"
        source.mkdir()
        (source / "01 bad.mkv").write_bytes(b"This is not a video")
        shutil.copy2(self.source, source / "02 good.mkv")
        (source / "notes.txt").write_text("Ignored sidecar")
        output = self.root / "mixed batch outputs"
        arguments = [sys.executable, str(self.script), "-i", str(source), "-o", str(output),
                     "--crf", "35", "--speed", "12", "--workers", "1"]
        result = self.run_command(arguments, expected=1)
        self.assertIn("1 succeeded, 1 failed, 0 not processed", result.stdout)
        self.assertIn("Failed input:", result.stderr)
        self.assert_video_packets(output / "02 good.av1.mkv")
        self.assertFalse((output / "01 bad.av1.mkv").exists())
        fail_fast_output = self.root / "fail fast outputs"
        result = self.run_command(arguments + ["-o", str(fail_fast_output), "--fail-fast"], expected=1)
        self.assertIn("0 succeeded, 1 failed, 1 not processed", result.stdout)
        self.assertFalse(fail_fast_output.exists())

    def test_25_directory_dry_run_creates_no_outputs(self):
        source = self.root / "dry batch"
        source.mkdir()
        for name in ("first.mkv", "second.mp4"):
            shutil.copy2(self.simple, source / name)
        output = self.root / "dry batch outputs"
        result = self.run_command([sys.executable, str(self.script), "-i", str(source), "--output-dir", str(output),
                                   "--output-format", "webm", "--audio", "opus", "--crf", "35", "--dry-run"])
        self.assertIn("2 planned, 0 failed", result.stdout)
        self.assertIn("first.av1.webm", result.stdout)
        self.assertIn("second.av1.webm", result.stdout)
        self.assertFalse(output.exists())

    def test_25b_directory_batch_skips_existing_outputs_and_can_be_rerun(self):
        for script in (self.script, self.script.with_name("av1an_helper2.py")):
            with self.subTest(script=script):
                source = self.root / (script.stem + " skip inputs")
                source.mkdir()
                (source / "01 skipped.mkv").write_bytes(b"invalid source must not be probed")
                shutil.copy2(self.silent, source / "02 remaining.mkv")
                output = self.root / (script.stem + " skip outputs")
                output.mkdir()
                existing = output / "01 skipped.av1.mkv"
                existing.write_bytes(b"preserve existing output")
                before = (existing.read_bytes(), existing.stat().st_mtime_ns)
                command = [sys.executable, str(script), "encode", str(source), "--output-dir", str(output),
                           "--crf", "35", "--speed", "12", "--workers", "1", "--chunk-method", "hybrid", "--concat", "ffmpeg"]
                result = self.run_command(command)
                self.assertIn("1 succeeded, 0 failed, 0 not processed, 1 skipped", result.stdout)
                self.assertEqual((existing.read_bytes(), existing.stat().st_mtime_ns), before)
                self.assert_video_packets(output / "02 remaining.av1.mkv")
                preserved = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in output.iterdir()}
                result = self.run_command(command + ["--fail-fast"])
                self.assertIn("0 succeeded, 0 failed, 0 not processed, 2 skipped", result.stdout)
                self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in output.iterdir()}, preserved)
