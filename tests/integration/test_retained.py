"""Retained integration regressions."""
from __future__ import annotations
import hashlib
import os
import shutil
import subprocess
import sys
from unittest.mock import patch
from av1an_helper_core import cli as helper_cli
from av1an_helper_core import media as helper_media
from av1an_helper_core import workflows as helper_workflows
from tests.support.helper_integration import HelperIntegrationCase as _HelperIntegrationCase


class RetainedIntegration(_HelperIntegrationCase):
    def test_15_font_codec_label_change_is_verified_by_content(self):
        source = self.font_source()
        output = self.encode("font-label", encoder="libaom", mode="vbr", source=source, extra=("--audio-tracks", "2"))
        before, after = helper_media.probe(source, shutil.which("ffprobe")), helper_media.probe(output, shutil.which("ffprobe"))
        helper_media.verify_attachments(before, after)
        self.assertEqual(len(helper_media.streams(after, "attachment")), 2)
        if shutil.which("mkvmerge"):
            self.assertNotEqual([s.get("codec_name") for s in helper_media.streams(before, "attachment")],
                                [s.get("codec_name") for s in helper_media.streams(after, "attachment")])
        self.assert_video_packets(output)

    def test_16_recovery_publishes_intact_encode_without_encoders(self):
        retained = self.retained_fixture("recover-intact")
        before = self.file_hashes(retained)
        output = self.root / "recovered-intact.mkv"
        with patch.object(helper_workflows, "run_av1an", side_effect=AssertionError("Recovery invoked av1an")), \
             patch.object(helper_workflows, "audio_preflight", side_effect=AssertionError("Recovery encoded audio")), \
             patch.object(helper_workflows, "prepare_selection", side_effect=AssertionError("Recovery repeated selection")):
            self.assertEqual(helper_cli.main(self.recovery_arguments(retained, output)), 0)
        self.assertEqual(self.file_hashes(retained), before)
        self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(), before["encoded.mkv"])
        self.assert_video_packets(output)

    def test_17_recovery_restores_dropped_attachments_and_subtitles_without_reencoding(self):
        retained = self.retained_fixture("recover-dropped")
        encoded = retained / "encoded.mkv"
        damaged = retained / "dropped.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-i", str(encoded), "-map", "0:v", "-map", "0:a",
                          "-disposition:a:0", "forced", "-map_chapters", "-1", "-c", "copy", "-y", str(damaged)])
        damaged.replace(encoded)
        before = self.file_hashes(retained)
        packets = self.packet_hashes(encoded)
        output = self.root / "recovered-dropped.mkv"
        result = self.run_command([sys.executable, str(self.script), *self.recovery_arguments(retained, output)])
        self.assertIn("Restoring original attachments", result.stdout)
        self.assertEqual(self.file_hashes(retained), before)
        self.assertEqual(self.packet_hashes(output), packets)
        source = helper_media.probe(retained / "selected-input.mkv", shutil.which("ffprobe"))
        recovered = helper_media.probe(output, shutil.which("ffprobe"))
        helper_media.verify_attachments(source, recovered)
        self.assertEqual(len(recovered["chapters"]), 2)
        self.assertEqual(len(helper_media.streams(recovered, "subtitle")), 1)
        self.assertEqual(helper_media.streams(recovered, "audio")[0]["disposition"]["default"], 0)
        self.assert_video_packets(output)

    def test_18_recovery_dry_run_and_wrong_audio_mode_do_not_publish(self):
        retained = self.retained_fixture("recover-validation")
        before = self.file_hashes(retained)
        directory = self.root / "recovery parent does not exist"
        output = directory / "output.mkv"
        command = [sys.executable, str(self.script), *self.recovery_arguments(retained, output)]
        self.run_command(command + ["--dry-run"])
        self.assertFalse(directory.exists())
        result = self.run_command(command + ["--audio", "copy"], expected=1)
        self.assertIn("expected codec flac, got opus", result.stderr)
        self.assertFalse(output.exists())
        self.assertEqual(self.file_hashes(retained), before)

    def test_19_broken_mkvmerge_fails_before_encoding_or_creating_work(self):
        shim = self.make_mkvmerge_shim(self.root / "startup-shim")
        output = self.root / "startup-check.mkv"
        command = [sys.executable, str(self.script), "-i", str(self.source), "-o", str(output), "--crf", "35"]
        env = os.environ.copy()
        env.update(PATH=str(shim) + os.pathsep + env["PATH"], AV1AN_HELPER_TEST_MKV_FAILURE="startup")
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn("startup check failed before encoding", result.stderr)
        self.assertIn("LC_ALL=C LANG=C", result.stderr)
        self.assertFalse(output.exists())
        self.assertFalse(list(self.root.glob(".startup-check.encode-*")))

    def test_20_resume_after_concat_crash_preserves_completed_chunks_and_audio(self):
        shim = self.make_mkvmerge_shim(self.root / "concat-shim")
        output = self.root / "concat-failed.mkv"
        command = [sys.executable, str(self.script), "-i", str(self.font_source()), "-o", str(output),
                   "--encoder", "svt-av1", "--speed", "12", "--mode", "vbr", "--video-bitrate", "400",
                   "--audio", "opus", "--audio-tracks", "2", "--audio-bitrate", "240k", "--workers", "1", "--keep-temp"]
        env = os.environ.copy()
        env.update(PATH=str(shim) + os.pathsep + env["PATH"], AV1AN_HELPER_TEST_MKV_FAILURE="concat")
        failed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
        self.assertIn("locale::facet", failed.stdout + failed.stderr)
        self.assertFalse(output.exists())
        retained = next(self.root.glob(".concat-failed.encode-*"))
        cache = retained / "av1an"
        preserved = [*(cache / "encode").glob("*.ivf"), cache / "audio.mkv", cache / "chunks.json", cache / "done.json",
                     retained / "selected-input.mkv"]
        before = {str(p): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in preserved}
        self.assertTrue(list((cache / "encode").glob("*.ivf")))
        # Allow dependency queries, but fail if resume tries to invoke SVT for
        # encoding. The completed video chunks must be reused directly.
        encoder = shim / "SvtAv1EncApp"
        real_encoder = shutil.which("SvtAv1EncApp")
        encoder.write_text(f'''#!{sys.executable}
import os, sys
if "--help" in sys.argv or "--version" in sys.argv:
    os.execv({real_encoder!r}, ["SvtAv1EncApp", *sys.argv[1:]])
print("Resume incorrectly invoked the video encoder", file=sys.stderr)
sys.exit(99)
''')
        encoder.chmod(0o755)
        env.pop("AV1AN_HELPER_TEST_MKV_FAILURE")
        env.update(LC_ALL="C", LANG="C")
        recovered = self.root / "concat-resumed.mkv"
        resume = [sys.executable, str(self.script), "-i", str(retained / "selected-input.mkv"), "-o", str(recovered),
                  "--encoder", "svt-av1", "--speed", "12", "--mode", "vbr", "--video-bitrate", "400",
                  "--audio", "opus", "--audio-bitrate", "240k", "--workers", "1", "--resume-workdir", str(retained)]
        directory = self.root / "resume dry parent"
        dry = subprocess.run(resume + ["-o", str(directory / "dry.mkv"), "--dry-run"], env=env,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("--resume", dry.stdout)
        self.assertFalse(directory.exists())
        result = subprocess.run(resume, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0 remaining", result.stdout + result.stderr)
        after = {str(p): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in preserved}
        self.assertEqual(after, before)
        self.assert_video_packets(recovered)
        info = helper_media.probe(recovered, shutil.which("ffprobe"))
        helper_media.verify_attachments(helper_media.probe(retained / "selected-input.mkv", shutil.which("ffprobe")), info)
        self.assertEqual(len(info["chapters"]), 2)
        self.assertEqual(len(helper_media.streams(info, "subtitle")), 1)
        self.assertEqual(len(helper_media.streams(info, "audio")), 1)
        self.assertEqual(helper_media.streams(info, "audio")[0]["codec_name"], "opus")
