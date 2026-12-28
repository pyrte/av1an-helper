"""Vmaf integration contracts."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from av1an_helper_core import cli as helper_cli
from av1an_helper_core import media as helper_media
from av1an_helper_core import models as helper_models
from av1an_helper_core import processes as helper_processes
from av1an_helper_core import vmaf as helper_vmaf
from av1an_helper_core import workflows as helper_workflows


class VmafIntegration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="vmaf-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "reference ['] name.mkv"
        self.output = self.root / 'encoded " name.mkv'
        self.ffmpeg = shutil.which("ffmpeg")
        if not self.ffmpeg or not shutil.which("ffprobe"):
            self.skipTest("FFmpeg/ffprobe required")
        self.command([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                      "testsrc2=size=192x108:rate=24:duration=2", "-c:v", "ffv1", str(self.source)])

    def command(self, command):
        result = subprocess.run(command, capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, 0, result.stderr[-6000:])
        return result

    def transcode(self, *options, codec="ffv1"):
        self.command([self.ffmpeg, "-v", "error", "-i", str(self.source), *options,
                      "-c:v", codec, "-y", str(self.output)])

    def run_helper(self, *options, expected=0, only=True):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = helper_cli.main(["-i", str(self.source), "-o", str(self.output),
                                  *( ["--vmaf-only"] if only else
                                     ["--vmaf", "--crf", "35", "--speed", "12", "--workers", "1", "--chunk-method", "hybrid", "--concat", "ffmpeg"]),
                                  "--vmaf-threads", "2", *options])
        self.assertEqual(result, expected, stdout.getvalue()[-4000:] + stderr.getvalue()[-6000:])
        return stdout.getvalue(), stderr.getvalue()

    def summary(self):
        return json.loads(self.output.with_name(self.output.stem + ".vmaf.summary.json").read_text())

    def test_identical_and_8_vs_10_bit_reports_survive_cleanup(self):
        self.transcode("-pix_fmt", "yuv420p10le")
        original = self.source.read_bytes(), self.output.read_bytes()
        stdout, _ = self.run_helper()
        summary = self.summary()
        self.assertEqual(summary["statistics"]["frame_count"], 48)
        self.assertGreater(summary["statistics"]["mean"], 99)
        self.assertEqual(summary["comparison_pixel_format"], "yuv420p10le")
        self.assertEqual(summary["decoded_encoded_frame_count"], 48)
        self.assertIn("processed frames", stdout)
        self.assertEqual((self.source.read_bytes(), self.output.read_bytes()), original)
        self.assertFalse(list(self.root.glob(".*.vmaf-*")))
        self.assertTrue(self.output.with_name(self.output.stem + ".vmaf.frames.json").is_file())
        self.assertIn("VMAF status: complete", self.output.with_name(self.output.stem + ".vmaf.log").read_text())

    def test_cambi_with_cropped_reference(self):
        # CAMBI rejects the tiny reference used by the other integration tests.
        reference = self.root / "cambi-reference.mkv"
        self.command([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                      "testsrc2=size=640x360:rate=24:duration=0.5",
                      "-c:v", "ffv1", str(reference)])
        self.source = reference
        self.transcode("-vf", "crop=640:288:0:36")
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = helper_cli.main(["vmaf", "--metrics", "vmaf,psnr,ssim,cambi",
                                      "--crop", "640:288:0:36", "--threads", "2",
                                      str(self.source), str(self.output)])
        self.assertEqual(result, 0, stdout.getvalue() + stderr.getvalue())
        summary = self.summary()
        self.assertEqual(summary["statistics"]["frame_count"], 12)
        self.assertEqual(summary["additional_metrics"]["cambi"]["frame_count"], 12)

    def test_degraded_clip_scores_lower_and_custom_report_path(self):
        self.transcode("-vf", "gblur=sigma=5")
        log = self.root / "reports [']" / 'custom " score.log'
        self.run_helper("--vmaf-log", str(log))
        summary = json.loads(log.with_suffix(".summary.json").read_text())
        self.assertLess(summary["statistics"]["mean"], 90)
        self.assertEqual(summary["status"], "complete")

    def test_starting_pts_offsets(self):
        self.transcode("-output_ts_offset", "5")
        self.run_helper()
        summary = self.summary()
        self.assertAlmostEqual(summary["encoded_start_time_seconds"], 5)
        self.assertGreater(summary["statistics"]["mean"], 99)

    def test_dimension_cadence_color_and_hdr_rejection(self):
        for options, error in ((("-vf", "scale=128:72"), "width mismatch"),
                               (("-vf", "fps=12"), "cadence mismatch"),
                               (("-vf", "setparams=color_trc=smpte2084:color_primaries=bt2020:colorspace=bt2020nc"), "HDR video")):
            with self.subTest(options=options):
                self.transcode(*options, codec="libx264" if "HDR" in error else "ffv1")
                _, stderr = self.run_helper(expected=1)
                self.assertIn(error, stderr)
                self.assertFalse(self.output.with_name(self.output.stem + ".vmaf.summary.json").exists())

    def test_aspect_mismatch_does_not_change_media_and_repaired_copy_scores(self):
        reference = self.root / "anamorphic-reference.mkv"
        self.command([self.ffmpeg, "-v", "error", "-i", str(self.source), "-map", "0", "-c:v", "ffv1",
                      "-vf", "scale=708:480,setsar=160/177:max=100000", str(reference)])
        self.source = reference
        self.transcode("-vf", "setsar=1")
        original = self.source.read_bytes(), self.output.read_bytes()
        for options in ((), ("--overwrite",)):
            _, stderr = self.run_helper(*options, expected=1)
            self.assertIn("reference SAR 160:177; distorted SAR 1:1", stderr)
            self.assertIn("stream-copy remux", stderr)
            self.assertEqual((self.source.read_bytes(), self.output.read_bytes()), original)
            self.assertFalse(self.output.with_name(self.output.stem + ".vmaf.summary.json").exists())
        repaired = self.root / "repaired-copy.mkv"
        self.command([self.ffmpeg, "-v", "error", "-i", str(self.output), "-map", "0", "-c", "copy",
                      "-aspect:v:0", "4:3", str(repaired)])
        self.output = repaired
        self.run_helper()
        self.assertEqual(self.summary()["aspect_compatibility"]["status"], "compatible")
        self.assertGreater(self.summary()["statistics"]["mean"], 99)

    def test_dropped_truncated_and_retimed_frames_are_incomplete(self):
        for options in (("-vf", "select=not(eq(n\\,20))", "-fps_mode", "passthrough"),
                        ("-frames:v", "40"),
                        ("-vf", "settb=1/1000,setpts=PTS+if(gte(N\\,24)\\,10\\,0)",
                         "-enc_time_base", "1:1000", "-fps_mode", "passthrough")):
            with self.subTest(options=options):
                self.transcode(*options)
                _, stderr = self.run_helper(expected=1)
                self.assertTrue(any(word in stderr for word in ("frame counts differ", "timing mismatch", "cadence mismatch")), stderr)
                self.assertFalse(self.output.with_name(self.output.stem + ".vmaf.summary.json").exists())

    def test_last_frame_rounding_preserves_every_score_and_frame_pair(self):
        self.transcode()
        self.run_helper()
        report_path = self.output.with_name(self.output.stem + ".vmaf.frames.json")
        baseline = json.loads(report_path.read_text())["frames"]
        for offset in (-1, 1):
            with self.subTest(last_frame_offset_ms=offset):
                self.transcode("-vf", f"settb=1/1000,setpts=PTS+if(eq(N\\,47)\\,{offset}\\,0)",
                               "-enc_time_base", "1:1000", "-fps_mode", "passthrough")
                original = self.source.read_bytes(), self.output.read_bytes()
                self.run_helper("--overwrite")
                summary = self.summary()
                raw = json.loads(report_path.read_text())
                self.assertEqual(summary["decoded_reference_frame_count"], 48)
                self.assertEqual(summary["decoded_encoded_frame_count"], 48)
                self.assertEqual(summary["statistics"]["frame_count"], 48)
                self.assertEqual(len(raw["frames"]), 48)
                for expected, actual in zip(baseline, raw["frames"]):
                    self.assertAlmostEqual(expected["metrics"]["vmaf"], actual["metrics"]["vmaf"], places=6)
                self.assertEqual(summary["frame_alignment"], "decoded_presentation_index_after_timestamp_validation")
                self.assertEqual((self.source.read_bytes(), self.output.read_bytes()), original)

    def test_only_report_protection_and_overwrite_never_change_media(self):
        self.transcode()
        self.run_helper()
        original = self.output.read_bytes()
        report = self.output.with_name(self.output.stem + ".vmaf.summary.json")
        previous = report.read_bytes()
        _, stderr = self.run_helper(expected=1)
        self.assertIn("already exists", stderr)
        self.assertEqual(report.read_bytes(), previous)
        self.run_helper("--overwrite")
        self.assertEqual(self.output.read_bytes(), original)

    def test_analysis_failure_and_interrupt_keep_diagnostics_and_previous_summary(self):
        self.transcode()
        self.run_helper()
        summary = self.output.with_name(self.output.stem + ".vmaf.summary.json")
        previous = summary.read_bytes()
        for failure, status in ((helper_models.EncodeError("injected failure"), 1), (KeyboardInterrupt(), 130)):
            with self.subTest(status=status), patch.object(helper_vmaf, "stream_process", side_effect=failure), \
                 patch.object(helper_workflows, "vmaf_preflight"):
                self.run_helper("--overwrite", expected=status)
            self.assertEqual(summary.read_bytes(), previous)
        logs = [path / "vmaf.log" for path in self.root.glob(".*.vmaf-*")]
        self.assertEqual(len(logs), 2)
        self.assertTrue(all("incomplete analysis" in log.read_text() for log in logs))

    def test_real_dry_run_creates_no_files(self):
        self.transcode()
        before = set(self.root.iterdir())
        stdout, _ = self.run_helper("--dry-run")
        self.assertIn("VMAF command", stdout)
        self.assertEqual(set(self.root.iterdir()), before)
        self.output.unlink()
        before = set(self.root.iterdir())
        self.run_helper("--dry-run", only=False)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_missing_filter_or_model_keeps_published_video(self):
        real_capture = helper_processes.captured
        def capture(command, *args, **kwargs):
            return "Unknown filter" if "filter=libvmaf" in command else real_capture(command, *args, **kwargs)
        for failure in (patch.object(helper_vmaf, "captured", side_effect=capture),
                        patch.object(helper_vmaf, "stream_process", side_effect=helper_models.EncodeError("model not found"))):
            with self.subTest(failure=failure.attribute), failure:
                self.output.write_bytes(b"Previously completed output")
                _, stderr = self.run_helper("--overwrite", only=False, expected=1)
                self.assertIn("Encoding succeeded; VMAF failed", stderr)
                self.assertEqual(helper_media.probe(self.output, shutil.which("ffprobe"))["streams"][0]["codec_name"], "av1")
                self.assertFalse(self.output.with_name(self.output.stem + ".vmaf.summary.json").exists())
        logs = [path / "vmaf-preflight.log" for path in self.root.glob(".*.encode-*")]
        self.assertEqual(len(logs), 2)
        self.assertTrue(all("preflight status: failed" in log.read_text() for log in logs))

    def test_normal_encode_selection_reference_recovery_and_resume(self):
        self.run_helper("--keep-temp", "--audio-tracks", "none", only=False)
        summary = self.summary()
        self.assertEqual(summary["reference_path"], str(self.source))
        self.assertEqual(summary["reference_video"]["pix_fmt"], "yuv420p")
        self.assertEqual(summary["encoded_video"]["pix_fmt"], "yuv420p10le")
        retained = next(self.root.glob(".*.encode-*"))
        self.source = retained / "selected-input.mkv"
        self.output = self.root / "recovered.mkv"
        with patch.object(helper_workflows, "run_av1an") as encoder:
            self.run_helper("--recover-workdir", str(retained), only=False)
            encoder.assert_not_called()
        self.assertEqual(self.summary()["reference_path"], str(self.source))
        chunks = list((retained / "av1an" / "encode").glob("*.ivf"))
        self.assertTrue(chunks)
        original = [(path.read_bytes(), path.stat().st_mtime_ns) for path in chunks]
        self.output = self.root / "resumed.mkv"
        with patch.object(helper_workflows, "grain_preflight") as grain:
            self.run_helper("--resume-workdir", str(retained), only=False)
            grain.assert_not_called()
        self.assertEqual([(path.read_bytes(), path.stat().st_mtime_ns) for path in chunks], original)
        self.assertEqual(self.summary()["statistics"]["frame_count"], 48)

    def test_directory_encodes_publish_separate_reports(self):
        inputs, outputs = self.root / "inputs", self.root / "outputs"
        inputs.mkdir()
        shutil.copyfile(self.source, inputs / "first.mkv")
        shutil.copyfile(self.source, inputs / "second.mkv")
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = helper_cli.main(["--input-dir", str(inputs), "--output-dir", str(outputs),
                                  "--crf", "35", "--speed", "12", "--workers", "1",
                                  "--concat", "ffmpeg", "--chunk-method", "hybrid", "--vmaf", "--vmaf-threads", "2"])
        self.assertEqual(status, 0, stderr.getvalue())
        reports = list(outputs.glob("*.vmaf.summary.json"))
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(json.loads(path.read_text())["statistics"]["frame_count"] == 48 for path in reports))
        self.assertFalse(list(outputs.glob(".*.encode-*")))

    def test_analysis_failure_keeps_published_encode(self):
        with patch.object(helper_workflows, "run_vmaf", side_effect=helper_models.EncodeError("injected analysis failure")):
            _, stderr = self.run_helper(only=False, expected=1)
        self.assertIn("Encoding succeeded; VMAF failed", stderr)
        self.assertTrue(self.output.is_file())
        self.assertEqual(helper_media.probe(self.output, shutil.which("ffprobe"))["streams"][0]["codec_name"], "av1")
        self.assertTrue(list(self.root.glob(".*.encode-*")))
        self.run_helper()

    def test_one_frame_and_live_progress(self):
        self.transcode()
        original = helper_vmaf.vmaf_command
        def realtime(*args):
            command = original(*args)
            command.insert(command.index("-i"), "-re")
            return command
        with patch.object(helper_vmaf, "vmaf_command", side_effect=realtime):
            stdout, _ = self.run_helper()
        self.assertGreaterEqual(stdout.count("VMAF progress:"), 2)
        self.assertIn("scores available after finalization", stdout)
        one = self.root / "one frame.mkv"
        self.command([self.ffmpeg, "-v", "error", "-i", str(self.source), "-frames:v", "1", "-c:v", "copy", str(one)])
        self.source = one
        self.output = self.root / "one encoded.mkv"
        self.transcode()
        self.run_helper()
        self.assertEqual(self.summary()["statistics"]["frame_count"], 1)

    def test_grain_encode_records_settings_and_default_decoder(self):
        self.run_helper("--film-grain", "8", "--speed", "6", only=False)
        summary = self.summary()
        self.assertEqual(summary["grain"]["requested_level"], 8)
        self.assertEqual(summary["grain"]["requested_denoise"], 0)
        self.assertIn("normal grain application", summary["grain"]["decoder_behavior"])
        self.assertEqual(summary["statistics"]["frame_count"], 48)
