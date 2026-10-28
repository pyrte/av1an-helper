"""Audio unit regressions."""
from __future__ import annotations
from copy import deepcopy
from contextlib import redirect_stdout, redirect_stderr
from av1an_helper_core.models import replace_config as replace
import argparse
import io
from unittest.mock import patch
from av1an_helper_core import legacy as helper_legacy
from av1an_helper_core import media as helper_media
from av1an_helper_core import models as helper_models
from av1an_helper_core import workflows as helper_workflows
from tests.support.helper_unit import HelperUnitCase as _HelperUnitCase


class AudioTests(_HelperUnitCase):
    def test_original_sar_survives_selection_and_blocks_publication_if_remux_loses_it(self):
        source = self.audio_info()
        source["streams"][0]["sample_aspect_ratio"] = "160:177"
        selected = deepcopy(source)
        selected["streams"][0]["sample_aspect_ratio"] = "1:1"
        selected_path = self.root / "selected-input.mkv"
        selected_path.touch()
        config = self.config("--crf", "30", "--audio-tracks", "0", "--overwrite")
        config.output.write_bytes(b"previous output")
        prepared = replace(config, input=selected_path, audio_tracks=None)
        encoded = deepcopy(selected)
        encoded["streams"][0]["codec_name"] = "av1"
        with patch.object(helper_workflows, "probe", side_effect=[source, encoded]), \
             patch.object(helper_workflows, "dependencies", return_value={"ffmpeg": "ffmpeg", "ffprobe": "ffprobe", "av1an": "av1an"}), \
             patch.object(helper_workflows, "grain_preflight"), patch.object(helper_workflows, "audio_preflight"), \
             patch.object(helper_workflows, "prepare_selection", return_value=(prepared, selected)), \
             patch.object(helper_workflows, "run_av1an"), patch.object(helper_media, "probe", return_value=encoded), \
             patch.object(helper_workflows, "finalize_interleaving", side_effect=lambda path, tools: path), \
             patch.object(helper_media, "captured") as remux, patch.object(helper_workflows, "publish") as publish, \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
            result = helper_workflows.execute_job(config)
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.failure_stage, "verification")
        self.assertFalse(result.media_published)
        publish.assert_not_called()
        self.assertIn("-aspect:v:0", remux.call_args.args[0])
        self.assertIn("expected 160:177; actual 1:1", stderr.getvalue())
        self.assertIn("Verification failed", (result.workdir / "finalization.log").read_text())
        self.assertEqual(config.output.read_bytes(), b"previous output")
        self.assertEqual(self.source.read_bytes(), b"")

    def test_audio_bitrate_requires_opus(self):
        with self.assertRaisesRegex(helper_models.EncodeError, "requires --audio opus"):
            self.config("--crf", "30", "--audio-bitrate", "192k")

    def test_audio_selection_syntax(self):
        self.assertIsNone(helper_legacy.audio_track_selection("all"))
        self.assertEqual(helper_legacy.audio_track_selection("none"), ())
        self.assertEqual(helper_legacy.audio_track_selection(" 2, 0 "), (2, 0))
        for value in ["", "0,", "-1", "0,0", "1,,2", "video", "1.0"]:
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                helper_legacy.audio_track_selection(value)

    def test_audio_selection_validates_original_audio_indices(self):
        info = self.audio_info()
        config = self.config("--crf", "30", "--audio-tracks", "1")
        with self.assertRaisesRegex(helper_models.EncodeError, "index 1 is unavailable"):
            helper_media.check_input(info, config)
        with self.assertRaisesRegex(helper_models.EncodeError, "input has no audio"):
            helper_media.selected_audio({"streams": []}, replace(config, audio_tracks=(0,)))

    def test_discarded_layout_is_not_validated_for_opus(self):
        info = self.audio_info()
        side = deepcopy(info["streams"][1])
        side.update(index=2, channel_layout="5.1(side)")
        info["streams"].append(side)
        selected = self.config("--crf", "30", "--audio", "opus", "--audio-tracks", "0")
        helper_media.check_input(info, selected)
        with self.assertRaisesRegex(helper_models.EncodeError, "5.1\\(side\\)"):
            helper_media.check_input(info, replace(selected, audio_tracks=None))

    def test_selection_verification_uses_requested_order(self):
        info = self.audio_info()
        second = deepcopy(info["streams"][1])
        second.update(index=5, channels=2, channel_layout="stereo")
        second["tags"]["title"] = "Stereo"
        info["streams"].append(second)
        config = self.config("--crf", "30", "--audio-tracks", "1,0")
        reordered = {"streams": [second, info["streams"][1]]}
        helper_media.verify_audio(info, reordered, config)
        with self.assertRaisesRegex(helper_models.EncodeError, "channel count changed"):
            helper_media.verify_audio(info, info, config)

    def test_unsupported_layout_not_guessed_from_channel_count(self):
        config = self.config("--crf", "30", "--audio", "opus")
        for layout in ["5.1(side)", "unknown", ""]:
            with self.subTest(layout=layout), self.assertRaisesRegex(helper_models.EncodeError, "Exact layout"):
                helper_media.check_input(self.audio_info(layout), config)

    def test_audio_copy_accepts_side_surround(self):
        helper_media.check_input(self.audio_info("5.1(side)"), self.config("--crf", "30"))

    def test_surround_remap_is_explicit_and_checks_output_layout(self):
        config = self.config("--crf", "30", "--audio", "opus", "--opus-remap-surround")
        for layout, channels, target in [("5.0(side)", 5, "5.0"), ("5.1(side)", 6, "5.1")]:
            with self.subTest(layout=layout):
                source = self.audio_info(layout, channels)
                helper_media.check_input(source, config)
                output = deepcopy(source)
                output["streams"][1].update(codec_name="opus", channel_layout=target)
                helper_media.verify_audio(source, output, config)
                output["streams"][1]["channel_layout"] = "stereo"
                with self.assertRaises(helper_models.EncodeError):
                    helper_media.verify_audio(source, output, config)
        with self.assertRaises(helper_models.EncodeError):
            helper_media.check_input(self.audio_info("unknown"), config)

    def test_remap_option_requires_opus(self):
        with self.assertRaisesRegex(helper_models.EncodeError, "requires --audio opus"):
            self.config("--crf", "30", "--opus-remap-surround")

    def test_small_audio_bitrate_error_explains_kbps_suffix(self):
        config = self.config("--crf", "30", "--audio", "opus", "--opus-remap-surround", "--audio-bitrate", "240")
        with self.assertRaisesRegex(helper_models.EncodeError, "240k"):
            helper_media.check_input(self.audio_info("5.1(side)"), config)

    def test_language_alias_is_not_a_language_change(self):
        self.assertTrue(helper_media.same_language("fra", "fre"))
        self.assertTrue(helper_media.same_language("deu", "ger"))
        self.assertFalse(helper_media.same_language("fra", "eng"))
        self.assertFalse(helper_media.same_language("eng", None))

    def test_verification_detects_dropped_and_remapped_audio(self):
        config = self.config("--crf", "30", "--audio", "opus")
        source = self.audio_info()
        encoded = deepcopy(source)
        encoded["streams"][1]["codec_name"] = "opus"
        encoded["streams"][1]["tags"]["language"] = "fre"
        helper_media.verify_audio(source, encoded, config)
        for mutate in [lambda data: data["streams"].pop(),
                       lambda data: data["streams"][1].update(channel_layout="5.1(side)"),
                       lambda data: data["streams"][1].update(channels=2),
                       lambda data: data["streams"][1]["disposition"].update(default=0),
                       lambda data: data["streams"][1]["tags"].update(language="eng")]:
            broken = deepcopy(encoded)
            mutate(broken)
            with self.assertRaises(helper_models.EncodeError):
                helper_media.verify_audio(source, broken, config)

    def test_audio_preflight_timeout_retains_diagnostics_before_encoding(self):
        config = self.config("--crf", "30", "--audio", "copy")
        def timeout(command, work, log, callback, **kwargs):
            with log.open("a", encoding="utf-8") as report:
                report.write("FFmpeg diagnostic before stalling\n")
            raise helper_models.EncodeError("ffmpeg timed out after 60s")
        with patch.object(helper_media, "stream_process", side_effect=timeout), \
             patch.object(helper_media, "probe", side_effect=AssertionError("probed an incomplete sample")):
            with self.assertRaisesRegex(helper_models.EncodeError, "timed out after 60s") as caught:
                helper_media.audio_preflight(config, self.audio_info(), {"ffmpeg": "ffmpeg"}, self.root)
        log = self.root / "audio-preflight.log"
        self.assertIn(str(log), str(caught.exception))
        self.assertIn("FFmpeg diagnostic before stalling", log.read_text())
        self.assertIn("preflight status: failed", log.read_text())
        self.assertFalse(config.output.exists())

    def test_audio_sample_duration_uses_selected_starts_relative_to_container(self):
        for source_start, track_starts, expected in [
                ("0", ["0", "0.5"], 0.75),
                ("5", ["5", "5.5"], 0.75),
                ("-0.5", ["-0.5", "0"], 0.75),
                ("5", ["4", "5"], 0.25),
                ("N/A", [None, "N/A", "nan", "inf", "-inf"], 0.25),
                (None, [], 0.25)]:
            with self.subTest(source_start=source_start, track_starts=track_starts):
                info = {"format": {"start_time": source_start}}
                tracks = [(index, {"start_time": value}) for index, value in enumerate(track_starts)]
                self.assertEqual(helper_media.audio_sample_duration(info, tracks), expected)
        info = self.audio_info("stereo", 2)
        info["streams"][1]["start_time"] = "10"
        self.assertEqual(helper_media.audio_sample_duration(info, helper_media.selected_audio(
            info, self.config("--crf", "30", "--audio-tracks", "none"))), 0.25)

    def test_audio_preflight_rejects_header_only_tracks_even_with_known_layout(self):
        config = self.config("--crf", "30", "--audio", "copy")
        info = self.audio_info("stereo", 2)
        info["streams"][1]["codec_name"] = "opus"
        for packets in (None, "0", "N/A"):
            with self.subTest(packets=packets):
                sample = deepcopy(info)
                sample["streams"][1]["nb_read_packets"] = packets
                with patch.object(helper_media, "stream_process"), \
                     patch.object(helper_media, "probe", return_value=sample), \
                     self.assertRaisesRegex(helper_models.EncodeError, "no audio packets.*check source start times"):
                    helper_media.audio_preflight(config, info, {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}, self.root)
                self.assertIn("preflight status: failed", (self.root / "audio-preflight.log").read_text())
                self.assertFalse(config.output.exists())
