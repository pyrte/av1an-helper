"""Vmaf unit contracts."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from av1an_helper_core.models import replace_config as replace
import io
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from av1an_helper_core import legacy as helper_legacy
from av1an_helper_core import models as helper_models
from av1an_helper_core import processes as helper_processes
from av1an_helper_core import tools as helper_tools
from av1an_helper_core import vmaf as helper_vmaf
from av1an_helper_core import workflows as helper_workflows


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

    def test_attached_vmaf_failures_keep_verified_media_for_encode_and_reuse(self):
        config = helper_legacy.plan_jobs(helper_legacy.make_parser().parse_args([
            "-i", str(self.source), "-o", str(self.output), "--crf", "28", "--vmaf", "--overwrite"]))[0]
        tools = {"ffmpeg": "/fixture/ffmpeg", "ffprobe": "/fixture/ffprobe"}
        retained = self.root / "retained"
        retained.mkdir()
        for operation in ("encode", "resume", "recover"):
            for phase in ("vmaf_preflight", "run_vmaf"):
                for error, status in ((helper_models.EncodeError("VMAF unavailable"), 1),
                                      (OSError("VMAF I/O failure"), 1), (KeyboardInterrupt(), 130)):
                    with self.subTest(operation=operation, phase=phase, status=status, error=type(error).__name__):
                        self.output.write_bytes(b"previous output")
                        info = self.video(codec_name="av1", **({"color_transfer": "smpte2084", "color_primaries": "bt2020", "color_space": "bt2020nc", "color_range": "tv", "pix_fmt": "yuv420p10le"}
                                                              if phase == "vmaf_preflight" else {}))
                        info["format"] = {"duration": "2"}
                        job_config = replace(config, operation=operation,
                                             retained_workdir=retained if operation != "encode" else None)

                        def assemble(job, tools, work, *args):
                            staged = work / "encoded.mkv"
                            staged.write_bytes(b"verified video")
                            return (job, staged) if operation == "encode" else staged

                        def fail_analysis(*args):
                            self.assertEqual(self.output.read_bytes(), b"verified video")
                            raise error

                        with ExitStack() as stack:
                            for name, value in (("probe", info), ("dependencies", tools), ("check_resume", 1),
                                                ("resolve_vmaf_threads", (1, "test")), ("verify_grain", None), ("verify_hdr", None)):
                                stack.enter_context(patch.object(helper_workflows, name, return_value=value))
                            stack.enter_context(patch("av1an_helper_core.hdr.frame_side_data", return_value=[]))
                            stack.enter_context(patch.object(shutil, "which", return_value=tools["ffprobe"]))
                            for name in ("finalize_metadata", "finalize_interleaving"):
                                stack.enter_context(patch.object(helper_workflows, name, side_effect=lambda path, *a, **kw: path))
                            stack.enter_context(patch.object(helper_workflows, "assemble_fresh", side_effect=assemble))
                            stack.enter_context(patch.object(helper_workflows, "assemble_resume", side_effect=assemble))
                            stack.enter_context(patch.object(helper_workflows, "assemble_recovery",
                                                            side_effect=lambda job, work: assemble(job, tools, work)))
                            for name in ("vmaf_preflight", "run_vmaf"):
                                stack.enter_context(patch.object(helper_workflows, name,
                                                                side_effect=fail_analysis if name == phase else None))
                            stack.enter_context(redirect_stdout(io.StringIO()))
                            stderr = stack.enter_context(redirect_stderr(io.StringIO()))
                            result = helper_workflows.execute_job(job_config)
                        self.assertEqual(result.exit_code, status, stderr.getvalue())
                        self.assertEqual(result.failure_stage, "vmaf", stderr.getvalue())
                        self.assertTrue(result.media_published)
                        self.assertEqual(self.output.read_bytes(), b"verified video")
                        self.assertEqual(self.source.read_bytes(), b"")
                        self.assertTrue(result.workdir.is_dir())
                        self.assertIn("Completed output preserved", stderr.getvalue())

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

    def test_cambi_preflight_uses_actual_comparison_geometry(self):
        for crop, size in (("1920:816:0:132", "1920x816"), (None, "1920x1080"),
                           ("320:192:0:0", "320x192")):
            with self.subTest(crop=crop):
                config = replace(self.config(), analysis=helper_models.VmafOptions(
                    features=("psnr", "ssim", "cambi"), crop=crop))
                work = self.root / "analysis"
                work.mkdir(exist_ok=True)
                def score(command, directory, log, update, *, timeout):
                    self.assertIn(f"testsrc2=size={size}:rate=24:duration=0.125", command)
                    self.assertIn("name=psnr|name=float_ssim|name=cambi",
                                  command[command.index("-filter_complex") + 1])
                    raw = self.report([100, 100, 100])
                    for name, value in (("psnr_y", 60), ("float_ssim", 1), ("cambi", 0)):
                        raw["pooled_metrics"][name] = {"mean": value}
                        for frame in raw["frames"]:
                            frame["metrics"][name] = value
                    (directory / "vmaf.frames.json").write_text(json.dumps(raw))
                with patch.object(helper_vmaf, "captured", return_value="libvmaf AVOptions ts_sync_mode"), \
                     patch.object(helper_vmaf, "stream_process", side_effect=score):
                    helper_vmaf.vmaf_preflight(config, self.video(width=1920, height=1080),
                                               {"ffmpeg": "/fixture/ffmpeg"}, work, 16)
                self.assertFalse((work / "vmaf-preflight").exists())
                log = (work / "vmaf-preflight.log").read_text()
                self.assertIn(f"Synthetic preflight geometry: {size}", log)
                self.assertIn("VMAF preflight status: complete", log)

    def test_cambi_preflight_still_rejects_missing_metric(self):
        config = replace(self.config(), analysis=helper_models.VmafOptions(features=("cambi",)))
        work = self.root / "analysis"
        work.mkdir()
        def score(command, directory, log, update, *, timeout):
            self.assertIn("testsrc2=size=320x192:rate=24:duration=0.125", command)
            (directory / "vmaf.frames.json").write_text(json.dumps(self.report([100, 100, 100])))
        with patch.object(helper_vmaf, "captured", return_value="libvmaf AVOptions ts_sync_mode"), \
             patch.object(helper_vmaf, "stream_process", side_effect=score):
            with self.assertRaisesRegex(helper_models.EncodeError, "feature cambi produced no results"):
                helper_vmaf.vmaf_preflight(config, self.video(), {"ffmpeg": "/fixture/ffmpeg"}, work, 2)
        self.assertTrue((work / "vmaf-preflight" / "vmaf.frames.json").is_file())
        self.assertIn("VMAF preflight status: failed", (work / "vmaf-preflight.log").read_text())

    def test_standard_vmaf_preflight_remains_small(self):
        config = self.config()
        work = self.root / "analysis"
        work.mkdir()
        def score(command, directory, log, update, *, timeout):
            self.assertIn("testsrc2=size=192x108:rate=24:duration=0.125", command)
            (directory / "vmaf.frames.json").write_text(json.dumps(self.report([100, 100, 100])))
        with patch.object(helper_vmaf, "captured", return_value="libvmaf AVOptions ts_sync_mode"), \
             patch.object(helper_vmaf, "stream_process", side_effect=score):
            helper_vmaf.vmaf_preflight(config, self.video(width=3840, height=2160),
                                       {"ffmpeg": "/fixture/ffmpeg"}, work, 16)
        self.assertIn("VMAF preflight status: complete", (work / "vmaf-preflight.log").read_text())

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

    def test_timing_decoder_threads_split_available_cpu_budget(self):
        for cpus, expected in ((1, (1, 1)), (2, (1, 1)), (3, (1, 2)),
                               (9, (4, 5)), (16, (8, 8)), (32, (16, 16)), (64, (16, 16))):
            with self.subTest(cpus=cpus):
                self.assertEqual(helper_vmaf.timing_decoder_threads(cpus), expected)

    def test_decoded_timeline_passes_decoder_threads_without_skipping_frames(self):
        log = self.root / "scan.log"
        video = self.video()["streams"][0]
        def scan(command, work, diagnostic, update, *, cancel_event):
            self.assertEqual(command[command.index("-threads:v:0") + 1], "8")
            self.assertIn("-show_frames", command)
            self.assertNotIn("-skip_frame", command)
            self.assertNotIn("-skip_loop_filter", command)
            self.assertNotIn("-read_intervals", command)
            for line in ("frame|best_effort_timestamp_time=5.000|duration_time=0.042",
                         "frame|best_effort_timestamp_time=5.042|duration_time=0.041",
                         "frame|best_effort_timestamp_time=5.083|duration_time=0.042"):
                update(line, None, 1.0)
        with patch.object(helper_vmaf, "stream_process", side_effect=scan), redirect_stdout(io.StringIO()):
            result = helper_vmaf.decoded_timeline(self.source, "ffprobe", video, self.root, log,
                                                 decoder_threads=8)
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["timestamps"], [5.0, 5.042, 5.083])
        self.assertAlmostEqual(result["duration"], .125)
        self.assertEqual(result["decoder_threads"], 8)

    def test_parallel_frame_checks_overlap_and_keep_reference_distorted_order(self):
        barrier = threading.Barrier(2)
        video = self.video()["streams"][0]
        log = self.root / "vmaf.log"
        def decode(path, ffprobe, metadata, work, diagnostic, *, label, decoder_threads, cancel_event):
            self.assertEqual(decoder_threads, 8 if label == "reference" else 9)
            # A sequential implementation would time out waiting at this barrier.
            barrier.wait(timeout=3)
            diagnostic.write_text(f"Diagnostic for {label}\n")
            return {"count": 7 if path == self.source else 9}
        with patch.object(helper_vmaf, "available_cpus", return_value=(17, "test")), \
             patch.object(helper_vmaf, "decoded_timeline", side_effect=decode), redirect_stdout(io.StringIO()):
            ref, dist = helper_vmaf.parallel_decoded_timelines(self.source, self.output, "ffprobe",
                                                              video, video, self.root, log)
        self.assertEqual((ref["count"], dist["count"]), (7, 9))
        diagnostics = log.read_text()
        self.assertIn("Diagnostic for reference", diagnostics)
        self.assertIn("Diagnostic for distorted", diagnostics)
        self.assertLess(diagnostics.index("Diagnostic for reference"), diagnostics.index("Diagnostic for distorted"))

    def test_parallel_frame_check_failure_cancels_other_decoder(self):
        barrier = threading.Barrier(2)
        cancelled = threading.Event()
        video = self.video()["streams"][0]
        log = self.root / "vmaf.log"
        def decode(path, ffprobe, metadata, work, diagnostic, *, label, decoder_threads, cancel_event):
            diagnostic.write_text(label)
            barrier.wait(timeout=3)
            if path == self.source:
                raise helper_models.EncodeError("source decode failure")
            if cancel_event.wait(3):
                cancelled.set()
                raise helper_models.EncodeError("sibling cancelled")
            raise AssertionError("sibling did not receive cancellation")
        with patch.object(helper_vmaf, "decoded_timeline", side_effect=decode), redirect_stdout(io.StringIO()), \
             self.assertRaisesRegex(helper_models.EncodeError, "source decode failure"):
            helper_vmaf.parallel_decoded_timelines(self.source, self.output, "ffprobe", video, video, self.root, log)
        self.assertTrue(cancelled.is_set())
        self.assertIn("reference", log.read_text())
        self.assertIn("distorted", log.read_text())

    def test_parallel_main_interrupt_cancels_both_decoders(self):
        barrier = threading.Barrier(3)
        cancelled = [threading.Event(), threading.Event()]
        video = self.video()["streams"][0]
        def decode(path, ffprobe, metadata, work, diagnostic, *, label, decoder_threads, cancel_event):
            barrier.wait(timeout=3)
            if cancel_event.wait(3):
                cancelled[0 if path == self.source else 1].set()
                raise helper_models.EncodeError("cancelled")
            raise AssertionError("worker did not receive cancellation")
        def interrupt(*args, **kwargs):
            barrier.wait(timeout=3)
            raise KeyboardInterrupt()
        with patch.object(helper_vmaf, "decoded_timeline", side_effect=decode), \
             patch.object(helper_vmaf, "wait", side_effect=interrupt), redirect_stdout(io.StringIO()), \
             self.assertRaises(KeyboardInterrupt):
            helper_vmaf.parallel_decoded_timelines(self.source, self.output, "ffprobe",
                                                   video, video, self.root, self.root / "vmaf.log")
        self.assertTrue(all(event.is_set() for event in cancelled))

    def test_external_cancel_stops_real_subprocess(self):
        cancel = threading.Event()
        command = [sys.executable, "-u", "-c", "import time; print('ready', flush=True); time.sleep(60)"]
        started = time.monotonic()
        with self.assertRaisesRegex(helper_models.EncodeError, "cancelled"):
            helper_processes.stream_process(command, self.root, self.root / "external-cancel.log",
                                            lambda *args: cancel.set(), timeout=10, cancel_event=cancel)
        self.assertLess(time.monotonic() - started, 10)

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
                 patch.object(helper_vmaf, "decoded_timeline", side_effect=lambda path, *args, **kwargs: reference if path == self.source else distorted), \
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
