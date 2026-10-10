"""VMAF units and real workflows: python3 test_vmaf.py --integration."""
from contextlib import redirect_stdout, redirect_stderr
from av1an_helper_core.models import replace_config as replace
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import signal
import tempfile
import unittest
from unittest.mock import patch

from av1an_helper_core import cli as helper_cli
from av1an_helper_core import encoders as helper_encoders
from av1an_helper_core import grain as helper_grain
from av1an_helper_core import legacy as helper_legacy
from av1an_helper_core import media as helper_media
from av1an_helper_core import models as helper_models
from av1an_helper_core import planning as helper_planning
from av1an_helper_core import processes as helper_processes
from av1an_helper_core import retained as helper_retained
from av1an_helper_core import storage as helper_storage
from av1an_helper_core import tools as helper_tools
from av1an_helper_core import vmaf as helper_vmaf
from av1an_helper_core import workflows as helper_workflows

HELPER_SCRIPT = Path(__file__).with_name("av1an_helper.py")

INTEGRATION = "--integration" in sys.argv
if INTEGRATION:
    sys.argv.remove("--integration")


class VmafUnits(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "source.mkv"
        self.output = self.root / "encoded.mkv"
        self.source.touch()
        self.output.touch()

    def config(self, *args):
        return helper_legacy.plan_jobs(helper_legacy.make_parser().parse_args(
            ["-i", str(self.source), "-o", str(self.output), "--vmaf-only", *args]))[0]

    def video(self, **kwargs):
        return {"streams": [{"codec_type": "video", "pix_fmt": "yuv420p", "width": 320,
                             "height": 192, "avg_frame_rate": "24/1", "time_base": "1/1000", **kwargs}]}

    def report(self, scores):
        return {"frames": [{"frameNum": i, "metrics": {"vmaf": value}} for i, value in enumerate(scores)],
                "pooled_metrics": {"vmaf": {"mean": sum(scores) / len(scores) if scores else 0}}}

    def test_only_needs_no_rate_or_audio_settings(self):
        config = self.config("--audio-bitrate", "192k", "--opus-remap-surround")
        self.assertTrue(config.vmaf)
        self.assertTrue(config.vmaf_only)
        self.assertIsNone(config.crf)
        with patch.object(shutil, "which", side_effect=lambda name: "/bin/" + name) as lookup:
            helper_tools.dependencies(config, {})
        self.assertEqual([call.args[0] for call in lookup.call_args_list], ["ffmpeg", "ffprobe"])

    def test_mode_requirements(self):
        self.output.unlink()
        for option in ("--vmaf-log", "--vmaf-threads"):
            value = "custom.log" if option.endswith("log") else "auto"
            with self.assertRaisesRegex(helper_models.EncodeError, "require --vmaf"):
                helper_legacy.get_config(helper_legacy.make_parser().parse_args(
                    ["-i", str(self.source), "-o", str(self.output), "--crf", "28", option, value]))
        with self.assertRaisesRegex(helper_models.EncodeError, "does not exist"):
            self.config()
        with self.assertRaisesRegex(helper_models.EncodeError, "cannot be combined"):
            self.config("--recover-workdir", str(self.root))

    def test_thread_selection(self):
        for cpus, workers, threads, option, expected in (
                (32, 7, 2, "auto", 14), (8, 7, 2, "auto", 8), (32, 0, 2, "auto", 32),
                (32, 7, 2, "max", 32), (8, 0, 2, 14, 14)):
            with self.subTest(option=option, cpus=cpus), patch.object(helper_tools, "available_cpus", return_value=(cpus, "test")):
                config = replace(self.config(), workers=workers, threads=threads, vmaf_threads=option)
                self.assertEqual(helper_tools.resolve_vmaf_threads(config)[0], expected)
        for value in ("0", "-1", "no", str(2**32)):
            with self.assertRaises(Exception):
                helper_legacy.vmaf_thread_option(value)

    def test_cpu_fallbacks_affinity_and_quota(self):
        with patch.object(os, "sched_getaffinity", return_value=set(range(16)), create=True), \
             patch.object(helper_tools, "cgroup_cpu_limit", return_value=3):
            self.assertEqual(helper_tools.available_cpus()[0], 3)
        with patch.object(os, "sched_getaffinity", side_effect=OSError(), create=True), \
             patch.object(os, "process_cpu_count", return_value=7, create=True), \
             patch.object(helper_tools, "cgroup_cpu_limit", return_value=None):
            self.assertEqual(helper_tools.available_cpus()[0], 7)
        with patch.object(os, "sched_getaffinity", return_value=set(), create=True), \
             patch.object(os, "process_cpu_count", return_value=None, create=True), \
             patch.object(os, "cpu_count", return_value=6), patch.object(helper_tools, "cgroup_cpu_limit", return_value=None):
            self.assertEqual(helper_tools.available_cpus()[0], 6)
            with patch.object(os, "cpu_count", return_value=None):
                self.assertEqual(helper_tools.available_cpus()[0], 1)

    def test_cgroup_nested_and_inherited_quotas(self):
        data = {"/proc/self/cgroup": "0::/jobs/current\n",
                "/proc/self/mountinfo": "1 0 0:1 / /sys/fs/cgroup rw - cgroup2 cgroup rw\n",
                "/sys/fs/cgroup/jobs/current/cpu.max": "max 100000",
                "/sys/fs/cgroup/jobs/cpu.max": "250000 100000",
                "/sys/fs/cgroup/cpu.max": "400000 100000"}
        def read(path, *args, **kwargs):
            if str(path) not in data:
                raise FileNotFoundError()
            return data[str(path)]
        with patch.object(sys, "platform", "linux"), patch.object(Path, "read_text", read):
            self.assertEqual(helper_tools.cgroup_cpu_limit(), 3)
        data = {"/proc/self/cgroup": "2:cpu,cpuacct:/child\n",
                "/proc/self/mountinfo": "1 0 0:1 / /sys/fs/cgroup/cpu rw - cgroup cgroup rw,cpu,cpuacct\n",
                "/sys/fs/cgroup/cpu/child/cpu.cfs_quota_us": "150000",
                "/sys/fs/cgroup/cpu/child/cpu.cfs_period_us": "100000"}
        with patch.object(sys, "platform", "linux"), patch.object(Path, "read_text", read):
            self.assertEqual(helper_tools.cgroup_cpu_limit(), 2)

    def test_statistics_definitions_and_short_clips(self):
        stats = helper_vmaf.vmaf_statistics([0, 20, 40, 60, 80, 100])
        self.assertEqual(stats["mean"], 50)
        self.assertAlmostEqual(stats["population_standard_deviation"], math.sqrt(7000 / 6))
        self.assertEqual(stats["median"], 50)
        self.assertEqual(stats["percentiles"]["P5"], 5)
        self.assertEqual(stats["percentiles"]["P99"], 99)
        self.assertEqual(stats["lows"]["5%"], {"mean": 0, "sample_count": 1})
        self.assertEqual(stats["below_threshold_percentages"]["80"], 4 / 6 * 100)
        self.assertEqual(stats["worst_frames"][0]["frame_index"], 0)
        single = helper_vmaf.vmaf_statistics([90], [5.5])
        self.assertEqual(single["population_standard_deviation"], 0)
        self.assertEqual(single["below_threshold_percentages"]["90"], 0)
        self.assertEqual(single["worst_frames"][0]["source_timestamp_seconds"], 5.5)
        tails = helper_vmaf.vmaf_statistics(list(range(101)))
        self.assertEqual(tails["lows"]["5%"], {"mean": 2.5, "sample_count": 6})
        for scores in ([], [float("nan")], [float("inf")], [True], ["90"]):
            with self.assertRaises(helper_models.EncodeError):
                helper_vmaf.vmaf_statistics(scores)

    def test_report_validation_indices_metrics_completeness_and_mean(self):
        path = self.root / "frames.json"
        good = self.report([80, 90, 100])
        path.write_text(json.dumps(good))
        self.assertEqual(helper_vmaf.load_vmaf_scores(path, 3)[1], [80, 90, 100])
        bad = [[], {}, {"frames": []}, self.report([90]), {**good, "pooled_metrics": {}},
               {**good, "pooled_metrics": {"vmaf": {"mean": 1}}}]
        for value in ("90", None, True, float("nan"), float("inf")):
            altered = self.report([80, 90, 100])
            altered["frames"][1]["metrics"]["vmaf"] = value
            bad.append(altered)
        for index in (0, 3, "1", True):
            altered = self.report([80, 90, 100])
            altered["frames"][1]["frameNum"] = index
            bad.append(altered)
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(helper_models.EncodeError):
                path.write_text(json.dumps(raw))
                helper_vmaf.load_vmaf_scores(path, 3)
        path.write_text('{"frames":')
        with self.assertRaises(helper_models.EncodeError):
            helper_vmaf.load_vmaf_scores(path, 3)
        path.write_text('{"frames":[{"frameNum":0,"metrics":{"vmaf":90.123456}}],'
                        '"pooled_metrics":{"vmaf":{"mean":90.123457}}}')
        helper_vmaf.load_vmaf_scores(path, 1)

    def test_naming_collisions_symlinks_and_hardlinks(self):
        paths = helper_vmaf.vmaf_report_paths(self.config())
        self.assertEqual(paths["frames"].name, "encoded.vmaf.frames.json")
        custom = helper_vmaf.vmaf_report_paths(self.config("--vmaf-log", str(self.root / "odd ['] name.log")))
        self.assertEqual(custom["summary"].name, "odd ['] name.summary.json")
        paths["summary"].touch()
        with self.assertRaisesRegex(helper_models.EncodeError, "already exists"):
            self.config()
        self.config("--overwrite")
        paths["summary"].unlink()
        for protected in (self.source, self.output):
            with self.assertRaisesRegex(helper_models.EncodeError, "aliases media"):
                self.config("--vmaf-log", str(protected), "--overwrite")
            with self.assertRaisesRegex(helper_models.EncodeError, "inside a media file"):
                self.config("--vmaf-log", str(protected / "stats.log"), "--overwrite")
        os.link(self.source, paths["log"])
        with self.assertRaisesRegex(helper_models.EncodeError, "aliases media"):
            self.config("--overwrite")
        paths["log"].unlink()
        paths["log"].symlink_to(self.root / "elsewhere.log")
        with self.assertRaisesRegex(helper_models.EncodeError, "symlink"):
            self.config("--overwrite")

    def test_batch_reports_cannot_alias_other_media(self):
        self.output.unlink()
        output = self.root / "out"
        args = helper_legacy.make_parser().parse_args(["--input-dir", str(self.root), "--output-dir", str(output),
                                                "--crf", "28", "--vmaf"])
        jobs = helper_legacy.plan_jobs(args)
        self.assertEqual(len(jobs), 1)
        # Give two formats the same output/report stem in a batch.
        (self.root / "source.mp4").touch()
        with self.assertRaisesRegex(helper_models.EncodeError, "collision"):
            helper_legacy.plan_jobs(args)
        (self.root / "source.mp4").rename(self.root / "second.mp4")
        args.vmaf_log = self.root / "custom.log"
        with self.assertRaisesRegex(helper_models.EncodeError, "single input"):
            helper_legacy.plan_jobs(args)

    def test_graph_paths_order_and_no_auxiliary_mapping(self):
        ref, dist = Path("/tmp/original ['] name.mkv"), Path('/tmp/dist " name.mkv')
        command = helper_vmaf.vmaf_command(ref, dist, "ffmpeg", 14)
        self.assertEqual(command[command.index("-i") + 1], str(ref))
        self.assertEqual(command[command.index("-i", command.index("-i") + 1) + 1], str(dist))
        graph = command[command.index("-filter_complex") + 1]
        for text in ("[dist][ref]libvmaf", "n_threads=14", "n_subsample=1", "shortest=1",
                     "repeatlast=0", "log_path=vmaf.frames.json", "ts_sync_mode=nearest"):
            self.assertIn(text, graph)
        self.assertEqual(graph.count("settb=AVTB,setpts=N,format=yuv420p10le"), 2)
        for flag in ("-an", "-sn", "-dn", "-progress"):
            self.assertIn(flag, command)
        self.assertNotIn(str(ref), graph)

    def test_preflight_rejects_dimensions_cadence_hdr_color_and_interlace(self):
        good = self.video()
        helper_vmaf.check_comparison(good, self.video(pix_fmt="yuv420p10le"))
        for changes in ({"width": 640}, {"avg_frame_rate": "30/1"}, {"color_transfer": "smpte2084"},
                        {"color_primaries": "bt2020"}, {"field_order": "tt"}, {"pix_fmt": "rgb24"}):
            with self.subTest(changes=changes), self.assertRaises(helper_models.EncodeError):
                helper_vmaf.check_comparison(good, self.video(**changes))
        with self.assertRaisesRegex(helper_models.EncodeError, "color_range"):
            helper_vmaf.check_comparison(self.video(color_range="tv"), self.video(color_range="pc"))

    def test_aspect_ratios_compare_exact_reduced_fractions(self):
        helper_vmaf.check_comparison(self.video(sample_aspect_ratio="160:177"),
                                     self.video(sample_aspect_ratio="320/354"))
        for actual in ("1:1", "160001:177000"):
            with self.subTest(actual=actual), self.assertRaisesRegex(helper_models.EncodeError, "aspect-ratio mismatch") as error:
                helper_vmaf.check_comparison(self.video(sample_aspect_ratio="160:177"), self.video(sample_aspect_ratio=actual))
            self.assertIn(f"reference SAR 160:177; distorted SAR {actual}", str(error.exception))
            self.assertIn("stream-copy remux", str(error.exception))
            self.assertIn("width/height * SAR", str(error.exception))
            self.assertNotIn("color normalization", str(error.exception))

    def test_unknown_aspect_is_permissive_but_explicit(self):
        for unknown in (None, "N/A", "unknown", "unspecified", "reserved", "0:1"):
            for before, after in ((unknown, "160:177"), ("160:177", unknown), (unknown, unknown)):
                with self.subTest(before=before, after=after):
                    reference, distorted = self.video(sample_aspect_ratio=before), self.video(sample_aspect_ratio=after)
                    helper_vmaf.check_comparison(reference, distorted)
                    status = helper_vmaf.aspect_compatibility(reference["streams"][0], distorted["streams"][0])
                    self.assertEqual(status["status"], "unknown")
                    self.assertIn("could not be established", status["note"])
        for bad in ("1:0", "-1:1", "garbage"):
            with self.subTest(bad=bad), self.assertRaisesRegex(helper_models.EncodeError, "Invalid distorted SAR"):
                helper_vmaf.check_comparison(self.video(), self.video(sample_aspect_ratio=bad))

    def test_unknown_aspect_is_recorded_in_log_and_summary(self):
        config = self.config()
        work = self.root / "analysis"
        work.mkdir()
        timeline = {"count": 2, "start_time": 0, "duration": 2 / 24, "timestamps": [0, 1 / 24]}
        def score(command, directory, log, update):
            with log.open("a") as report:
                update("progress=end", report, .5)
            return .5
        with patch.object(helper_vmaf, "probe", return_value=self.video(sample_aspect_ratio="0:1")), \
             patch.object(helper_vmaf, "decoded_timeline", return_value=timeline), \
             patch.object(helper_vmaf, "validate_timelines", return_value=.001), \
             patch.object(helper_vmaf, "stream_process", side_effect=score), \
             patch.object(helper_vmaf, "load_vmaf_scores", return_value=({}, [100, 100])), \
             patch.object(helper_vmaf, "captured", return_value="FFmpeg test"), \
             patch.object(helper_vmaf, "publish_vmaf_reports") as publish, redirect_stdout(io.StringIO()):
            helper_vmaf.run_vmaf(config, self.source, self.video(sample_aspect_ratio="160:177"),
                                 {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}, work, 1, "test")
        summary = publish.call_args.args[3]
        self.assertEqual(summary["aspect_compatibility"]["status"], "unknown")
        self.assertIn("could not be established", (work / "vmaf.log").read_text())

    def test_timeline_rounding_accepts_offsets_but_rejects_drift_and_drop(self):
        before = {"count": 3, "period": 1 / 24, "normalized": [0, 1 / 24, 2 / 24], "duration": .125}
        after = {"count": 3, "period": 1 / 24, "normalized": [0, .042, .083], "duration": .125}
        video = self.video()["streams"][0]
        helper_vmaf.validate_timelines(before, after, video, video)
        with self.assertRaisesRegex(helper_models.EncodeError, "timing mismatch"):
            helper_vmaf.validate_timelines(before, {**after, "normalized": [0, .042, .07]}, video, video)
        with self.assertRaisesRegex(helper_models.EncodeError, "frame counts differ"):
            helper_vmaf.validate_timelines(before, {**after, "count": 2}, video, video)

    def test_timeline_failure_prevents_frame_index_comparison(self):
        work = self.root / "bad-timeline"
        work.mkdir()
        reference = {"count": 3, "period": 1 / 24, "normalized": [0, .042, .083], "duration": .125}
        for distorted, error in (({**reference, "count": 2}, "frame counts differ"),
                                  ({**reference, "normalized": [0, .042, .103]}, "timing mismatch")):
            with self.subTest(error=error), patch.object(helper_vmaf, "probe", return_value=self.video()), \
                 patch.object(helper_vmaf, "decoded_timeline", side_effect=[reference, distorted]), \
                 patch.object(helper_vmaf, "stream_process") as score, self.assertRaisesRegex(helper_models.EncodeError, error):
                helper_vmaf.run_vmaf(self.config(), self.source, self.video(),
                                     {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}, work, 1, "test")
            score.assert_not_called()

    def test_dry_run_writes_nothing(self):
        config = self.config("--dry-run")
        before = set(self.root.iterdir())
        with patch.object(helper_workflows, "probe", return_value=self.video()), \
             patch.object(helper_workflows, "dependencies", return_value={"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}), \
             redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(helper_workflows.encode_file(config), 0)
        self.assertEqual(before, set(self.root.iterdir()))
        self.assertIn("libvmaf thread", stdout.getvalue())
        self.assertIn("summary report", stdout.getvalue())

    def test_publication_race_preserves_existing_summary(self):
        config = self.config()
        work = self.root / "work"
        work.mkdir()
        log = work / "vmaf.log"
        log.write_text("complete")
        (work / "vmaf.frames.json").write_text("{}")
        target = helper_vmaf.vmaf_report_paths(config)["summary"]
        original = helper_vmaf.validate_vmaf_paths
        calls = 0
        def validate(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                target.write_text("Previous complete result")
            original(*args)
        with patch.object(helper_vmaf, "validate_vmaf_paths", side_effect=validate), self.assertRaises(helper_models.EncodeError):
            helper_vmaf.publish_vmaf_reports(config, work, log, {"status": "complete"})
        self.assertEqual(target.read_text(), "Previous complete result")
        self.assertFalse(helper_vmaf.vmaf_report_paths(config)["frames"].exists())

    def test_subprocess_drains_diagnostics_and_progress(self):
        log = self.root / "diag.log"
        lines = []
        command = [sys.executable, "-c", "import sys; sys.stderr.write('x'*200000); print('frame=2'); print('progress=end')"]
        helper_processes.stream_process(command, self.root, log, lambda line, *args: lines.append(line), timeout=10)
        self.assertEqual(lines, ["frame=2", "progress=end"])
        self.assertIn("x" * 1000, log.read_text())

    @unittest.skipIf(os.name == "nt", "POSIX process group")
    def test_cancellation_stops_child_process_group(self):
        stopped = self.root / "child.stopped"
        child = ("import signal,sys,time; from pathlib import Path; "
                 "signal.signal(signal.SIGTERM,lambda *args:(Path(sys.argv[1]).write_text('terminated'),sys.exit(0))); "
                 "print('ready',flush=True); time.sleep(60)")
        command = [sys.executable, "-u", "-c",
                   "import subprocess,sys,time; subprocess.Popen([sys.executable,'-u','-c',sys.argv[1],sys.argv[2]]); time.sleep(60)",
                   child, str(stopped)]
        def interrupt(*args):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            helper_processes.stream_process(command, self.root, self.root / "cancel.log", interrupt)
        self.assertEqual(stopped.read_text(), "terminated")


@unittest.skipUnless(INTEGRATION, "add --integration for real libvmaf and encoder checks")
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

    def test_missing_filter_or_model_caught_before_video_encode(self):
        self.output.write_bytes(b"Previously completed output")
        real_capture = helper_processes.captured
        def capture(command, *args, **kwargs):
            return "Unknown filter" if "filter=libvmaf" in command else real_capture(command, *args, **kwargs)
        with patch.object(helper_vmaf, "captured", side_effect=capture), patch.object(helper_workflows, "run_av1an") as encoder:
            self.run_helper("--overwrite", only=False, expected=1)
            encoder.assert_not_called()
        with patch.object(helper_vmaf, "stream_process", side_effect=helper_models.EncodeError("model not found")), \
             patch.object(helper_workflows, "run_av1an") as encoder:
            self.run_helper("--overwrite", only=False, expected=1)
            encoder.assert_not_called()
        self.assertEqual(self.output.read_bytes(), b"Previously completed output")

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
