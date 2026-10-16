"""Grain unit regressions."""
from __future__ import annotations
from contextlib import redirect_stdout, redirect_stderr
from av1an_helper_core.models import replace_config as replace
import io
import json
import shutil
from unittest.mock import patch
from av1an_helper_core import encoders as helper_encoders
from av1an_helper_core import grain as helper_grain
from av1an_helper_core import models as helper_models
from av1an_helper_core import retained as helper_retained
from av1an_helper_core import tools as helper_tools
from tests.support.helper_unit import HelperUnitCase as _HelperUnitCase


class GrainTests(_HelperUnitCase):
    def test_grain_cli_bounds_defaults_and_denoise_dependency(self):
        config = self.config("--crf", "30")
        self.assertEqual((config.film_grain, config.film_grain_denoise), (0, 0))
        self.assertEqual(self.config("--crf", "30", "--film-grain", "50", "--film-grain-denoise", "1").film_grain, 50)
        for value in ("-1", "51"):
            with self.subTest(value=value), self.assertRaisesRegex(helper_models.EncodeError, "between 0 and 50"):
                self.config("--crf", "30", "--film-grain", value)
        for options in (("--film-grain", "1.5"), ("--film-grain", "NaN"), ("--film-grain-denoise", "2")):
            with self.subTest(options=options), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.config("--crf", "30", *options)
        with self.assertRaisesRegex(helper_models.EncodeError, "requires positive --film-grain"):
            self.config("--crf", "30", "--film-grain-denoise", "1")

    def test_grain_off_preserves_original_commands_and_both_backends(self):
        for encoder, rates, expected in (
                ("svt-av1", ("--crf", "30"), ["--preset", "6", "--lp", "2", "--scd", "0", "--irefresh-type", "2", "--rc", "0", "--crf", "30", "--keyint", "-1"]),
                ("svt-av1", ("--mode", "vbr", "--video-bitrate", "400"), ["--preset", "6", "--lp", "2", "--scd", "0", "--irefresh-type", "2", "--rc", "1", "--tbr", "400"]),
                ("libaom", ("--crf", "30"), ["--good", "--cpu-used=4", "--threads=2", "--row-mt=1", "--end-usage=q", "--cq-level=30", "--disable-kf", "--kf-max-dist=9999"]),
                ("libaom", ("--mode", "vbr", "--video-bitrate", "400"), ["--good", "--cpu-used=4", "--threads=2", "--row-mt=1", "--end-usage=vbr", "--target-bitrate=400"])):
            with self.subTest(encoder=encoder, rates=rates):
                config = self.config("--encoder", encoder, *rates)
                self.assertEqual(helper_encoders.video_params(config), expected)
                self.assertEqual(helper_encoders.video_params(replace(config, film_grain=0, film_grain_denoise=0)), expected)
                for denoise in (0, 1):
                    controls = (["--film-grain", "8", "--film-grain-denoise", str(denoise)] if encoder == "svt-av1"
                                else ["--denoise-noise-level=8", f"--enable-dnl-denoising={denoise}"])
                    self.assertEqual(helper_encoders.video_params(replace(config, film_grain=8, film_grain_denoise=denoise)), expected + controls)

    def test_grain_dependency_checks_are_opt_in_and_exact(self):
        for encoder in ("svt-av1", "libaom"):
            config = self.config("--encoder", encoder, "--crf", "30", "--concat", "ffmpeg")
            help_text = "--preset [0-13] --lp --crf --film-grain-test --film-grain-denoise-other"
            with patch.object(shutil, "which", side_effect=lambda name: "/tools/" + name), \
                 patch.object(helper_tools, "captured", return_value=help_text) as capture:
                helper_tools.dependencies(config, self.audio_info())
                self.assertEqual(capture.call_count, 1)
                with self.assertRaisesRegex(helper_models.EncodeError, "lacks native grain options"):
                    helper_tools.dependencies(replace(config, film_grain=8), self.audio_info())
            controls = "--film-grain --film-grain-denoise" if encoder == "svt-av1" else "--denoise-noise-level= --enable-dnl-denoising="
            with patch.object(shutil, "which", side_effect=lambda name: "/tools/" + name), \
                 patch.object(helper_tools, "captured", side_effect=[help_text + " " + controls, "Supported codecs: h264"]):
                with self.assertRaisesRegex(helper_models.EncodeError, "trace_headers support for AV1"):
                    helper_tools.dependencies(replace(config, film_grain=8), self.audio_info())

    def test_grain_signaling_allows_inactive_frames_and_detects_loss(self):
        config = self.config("--crf", "30", "--film-grain", "8")
        lines = "film_grain_params_present 1 = 1\napply_grain 1 = 0\n"
        with patch.object(helper_grain, "captured", return_value=lines):
            self.assertEqual(helper_grain.grain_signaling(self.source, "ffmpeg")["active_frame_headers"], 0)
            with redirect_stdout(io.StringIO()):
                helper_grain.verify_grain(self.source, config, {"ffmpeg": "ffmpeg"}, self.root)
        with patch.object(helper_grain, "captured", return_value="film_grain_params_present 0 = 0\n"):
            with self.assertRaisesRegex(helper_models.EncodeError, "lacks requested film grain"):
                helper_grain.verify_grain(self.source, config, {"ffmpeg": "ffmpeg"}, self.root)
        with patch.object(helper_grain, "captured", return_value="unrecognized trace_headers filter"):
            with self.assertRaisesRegex(helper_models.EncodeError, "Cannot inspect AV1 grain"):
                helper_grain.grain_signaling(self.source, "ffmpeg")

    def test_grain_preflight_cache_and_failure_are_safe(self):
        config = self.config("--crf", "30", "--film-grain", "8")
        binary = self.root / "fake-binary"
        binary.write_text("fake build")
        tools = {"SvtAv1EncApp": str(binary), "ffmpeg": str(binary), "grain_build": "version1"}
        cache = set()
        with patch.object(helper_grain, "captured", return_value=""), \
             patch.object(helper_grain, "grain_signaling", return_value={"sequence_headers": 1, "enabled_sequence_headers": 1, "active_frame_headers": 0}), \
             redirect_stdout(io.StringIO()):
            helper_grain.grain_preflight(config, tools, self.root, cache)
            with patch.object(helper_grain, "captured", side_effect=AssertionError("cached check ran")):
                helper_grain.grain_preflight(config, tools, self.root, cache)
                helper_grain.grain_preflight(replace(config, resume_workdir=self.root), tools, self.root, set())
        self.assertEqual(len(cache), 1)
        failure_work = self.root / "failure"
        failure_work.mkdir()
        with patch.object(helper_grain, "captured", side_effect=helper_models.EncodeError("unsupported control")), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(helper_models.EncodeError, "before video encoding"):
                helper_grain.grain_preflight(replace(config, film_grain=9), tools, failure_work, cache)
        self.assertEqual(len(cache), 1)
        self.assertIn("unsupported control", (failure_work / "grain-preflight.log").read_text())

    def test_grain_resume_requires_matching_controls_and_recovery_keeps_bitstream(self):
        config, cache, chunks, done = self.resume_state()
        config = replace(config, film_grain=8)
        chunks[0]["video_params"] = helper_encoders.video_params(config)
        (cache / "chunks.json").write_text(json.dumps(chunks))
        (cache / "done.json").write_text(json.dumps(done))
        (cache / "encode" / "00000.ivf").write_bytes(b"chunk")
        self.assertEqual(helper_retained.check_resume(config, {"streams": []}, "ffprobe"), 1)
        for change in ({"film_grain": 0}, {"film_grain": 9}, {"film_grain_denoise": 1}):
            with self.subTest(change=change), self.assertRaisesRegex(helper_models.EncodeError, "--film-grain"):
                helper_retained.check_resume(replace(config, **change), {"streams": []}, "ffprobe")
        retained = self.root / "recovery"
        retained.mkdir()
        (retained / "encoded.mkv").touch()
        with self.assertRaisesRegex(helper_models.EncodeError, "Recovery preserves existing grain"):
            self.config("--recover-workdir", str(retained), "--film-grain", "8")
        recovery = self.config("--recover-workdir", str(retained))
        with patch.object(helper_grain, "grain_signaling", side_effect=[{"enabled_sequence_headers": 0, "active_frame_headers": 0},
                                                                 {"enabled_sequence_headers": 1, "active_frame_headers": 5}]):
            with self.assertRaisesRegex(helper_models.EncodeError, "changed during recovery"):
                helper_grain.verify_grain(self.source, recovery, {"ffmpeg": "ffmpeg"}, self.root)

    def test_grain_settings_propagate_to_directory_jobs(self):
        source = self.batch_folder()
        jobs = self.plan("--input-dir", str(source), "--output-dir", str(self.root / "grain outputs"),
                         "--crf", "30", "--film-grain", "12", "--film-grain-denoise", "1")
        self.assertTrue(jobs)
        self.assertTrue(all((job.film_grain, job.film_grain_denoise) == (12, 1) for job in jobs))
