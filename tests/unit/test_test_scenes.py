"""Regression tests for source-scene extraction (no media tools required)."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from av1an_helper_core import cli, test_scenes as scenes


class TestSceneTests(unittest.TestCase):
    def source(self, duration=180, **video):
        data = {"index": 0, "codec_name": "h264", "pix_fmt": "yuv420p", **video}
        return scenes.Source(Path("source.mkv"), data, (), 0.0, duration, 24.0)

    def test_timestamp_formats_and_filename(self):
        self.assertEqual(scenes.parse_time("9:15.125"), 555.125)
        self.assertEqual(scenes.parse_time("01:05:20"), 3920.0)
        self.assertEqual(scenes.parse_time("42.5"), 42.5)
        self.assertEqual(scenes.scene_name("scene", 2, 555.125), "scene_002_00-09-15-125.mkv")
        self.assertEqual(scenes.timestamp(59.9999), "00:01:00.000")

    def test_invalid_times(self):
        for value in ("", "-1", "NaN", "1:60", "1:60:00", "1:2:3:4", "1:2.a"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                scenes.parse_time(value)

    def test_defaults_and_repeated_manual_times(self):
        args = scenes.parser().parse_args(["movie.mkv", "--times", "9:15", "30:00", "--time", "42", "--auto"])
        self.assertEqual(args.times, [555, 1800, 42])
        self.assertEqual(args.auto, 5)
        self.assertEqual(args.duration, 30)
        self.assertEqual(args.strategy, "even")
        self.assertEqual(args.audio, "none")

    def test_manual_snaps_to_preceding_keyframe_and_sorts(self):
        planned = scenes.plan_scenes(self.source(), [43.25, 3.5], 0, 30, [0, 2, 42, 44], "even", 12, "ffmpeg")
        self.assertEqual([(x.requested, x.start) for x in planned], [(3.5, 2), (43.25, 42)])
        self.assertTrue(all(x.reason == "manual" for x in planned))

    def test_manual_exact_start(self):
        planned = scenes.plan_scenes(self.source(), [3.5], 0, 30, None, "even", 12, "ffmpeg")
        self.assertEqual(planned[0].start, 3.5)

    def test_delayed_video_first_keyframe(self):
        self.assertEqual(scenes.snap_start(0, [0.15, 1.0], 5), 0.15)

    def test_manual_duplicate_keyframe_rejected(self):
        with self.assertRaisesRegex(scenes.SceneError, "same keyframe"):
            scenes.plan_scenes(self.source(), [1, 1.5], 0, 30, [0, 2], "even", 12, "ffmpeg")

    def test_too_short_or_out_of_bounds(self):
        with self.assertRaisesRegex(scenes.SceneError, "shorter"):
            scenes.plan_scenes(self.source(20), [], 1, 30, [0], "even", 12, "ffmpeg")
        with self.assertRaisesRegex(scenes.SceneError, "less than"):
            scenes.plan_scenes(self.source(80), [51], 0, 30, [0, 50], "even", 12, "ffmpeg")

    def test_even_selection_avoids_manual_and_auto_overlap(self):
        planned = scenes.plan_scenes(self.source(), [61], 4, 30, list(range(0, 180, 2)), "even", 16, "ffmpeg")
        self.assertEqual(len(planned), 5)
        self.assertEqual(sum(x.reason == "manual" for x in planned), 1)
        self.assertTrue(all(b.start - a.start >= 30 for a, b in zip(planned, planned[1:])))
        self.assertTrue(all(x.start <= 150 for x in planned))

    def test_coarse_candidate_grid_falls_back_to_viable_keyframes(self):
        candidates = scenes.make_candidates(60, 30, 3, 2, [0, 30, 60], [])
        self.assertEqual(candidates, [0, 30, 60])

    def test_auto_fails_if_not_enough_space(self):
        with self.assertRaisesRegex(scenes.SceneError, "Cannot fit"):
            scenes.plan_scenes(self.source(60), [0], 2, 30, [0, 30], "even", 12, "ffmpeg")

    def test_varied_selection_uses_score_and_feasibility(self):
        starts = [0, 30, 60, 90, 120]
        values = {
            0: scenes.Scores(230, 4, 3),
            30: scenes.Scores(12, 4, 3),
            60: scenes.Scores(110, 65, 4),
            90: scenes.Scores(80, 3, 49),
            120: scenes.Scores(100, 5, 5),
        }
        selected = scenes.choose_auto(starts, 5, 30, 120, values)
        self.assertEqual([(s.start, s.reason) for s in selected],
                         [(30, "dark"), (0, "bright"), (60, "motion"), (90, "detail"), (120, "balanced")])

    def test_score_dimensions_and_motion(self):
        n = scenes.SCORE_WIDTH * scenes.SCORE_HEIGHT
        black, gray = bytes(n), bytes([100]) * n
        self.assertEqual(scenes.score_frames(black + gray), scenes.Scores(50, 100, 0))
        with self.assertRaisesRegex(scenes.SceneError, "incomplete"):
            scenes.score_frames(b"abc")

    def test_exact_hdr_detection(self):
        self.assertTrue(scenes.is_hdr(self.source(color_transfer="smpte2084")))
        self.assertTrue(scenes.is_hdr(self.source(side_data_list=[{"side_data_type": "DOVI configuration record"}])))
        self.assertFalse(scenes.is_hdr(self.source(color_primaries="bt709")))

    def test_overwrite_protects_original_and_existing_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "scene_001.mkv"
            source.touch()
            with self.assertRaisesRegex(scenes.SceneError, "overwrite the source"):
                scenes.validate_targets(source, folder, [source.name], True)
            (folder / "scenes.json").touch()
            with self.assertRaisesRegex(scenes.SceneError, "already exists"):
                scenes.validate_targets(source, folder, ["different.mkv"], False)
            scenes.validate_targets(source, folder, ["different.mkv"], True)

    def test_exact_command_is_lossless_and_video_only(self):
        cmd = scenes.clip_command(self.source(), scenes.Scene(10, 10, "manual"), 30,
                                  Path("test.mkv"), "ffmpeg", True, "none")
        self.assertIn("ffv1", cmd)
        self.assertIn("+yuv420p", cmd)
        self.assertIn("-an", cmd)

    @patch.object(scenes, "run")
    @patch.object(scenes, "probe_json")
    def test_copy_retries_wrong_source_timestamp(self, probe, run):
        probe.side_effect = [
            {"packets": [{"pts_time": "0", "flags": "K__"}]},
            {"packets": [{"pts_time": "2", "flags": "K__"}]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            scenes.copy_clip(self.source(), scenes.Scene(3, 2, "manual"), 30,
                             Path(tmp) / "scene.mkv", [0, 2, 4], "ffmpeg", "ffprobe", "none")
        self.assertEqual(run.call_count, 3)
        self.assertIn("-copyts", run.call_args_list[0].args[0])
        self.assertNotIn("-copyts", run.call_args_list[-1].args[0])

    @patch.object(scenes, "run")
    @patch.object(scenes, "probe_json")
    def test_copy_rejects_unverifiable_start(self, probe, run):
        probe.return_value = {"packets": [{"pts_time": "0", "flags": "K__"}]}
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(scenes.SceneError, "Cannot seek reliably"):
            scenes.copy_clip(self.source(), scenes.Scene(3, 2, "manual"), 30,
                             Path(tmp) / "scene.mkv", [0, 2, 4], "ffmpeg", "ffprobe", "none")
        self.assertEqual(run.call_count, 4)



class ToolsCliTests(unittest.TestCase):
    def test_main_help_lists_tools(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
            cli.parse_request(["--help"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("create source-quality test scenes", output.getvalue())
        self.assertIn("tools input.mkv", output.getvalue())

    def test_tools_help_exposes_options(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
            cli.parse_request(["tools", "--help"])
        self.assertEqual(caught.exception.code, 0)
        for option in ("--auto", "--times", "--strategy", "--duration", "--output-dir",
                       "--prefix", "--exact", "--dry-run", "--audio", "--overwrite"):
            self.assertIn(option, output.getvalue())

    def test_main_and_compatibility_parser_have_identical_options(self):
        arguments = ["a source.mkv", "--auto", "4", "--times", "9:15", "30:00",
                     "--strategy", "varied", "--candidates", "20", "--duration", "45",
                     "-o", "test scenes", "--prefix", "zoo", "--audio", "copy",
                     "--dry-run", "--overwrite"]
        with patch.object(Path, "is_file", side_effect=AssertionError("parse accessed filesystem")):
            request = cli.parse_request(["tools", *arguments])
        self.assertIsInstance(request, cli.ToolsRequest)
        self.assertEqual(request.options.source, Path("a source.mkv"))
        expected = vars(scenes.parser().parse_args(arguments))
        actual = vars(request.options).copy()
        self.assertEqual(actual.pop("command"), "tools")
        self.assertEqual(actual, expected)

    def test_tools_dispatch_skips_encode_planning_and_propagates_exit_status(self):
        with patch.object(cli, "plan_request", side_effect=AssertionError("tools used encode planning")), \
             patch.object(scenes, "run_args", return_value=1) as run:
            self.assertEqual(cli.main(["tools", "source.mkv", "--times", "30", "--dry-run"]), 1)
        args = run.call_args.args[0]
        self.assertEqual(args.times, [30.0])
        self.assertTrue(args.dry_run)

    def test_tools_rejects_unrelated_encode_flags(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            cli.parse_request(["tools", "source.mkv", "--crf", "24"])
        self.assertEqual(caught.exception.code, 2)

    def test_tools_requires_a_source(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            cli.parse_request(["tools"])
        self.assertEqual(caught.exception.code, 2)
