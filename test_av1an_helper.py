#!/usr/bin/env python3
"""Run unit checks, or add real encodes with: python test_av1an_helper.py --integration."""

from __future__ import annotations

from copy import deepcopy
from contextlib import redirect_stdout, redirect_stderr
from av1an_helper_core.models import replace_config as replace
from decimal import Decimal
from fractions import Fraction
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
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


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.mkv"
        self.source.touch()

    def config(self, *options):
        arguments = ["-i", str(self.source), "-o", str(self.root / "output.mkv")]
        return helper_legacy.get_config(helper_legacy.make_parser().parse_args(arguments + list(options)))

    def audio_info(self, layout="5.1", channels=6):
        return {"streams": [{"codec_type": "video", "codec_name": "ffv1", "width": 320, "height": 192},
                            {"index": 1, "codec_type": "audio", "codec_name": "flac", "channels": channels,
                             "channel_layout": layout, "sample_rate": "48000", "tags": {"language": "fra", "title": "Soundtrack"},
                             "disposition": {"default": 1, "forced": 0}}], "format": {"duration": "2.000"}}

    def test_aspect_ratio_parsing_is_exact_and_reduced(self):
        for value in ("160:177", "320:354", "160/177", " 320/354 "):
            with self.subTest(value=value):
                self.assertEqual(helper_media.parse_aspect_ratio(value), Fraction(160, 177))
        for value in (None, "", "N/A", "unknown", "unspecified", "reserved", "0:1", "0/1"):
            with self.subTest(value=value):
                self.assertIsNone(helper_media.parse_aspect_ratio(value))
        for value in ("1", "1.0:1", "1:0", "0/0", "-1:1", "1:-1", "-1:-1", "1:2:3", "1/x", 1):
            with self.subTest(value=value), self.assertRaisesRegex(helper_models.EncodeError, "Invalid.*SAR"):
                helper_media.parse_aspect_ratio(value)
        self.assertEqual(helper_media.display_aspect_ratio({"width": 708, "height": 480}, Fraction(160, 177)), Fraction(4, 3))
        self.assertEqual(helper_media.display_aspect_ratio({"width": 320, "height": 192}, Fraction(160, 177)), Fraction(800, 531))
        with self.assertRaisesRegex(helper_models.EncodeError, "dimensions"):
            helper_media.display_aspect_ratio({"width": 708, "height": 0}, Fraction(160, 177))

    def test_invalid_source_sar_fails_before_dependencies_or_work(self):
        info = self.audio_info()
        info["streams"][0]["sample_aspect_ratio"] = "1:0"
        with patch.object(helper_workflows, "probe", return_value=info), \
             patch.object(helper_workflows, "dependencies") as dependencies, \
             patch.object(helper_workflows, "create_workdir") as work, redirect_stderr(io.StringIO()):
            self.assertEqual(helper_workflows.encode_file(self.config("--crf", "30")), 1)
        dependencies.assert_not_called()
        work.assert_not_called()

    def test_finalization_sar_fast_path_and_unknown_source(self):
        info = self.audio_info()
        for expected, actual in (("160:177", "320/354"), (None, "1:1"), ("0:1", None), ("1:1", "1/1")):
            info["streams"][0]["sample_aspect_ratio"] = expected
            encoded = deepcopy(info)
            encoded["streams"][0].update(codec_name="av1", sample_aspect_ratio=actual)
            staged = self.root / "encoded.mkv"
            with self.subTest(expected=expected, actual=actual), \
                 patch.object(helper_media, "probe", return_value=encoded), \
                 patch.object(helper_media, "captured") as remux, redirect_stdout(io.StringIO()):
                self.assertEqual(helper_media.finalize_metadata(staged, self.config("--crf", "30"), info,
                                                               {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}), staged)
                remux.assert_not_called()

    def test_finalization_restores_missing_or_different_sar_with_exact_dar(self):
        info = self.audio_info()
        info["streams"][0].update(width=708, height=480, sample_aspect_ratio="160:177")
        for actual in (None, "0:1", "1:1"):
            encoded = deepcopy(info)
            encoded["streams"][0].update(codec_name="av1", sample_aspect_ratio=actual)
            with self.subTest(actual=actual), patch.object(helper_media, "probe", return_value=encoded), \
                 patch.object(helper_media, "captured") as remux, redirect_stdout(io.StringIO()) as stdout:
                result = helper_media.finalize_metadata(self.root / "encoded.mkv", self.config("--crf", "30"), info,
                                                       {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"})
            self.assertEqual(result.name, "named.mkv")
            command = remux.call_args.args[0]
            self.assertEqual(command[command.index("-aspect:v:0") + 1], "4:3")
            self.assertEqual(command[command.index("-c") + 1], "copy")
            self.assertIn("Restoring source SAR", stdout.getvalue())
        encoded["streams"][0]["width"] = 704
        with patch.object(helper_media, "probe", return_value=encoded), patch.object(helper_media, "captured") as remux, \
             self.assertRaisesRegex(helper_models.EncodeError, "width changed"):
            helper_media.finalize_metadata(self.root / "encoded.mkv", self.config("--crf", "30"), info,
                                           {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"})
        remux.assert_not_called()

    def test_sar_restoration_combines_with_auxiliary_metadata_and_dispositions(self):
        info = self.audio_info()
        info["streams"][0]["sample_aspect_ratio"] = "160:177"
        info["streams"].append({"index": 2, "codec_type": "attachment", "extradata_hash": "SHA256:abc",
                                "tags": {"filename": "font.ttf"}})
        encoded = deepcopy(info)
        encoded["streams"].pop()
        encoded["streams"][0].update(codec_name="av1", sample_aspect_ratio="1:1")
        encoded["streams"][1]["disposition"]["default"] = 0
        for extension in ("mkv", "mp4"):
            config = replace(self.config("--crf", "30"), output=self.root / f"output.{extension}")
            with self.subTest(extension=extension), patch.object(helper_media, "probe", return_value=encoded), \
                 patch.object(helper_media, "captured") as remux, redirect_stdout(io.StringIO()):
                helper_media.finalize_metadata(self.root / f"encoded.{extension}", config, info,
                                               {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"})
            remux.assert_called_once()
            command = remux.call_args.args[0]
            for token in ("-aspect:v:0", "800:531", "1:t?", "1:s?", "-map_chapters", "-disposition:a:0", "default"):
                self.assertIn(token, command)
            if extension == "mp4":
                self.assertIn("handler_name=Soundtrack", command)

    def test_output_sar_verification_uses_original_video_and_requires_exact_equality(self):
        source = self.audio_info()
        original = {**source["streams"][0], "sample_aspect_ratio": "160:177"}
        encoded = deepcopy(source)
        encoded["streams"][0].update(codec_name="av1", sample_aspect_ratio="320/354")
        config = self.config("--crf", "30")
        helper_media.verify_output(source, encoded, config, reference_video=original)
        for actual in (None, "0:1", "1:1", "160001:177000"):
            encoded["streams"][0]["sample_aspect_ratio"] = actual
            with self.subTest(actual=actual), self.assertRaisesRegex(helper_models.EncodeError, "expected 160:177; actual"):
                helper_media.verify_output(source, encoded, config, reference_video=original)
        helper_media.verify_output(source, encoded, config)  # Unknown source SAR remains permissive.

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

    def test_sar_restoration_appears_in_dry_run_without_writes(self):
        source = self.audio_info()
        source["streams"][0].update(width=708, height=480, sample_aspect_ratio="160:177")
        before = set(self.root.iterdir())
        with patch.object(helper_workflows, "probe", return_value=source), \
             patch.object(helper_workflows, "dependencies", return_value={"ffmpeg": "ffmpeg", "ffprobe": "ffprobe", "av1an": "av1an"}), \
             redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(helper_workflows.encode_file(self.config("--crf", "30", "--dry-run")), 0)
        self.assertIn("-aspect:v:0 4:3", stdout.getvalue())
        self.assertEqual(set(self.root.iterdir()), before)

    def test_rate_control_requires_correct_arguments(self):
        for arguments in [(), ("--mode", "vbr"), ("--crf", "30", "--video-bitrate", "2000"),
                          ("--mode", "vbr", "--video-bitrate", "2000", "--crf", "30")]:
            with self.subTest(arguments=arguments), self.assertRaises(helper_models.EncodeError):
                self.config(*arguments)

    def test_quality_and_speed_are_encoder_specific(self):
        self.assertEqual(self.config("--crf", "30.25").crf, Decimal("30.25"))
        for arguments in [("--crf", "30.1"), ("--encoder", "libaom", "--crf", "30.25"),
                          ("--encoder", "libaom", "--crf", "64"), ("--crf", "30", "--speed", "14"),
                          ("--encoder", "libaom", "--crf", "30", "--speed", "7")]:
            with self.subTest(arguments=arguments), self.assertRaises(helper_models.EncodeError):
                self.config(*arguments)

    def test_bitrate_units_and_invalid_values(self):
        self.assertEqual(helper_legacy.audio_bitrate("192k"), 192_000)
        self.assertEqual(helper_legacy.audio_bitrate("0.5m"), 500_000)
        self.assertIsNone(helper_legacy.audio_bitrate("auto"))
        for value in ["0", "-2k", "NaN", "0.5", "192kbps"]:
            with self.subTest(value=value), self.assertRaises(Exception):
                helper_legacy.audio_bitrate(value)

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

    def test_input_output_aliases_are_rejected(self):
        output = self.root / "output.mkv"
        os.link(self.source, output)
        with self.assertRaisesRegex(helper_models.EncodeError, "different files"):
            self.config("--crf", "30", "--overwrite")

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

    def test_unsupported_webm_tracks_fail_before_encoding(self):
        config = replace(self.config("--crf", "30"), output=self.root / "output.webm")
        with self.assertRaisesRegex(helper_models.EncodeError, "WebM audio"):
            helper_media.check_input(self.audio_info(), config)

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

    def test_verification_rejects_duration_drift(self):
        config = self.config("--crf", "30")
        source = self.audio_info()
        encoded = deepcopy(source)
        encoded["streams"][0]["codec_name"] = "av1"
        encoded["format"]["duration"] = "3.000"
        with self.assertRaisesRegex(helper_models.EncodeError, "Duration changed"):
            helper_media.verify_output(source, encoded, config)

    def test_publish_will_not_clobber_a_file_created_during_encoding(self):
        staged, final = self.root / "staged.mkv", self.root / "final.mkv"
        staged.write_bytes(b"new video")
        final.write_bytes(b"existing video")
        with self.assertRaises(helper_models.EncodeError):
            helper_storage.publish(staged, final, False)
        self.assertEqual(final.read_bytes(), b"existing video")
        self.assertEqual(staged.read_bytes(), b"new video")
        helper_storage.publish(staged, final, True)
        self.assertEqual(final.read_bytes(), b"new video")

    def attachment_info(self):
        return {"streams": [
            {"codec_type": "attachment", "codec_name": "ttf", "extradata_hash": "SHA256:abcd",
             "tags": {"filename": "font.ttf", "mimetype": "application/x-truetype-font"}},
            {"codec_type": "attachment", "extradata_hash": "SHA256:1234",
             "tags": {"filename": "notes.txt", "mimetype": "text/plain"}},
        ]}

    def test_attachment_labels_and_order_do_not_change_content(self):
        source = self.attachment_info()
        output = deepcopy(source)
        output["streams"][0].pop("codec_name")
        output["streams"][0]["tags"]["mimetype"] = "font/ttf"
        output["streams"].reverse()
        helper_media.verify_attachments(source, output)

    def test_attachment_verification_detects_loss_corruption_and_duplicates(self):
        source = self.attachment_info()
        for mutation in [lambda data: data["streams"].pop(),
                         lambda data: data["streams"][0].update(extradata_hash="SHA256:ffff"),
                         lambda data: data["streams"][0]["tags"].update(filename="other.ttf"),
                         lambda data: data["streams"].append(deepcopy(data["streams"][0]))]:
            with self.subTest(mutation=mutation):
                output = deepcopy(source)
                mutation(output)
                with self.assertRaisesRegex(helper_models.EncodeError, "Attachments missing or changed"):
                    helper_media.verify_attachments(source, output)

    def test_attachment_verification_requires_content_hash(self):
        source = self.attachment_info()
        source["streams"][0].pop("extradata_hash")
        with self.assertRaisesRegex(helper_models.EncodeError, "SHA-256 hash"):
            helper_media.verify_attachments(source, source)

    def test_recovery_requires_completed_output_but_no_quality_settings(self):
        retained = self.root / "retained"
        retained.mkdir()
        with self.assertRaisesRegex(helper_models.EncodeError, "Completed encoded file not found"):
            self.config("--recover-workdir", str(retained))
        (retained / "encoded.mkv").touch()
        config = self.config("--recover-workdir", str(retained), "--audio", "opus")
        self.assertEqual(config.recover_workdir, retained.resolve())
        self.assertIsNone(config.crf)
        with patch.object(shutil, "which", side_effect=lambda name: "/tools/" + name if name in ("ffprobe", "ffmpeg") else None):
            self.assertEqual(set(helper_tools.dependencies(config, self.audio_info())), {"ffmpeg", "ffprobe"})

    def test_recovery_cannot_overwrite_retained_files(self):
        retained = self.root / "retained"
        retained.mkdir()
        encoded = retained / "encoded.mkv"
        encoded.touch()
        for destination in (encoded, retained / "selected-input.mkv"):
            with self.subTest(destination=destination), self.assertRaisesRegex(helper_models.EncodeError, "Recovery output"):
                self.config("--recover-workdir", str(retained), "-o", str(destination), "--overwrite")
        alias = self.root / "encoded-alias.mkv"
        os.link(encoded, alias)
        with self.assertRaisesRegex(helper_models.EncodeError, "Recovery output"):
            self.config("--recover-workdir", str(retained), "-o", str(alias), "--overwrite")

    def test_explicit_concat_overrides_installed_mkvmerge(self):
        config = self.config("--crf", "30", "--concat", "ffmpeg")
        tools = {"av1an": "av1an", "ffmpeg": "ffmpeg", "mkvmerge": "mkvmerge"}
        command = helper_encoders.build_command(config, self.audio_info(), tools, self.root)
        self.assertEqual(command[command.index("--concat") + 1], "ffmpeg")
        with self.assertRaisesRegex(helper_models.EncodeError, "requires .mkv"):
            self.config("--crf", "30", "--concat", "mkvmerge", "-o", str(self.root / "output.mp4"))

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

    def test_mkvmerge_locale_failure_is_caught_during_dependency_check(self):
        config = self.config("--crf", "30")
        def captured(command, *args, **kwargs):
            if command[0] == "/tools/mkvmerge":
                raise helper_models.EncodeError("locale::facet::_S_create_c_locale name not valid")
            return "--preset [0-13] --lp --crf"
        with patch.object(shutil, "which", side_effect=lambda name: "/tools/" + name), \
             patch.object(helper_tools, "captured", side_effect=captured):
            with self.assertRaisesRegex(helper_models.EncodeError, "LC_ALL=C LANG=C"):
                helper_tools.dependencies(config, self.audio_info())
            tools = helper_tools.dependencies(replace(config, concat="ffmpeg"), self.audio_info())
            self.assertNotIn("mkvmerge", tools)

    def resume_state(self):
        retained = self.root / "resume"
        cache = retained / "av1an"
        (cache / "encode").mkdir(parents=True, exist_ok=True)
        config = self.config("--crf", "30", "--resume-workdir", str(retained))
        chunk = {"index": 0, "temp": str(cache.resolve()), "output_ext": "ivf", "passes": 1,
                 "encoder": "svt_av1", "video_params": helper_encoders.video_params(config)}
        done = {"frames": 2, "done": {"00000": {"frames": 2, "size_bytes": 5}}, "audio_done": True}
        return config, cache, [chunk], done

    def test_resume_reuses_original_cache_and_sets_native_resume(self):
        config, cache, chunks, done = self.resume_state()
        (cache / "chunks.json").write_text(json.dumps(chunks))
        (cache / "done.json").write_text(json.dumps(done))
        (cache / "encode" / "00000.ivf").write_bytes(b"chunk")
        self.assertEqual(helper_retained.check_resume(config, {"streams": []}, "ffprobe"), 1)
        command = helper_encoders.build_command(config, self.audio_info(), {"av1an": "av1an", "ffmpeg": "ffmpeg"}, self.root / "fresh")
        self.assertIn("--resume", command)
        self.assertEqual(Path(command[command.index("--temp") + 1]), cache.resolve())

    def test_resume_rejects_missing_incomplete_or_incompatible_state(self):
        config, cache, chunks, done = self.resume_state()
        with self.assertRaisesRegex(helper_models.EncodeError, "chunks.json and done.json"):
            helper_retained.check_resume(config, {"streams": []}, "ffprobe")
        mutations = [lambda c, d: d.update(done={}),
                     lambda c, d: c[0].update(video_params=["--changed"]),
                     lambda c, d: c[0].update(temp=None),
                     lambda c, d: c[0].update(temp=str(self.root / "other")),
                     lambda c, d: d.update(frames=3),
                     lambda c, d: d.update(audio_done=False),
                     lambda c, d: d["done"]["00000"].update(size_bytes=1),
                     lambda c, d: c.append(deepcopy(c[0]))]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                current_chunks, current_done = deepcopy(chunks), deepcopy(done)
                mutate(current_chunks, current_done)
                (cache / "chunks.json").write_text(json.dumps(current_chunks))
                (cache / "done.json").write_text(json.dumps(current_done))
                (cache / "encode" / "00000.ivf").write_bytes(b"chunk")
                with self.assertRaises(helper_models.EncodeError):
                    helper_retained.check_resume(config, {"streams": []}, "ffprobe")
        (cache / "chunks.json").write_text(json.dumps(chunks))
        (cache / "done.json").write_text(json.dumps(done))
        (cache / "encode" / "00000.ivf").unlink()
        with self.assertRaisesRegex(helper_models.EncodeError, "missing or empty"):
            helper_retained.check_resume(config, {"streams": []}, "ffprobe")

    def test_resume_requires_the_retained_selection_without_remapping(self):
        config, cache, _, _ = self.resume_state()
        with self.assertRaisesRegex(helper_models.EncodeError, "omit --audio-tracks"):
            self.config("--crf", "30", "--resume-workdir", str(config.resume_workdir), "--audio-tracks", "0")
        with self.assertRaisesRegex(helper_models.EncodeError, "outside"):
            self.config("--crf", "30", "--resume-workdir", str(config.resume_workdir), "-o", str(cache / "output.mkv"))
        (config.resume_workdir / "selected-input.mkv").touch()
        with self.assertRaisesRegex(helper_models.EncodeError, "already selected input"):
            self.config("--crf", "30", "--resume-workdir", str(config.resume_workdir))

    def plan(self, *arguments):
        return helper_legacy.plan_jobs(helper_legacy.make_parser().parse_args(list(arguments)))

    def batch_folder(self):
        folder = self.root / "inputs"
        folder.mkdir()
        for name in ("01.mkv", "02.mp4", "03.MKV"):
            (folder / name).write_bytes(name.encode())
        return folder

    def test_specific_file_and_directory_output_naming(self):
        output = self.root / "out"
        for arguments, name in [(("--output-dir", str(output)), "source.av1.mkv"),
                                (("-o", str(output)), "source.av1.mkv"),
                                (("--output-dir", str(output), "--output-format", "webm", "--output-suffix", "_encoded"), "source_encoded.webm"),
                                (("--output-dir", str(output), "--output-suffix", ""), "source.mkv")]:
            with self.subTest(arguments=arguments):
                jobs = self.plan("-i", str(self.source), "--crf", "30", *arguments)
                self.assertEqual(len(jobs), 1)
                self.assertEqual(jobs[0].output, (output / name).resolve())
                self.assertFalse(output.exists())
        output.mkdir()
        self.assertEqual(self.plan("-i", str(self.source), "-o", str(output), "--crf", "30")[0].output.name,
                         "source.av1.mkv")
        self.assertEqual(self.plan("-i", str(self.source), "-o", str(self.root / "renamed.mp4"), "--crf", "30")[0].output.name,
                         "renamed.mp4")

    def test_directory_discovery_filters_files_and_is_deterministic(self):
        source = self.batch_folder()
        (source / "notes.txt").touch()
        (source / ".hidden.mkv").touch()
        (source / "nested").mkdir()
        (source / "nested" / "04.mkv").touch()
        output = self.root / "out"
        jobs = self.plan("--input-dir", str(source), "--output-dir", str(output), "--crf", "30")
        self.assertEqual([job.input.name for job in jobs], ["01.mkv", "02.mp4", "03.MKV"])
        self.assertEqual([job.output.name for job in jobs], ["01.av1.mkv", "02.av1.mkv", "03.av1.mkv"])
        self.assertFalse(output.exists())

    def test_recursive_discovery_preserves_structure_and_excludes_output_and_hidden_trees(self):
        source = self.batch_folder()
        for name in ("Season 1", "Season 2", ".old.encode-cache"):
            (source / name).mkdir()
            (source / name / "Episode 01.mkv").touch()
        output = source / "encoded"
        output.mkdir()
        (output / "already encoded.mkv").touch()
        jobs = self.plan("-i", str(source), "-o", str(output), "--crf", "30", "--recursive")
        self.assertEqual(len(jobs), 5)
        self.assertIn((output / "Season 1" / "Episode 01.av1.mkv").resolve(), [job.output for job in jobs])
        self.assertFalse(any(".old.encode-cache" in str(job.input) or job.input.name == "already encoded.mkv" for job in jobs))
        # An output directory above the input is also valid; it must not cause
        # all input files to be excluded as if they were prior outputs.
        ancestor_jobs = self.plan("-i", str(source / "Season 1"), "--output-dir", str(self.root), "--crf", "30")
        self.assertEqual(len(ancestor_jobs), 1)

    def test_batch_rejects_collisions_and_output_aliases_to_any_source(self):
        source = self.root / "collision-input"
        source.mkdir()
        (source / "episode.mkv").write_bytes(b"source one")
        (source / "episode.mp4").write_bytes(b"source two")
        output = self.root / "out"
        with self.assertRaisesRegex(helper_models.EncodeError, "filename collision"):
            self.plan("-i", str(source), "-o", str(output), "--crf", "30")
        self.assertFalse(output.exists())
        (source / "episode.mp4").rename(source / "other.mp4")
        output.mkdir()
        os.link(source / "other.mp4", output / "episode.av1.mkv")
        with self.assertRaisesRegex(helper_models.EncodeError, "replace an input"):
            self.plan("-i", str(source), "-o", str(output), "--crf", "30", "--overwrite")
        self.assertEqual((source / "other.mp4").read_bytes(), b"source two")

    def test_directory_argument_restrictions_are_actionable(self):
        source = self.batch_folder()
        for arguments, message in [
            (("--input-dir", str(self.source), "--output-dir", str(self.root / "out")), "Input directory"),
            (("-i", str(source), "-o", str(self.root / "out.mkv")), "requires an output directory"),
            (("-i", str(source), "-o", str(source)), "must differ"),
            (("-i", str(source), "--output-dir", str(self.source)), "not a directory"),
            (("-i", str(source), "-o", str(self.root / "out"), "--resume-workdir", str(self.root)), "specific input file"),
            (("-i", str(self.source), "-o", str(self.root / "out.mkv"), "--recursive"), "require an input directory"),
            (("-i", str(self.source), "-o", str(self.root / "out.mkv"), "--output-suffix", "_av1"), "requires an output directory"),
            (("-i", str(self.source), "--output-dir", str(self.root / "out"), "--output-suffix", "../bad"), "without path separators"),
            (("-i", str(self.source), "-o", str(self.root / "out.mp4"), "--output-format", "mkv"), "must match"),
        ]:
            with self.subTest(arguments=arguments), self.assertRaisesRegex(helper_models.EncodeError, message):
                self.plan(*arguments, "--crf", "30")

    def test_batch_validates_all_destination_paths_before_encoding(self):
        source = self.batch_folder()
        output = self.root / "out"
        output.mkdir()
        (output / "02.av1.mkv").write_bytes(b"existing output")
        (output / "03.av1.mkv").mkdir()
        arguments = ["-i", str(source), "-o", str(output), "--crf", "30"]
        with patch.object(helper_workflows, "encode_file", side_effect=AssertionError("Encoding started before all paths were checked")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(helper_cli.main(arguments), 1)
        self.assertFalse((output / "01.av1.mkv").exists())
        self.assertEqual((output / "02.av1.mkv").read_bytes(), b"existing output")

    def test_batch_skips_existing_outputs_with_both_cli_syntaxes(self):
        source = self.batch_folder()
        output = self.root / "out"
        output.mkdir()
        existing = output / "02.av1.mkv"
        existing.write_bytes(b"existing output")
        before = (existing.read_bytes(), existing.stat().st_mtime_ns)
        commands = [["-i", str(source), "-o", str(output), "--crf", "30"],
                    ["encode", str(source), "--output-dir", str(output), "--crf", "30"]]
        for command in commands:
            for options in ([], ["--fail-fast"], ["--dry-run"], ["--overwrite"]):
                with self.subTest(command=command, options=options), \
                     patch.object(helper_workflows, "encode_file", return_value=0) as encode, \
                     redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(helper_cli.main(command + options), 0)
                expected = ["01.mkv", "02.mp4", "03.MKV"] if "--overwrite" in options else ["01.mkv", "03.MKV"]
                self.assertEqual([call.args[0].input.name for call in encode.call_args_list], expected)
                self.assertIn("0 skipped" if "--overwrite" in options else "1 skipped", stdout.getvalue())
                self.assertIn("0 failed, 0 not processed", stdout.getvalue())
                self.assertEqual((existing.read_bytes(), existing.stat().st_mtime_ns), before)

    def test_all_existing_outputs_skip_without_probing_or_dependencies(self):
        source = self.batch_folder()
        output = self.root / "out"
        plan = helper_planning.plan_request(helper_cli.parse_request([
            "encode", str(source), "--output-dir", str(output), "--crf", "30", "--vmaf"]))
        output.mkdir()
        for job in plan.jobs:
            job.output.write_bytes(b"existing output")
            for report in helper_vmaf.vmaf_report_paths(job).values():
                report.write_bytes(b"existing report")
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in output.iterdir()}
        for options in ([], ["--fail-fast"], ["--dry-run"]):
            with self.subTest(options=options), \
                 patch.object(helper_workflows, "encode_file") as encode, \
                 patch.object(helper_workflows, "probe") as probe, \
                 patch.object(helper_workflows, "dependencies") as dependencies, \
                 redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(helper_cli.main([
                    "encode", str(source), "--output-dir", str(output), "--crf", "30", "--vmaf", *options]), 0)
            encode.assert_not_called()
            probe.assert_not_called()
            dependencies.assert_not_called()
            self.assertIn("0 failed, 0 not processed, 3 skipped", stdout.getvalue())
        self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in output.iterdir()}, before)

    def test_single_file_existing_output_is_a_successful_skip(self):
        output = self.root / "existing.mkv"
        output.write_bytes(b"existing output")
        before = (output.read_bytes(), output.stat().st_mtime_ns)
        for prefix in (["-i", str(self.source)], ["encode", str(self.source)]):
            with self.subTest(prefix=prefix), patch.object(helper_workflows, "encode_file") as encode, \
                 redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(helper_cli.main([*prefix, "-o", str(output), "--crf", "30"]), 0)
            encode.assert_not_called()
            self.assertIn("Skipping", stdout.getvalue())
            self.assertIn("output already exists", stdout.getvalue())
        self.assertEqual((output.read_bytes(), output.stat().st_mtime_ns), before)

    def test_batch_skips_output_created_while_an_earlier_file_encodes(self):
        source = self.batch_folder()
        output = self.root / "out"
        plan = helper_planning.plan_request(helper_cli.parse_request([
            "encode", str(source), "--output-dir", str(output), "--crf", "30"]))
        def encode_file(config):
            if config == plan.jobs[0]:
                output.mkdir()
                plan.jobs[1].output.write_bytes(b"created during batch")
            return 0
        with patch.object(helper_workflows, "encode_file", side_effect=encode_file) as encode, \
             redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(helper_workflows.run_plan(plan), 0)
        self.assertEqual([call.args[0] for call in encode.call_args_list], [plan.jobs[0], plan.jobs[2]])
        self.assertIn("2 succeeded, 0 failed, 0 not processed, 1 skipped", stdout.getvalue())
        self.assertEqual(plan.jobs[1].output.read_bytes(), b"created during batch")

    def test_existing_output_does_not_mask_collisions_or_source_aliases(self):
        source = self.batch_folder()
        (source / "01.mp4").touch()
        output = self.root / "out"
        output.mkdir()
        existing = output / "01.av1.mkv"
        existing.write_bytes(b"existing output")
        arguments = ["encode", str(source), "--output-dir", str(output), "--crf", "30"]
        with self.assertRaisesRegex(helper_models.EncodeError, "filename collision"):
            helper_planning.plan_request(helper_cli.parse_request(arguments))
        (source / "01.mp4").unlink()
        existing.unlink()
        os.link(source / "02.mp4", existing)
        with self.assertRaisesRegex(helper_models.EncodeError, "replace an input"):
            helper_planning.plan_request(helper_cli.parse_request(arguments))

    def test_batch_failure_policy_and_interrupt_stop(self):
        source = self.batch_folder()
        arguments = ["-i", str(source), "-o", str(self.root / "out"), "--crf", "30"]
        for options, statuses, count, expected in [([], [0, 1, 0], 3, 1),
                                                   (["--fail-fast"], [1], 1, 1),
                                                   ([], [130], 1, 130)]:
            with self.subTest(options=options, statuses=statuses), \
                 patch.object(helper_workflows, "encode_file", side_effect=statuses) as encode, \
                 redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()):
                self.assertEqual(helper_cli.main(arguments + options), expected)
                self.assertEqual(encode.call_count, count)
                self.assertIn("Batch summary", stdout.getvalue())
        self.assertFalse((self.root / "out").exists())

    def test_empty_directory_has_recursive_hint_and_blocks_invalid_parent(self):
        source = self.root / "empty"
        source.mkdir()
        (source / "notes.txt").touch()
        with self.assertRaisesRegex(helper_models.EncodeError, "add --recursive"):
            self.plan("-i", str(source), "-o", str(self.root / "out"), "--crf", "30")
        parent_file = self.root / "blocked parent"
        parent_file.touch()
        with self.assertRaisesRegex(helper_models.EncodeError, "parent is not a directory"):
            self.plan("-i", str(self.source), "-o", str(parent_file / "output.mkv"), "--crf", "30")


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


@unittest.skipUnless(INTEGRATION, "add --integration to run real encoders")
class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = [tool for tool in ["av1an", "ffmpeg", "ffprobe", "aomenc", "SvtAv1EncApp"] if not shutil.which(tool)]
        if missing:
            raise unittest.SkipTest("Missing tools: " + ", ".join(missing))
        cls.temp = tempfile.TemporaryDirectory(prefix="av1an-helper-tests-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.script = Path(HELPER_SCRIPT).resolve()
        subtitle = cls.root / "subtitles.srt"
        subtitle.write_text("1\n00:00:00,100 --> 00:00:01,700\nPreserved subtitle\n", encoding="utf-8")
        attachment = cls.root / "notes.txt"
        attachment.write_text("Preserve this attachment.\n", encoding="utf-8")
        chapters = cls.root / "chapters.ffmeta"
        chapters.write_text(";FFMETADATA1\ntitle=Test movie\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=First\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=2000\ntitle=Second\n", encoding="utf-8")
        cls.source = cls.root / "input with spaces.mkv"
        command = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x192:rate=24:duration=2"]
        # Distinct sine frequencies per speaker let us verify actual channel order.
        for layout, frequencies in [("mono", [440]), ("stereo", [550, 660]),
                                    ("5.1", [220, 330, 440, 55, 550, 660]),
                                    ("7.1", [220, 330, 440, 55, 550, 660, 770, 880])]:
            rate = 44100 if layout == "mono" else 48000
            expressions = "|".join(f"0.05*sin(2*PI*{frequency}*t)" for frequency in frequencies)
            command += ["-f", "lavfi", "-i", f"aevalsrc={expressions}:s={rate}:d=2:c={layout}"]
        command += ["-i", str(subtitle), "-f", "ffmetadata", "-i", str(chapters)]
        for index in range(6):
            command += ["-map", str(index)]
        command += ["-map_metadata", "6", "-map_chapters", "6", "-c:v", "ffv1", "-c:a", "flac", "-c:s", "srt",
                    "-attach", str(attachment), "-metadata:s:t:0", "mimetype=text/plain", "-metadata:s:t:0", "filename=notes.txt"]
        for index, language in enumerate(["eng", "fra", "jpn", "deu"]):
            command += [f"-metadata:s:a:{index}", f"language={language}", f"-metadata:s:a:{index}", f"title=Track {index} soundtrack",
                        f"-disposition:a:{index}", "default" if index == 1 else "forced" if index == 2 else "0"]
        command += ["-y", str(cls.source)]
        cls.run_command(command)
        cls.info = helper_media.probe(cls.source, shutil.which("ffprobe"))
        cls.simple = cls.root / "simple.mkv"
        cls.run_command(["ffmpeg", "-v", "error", "-i", str(cls.source), "-map", "0:v", "-map", "0:a:1", "-map_chapters", "-1", "-c", "copy", "-y", str(cls.simple)])
        cls.silent = cls.root / "no audio.mkv"
        cls.run_command(["ffmpeg", "-v", "error", "-i", str(cls.source), "-map", "0:v", "-map_chapters", "-1", "-c", "copy", "-y", str(cls.silent)])

    @classmethod
    def run_command(cls, command, expected=0):
        result = subprocess.run(command, capture_output=True, text=True, timeout=180)
        if result.returncode != expected:
            raise AssertionError(f"Command returned {result.returncode}, expected {expected}:\n{result.stdout[-4000:]}\n{result.stderr[-8000:]}")
        return result

    def encode(self, name, encoder="svt-av1", mode="crf", source=None, extension=".mkv", audio="opus", extra=()):
        output = self.root / (name + extension)
        command = [sys.executable, str(self.script), "-i", str(source or self.source), "-o", str(output),
                   "--encoder", encoder, "--speed", "12" if encoder == "svt-av1" else "6", "--mode", mode,
                   "--audio", audio, "--workers", "1", "--keep-temp"]
        command += ["--crf", "35"] if mode == "crf" else ["--video-bitrate", "400"]
        self.run_command(command + list(extra))
        return output

    def assert_video_packets(self, output):
        result = self.run_command(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "json", str(output)])
        self.assertEqual(json.loads(result.stdout)["streams"][0]["nb_read_packets"], "48")

    def assert_surround_channel_order(self, output):
        # Decode 0.5 seconds after pre-roll; estimate each channel's fundamental
        # from positive zero crossings. This catches swapped channels despite
        # unchanged channel count and layout tags.
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output), "-ss", "0.5", "-t", "0.5", "-map", "0:a:3", "-f", "f32le", "-c:a", "pcm_f32le", "-"])
        values = struct.unpack(f"<{len(raw) // 4}f", raw)
        expected = [220, 330, 440, 55, 550, 660, 770, 880]
        for channel, frequency in enumerate(expected):
            samples = values[channel::8]
            crossings = sum(left <= 0 < right for left, right in zip(samples, samples[1:]))
            self.assertAlmostEqual(crossings / (len(samples) / 48000), frequency, delta=8, msg=f"Channel {channel} was reordered")

    def test_01_encoder_rate_control_matrix(self):
        for encoder in ["svt-av1", "libaom"]:
            for mode in ["crf", "vbr"]:
                with self.subTest(encoder=encoder, mode=mode):
                    name = f"{encoder}-{mode}"
                    output = self.encode(name, encoder=encoder, mode=mode)
                    self.assert_video_packets(output)
                    info = helper_media.probe(output, shutil.which("ffprobe"))
                    self.assertEqual([s["channel_layout"] for s in helper_media.streams(info, "audio")], ["mono", "stereo", "5.1", "7.1"])
                    self.assertEqual(len(info["chapters"]), 2)
                    self.assertEqual(len(helper_media.streams(info, "subtitle")), 1)
                    self.assertEqual(len(helper_media.streams(info, "attachment")), 1)
                    self.assert_surround_channel_order(output)
                    if mode == "vbr":
                        work = next(self.root.glob(f".{name}.encode-*"))
                        suffix = ".stat" if encoder == "svt-av1" else ".log"
                        stats = [p for p in (work / "av1an").rglob("*" + suffix) if p.stat().st_size]
                        self.assertTrue(stats, "Expected real two-pass statistics")

    def test_02_audio_copy(self):
        output = self.encode("copy", audio="copy")
        info = helper_media.probe(output, shutil.which("ffprobe"))
        self.assertEqual([s["codec_name"] for s in helper_media.streams(info, "audio")], ["flac"] * 4)

    def test_03_no_audio(self):
        output = self.encode("silent", source=self.silent)
        self.assertEqual(helper_media.streams(helper_media.probe(output, shutil.which("ffprobe")), "audio"), [])

    def test_04_webm(self):
        self.assert_video_packets(self.encode("webm", source=self.simple, extension=".webm"))

    def test_05_mp4(self):
        self.assert_video_packets(self.encode("mp4", source=self.simple, extension=".mp4"))

    def test_06_dry_run_writes_nothing(self):
        directory = self.root / "dry run parent does not exist"
        result = self.run_command([sys.executable, str(self.script), "-i", str(self.source), "-o", str(directory / "video.mkv"), "--crf", "35", "--audio", "opus", "--dry-run"])
        self.assertIn("--passes 1", result.stdout)
        self.assertFalse(directory.exists())

    def test_07_overwrite_is_opt_in(self):
        output = self.root / "existing.mkv"
        output.write_bytes(b"existing video")
        command = [sys.executable, str(self.script), "-i", str(self.silent), "-o", str(output), "--crf", "35", "--speed", "12", "--workers", "1"]
        result = self.run_command(command)
        self.assertIn("output already exists", result.stdout)
        self.assertEqual(output.read_bytes(), b"existing video")
        self.run_command(command + ["--overwrite"])
        self.assert_video_packets(output)

    def test_08_unsupported_layout_and_container_preserve_existing_output(self):
        side = self.root / "side surround.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-i", str(self.simple), "-f", "lavfi", "-i", "anullsrc=channel_layout=5.1(side):sample_rate=48000", "-map", "0:v", "-map", "1:a", "-t", "2", "-c:v", "copy", "-c:a", "ac3", "-y", str(side)])
        output = self.root / "protected.mkv"
        output.write_bytes(b"preserve me")
        result = self.run_command([sys.executable, str(self.script), "-i", str(side), "-o", str(output), "--crf", "35", "--audio", "opus", "--overwrite"], expected=1)
        self.assertIn("5.1(side)", result.stderr)
        self.assertEqual(output.read_bytes(), b"preserve me")
        self.assertFalse(list(self.root.glob(".protected.encode-*")))

    def test_09_selected_tracks_copy_and_opus(self):
        for audio in ("copy", "opus"):
            with self.subTest(audio=audio):
                output = self.encode(f"selected-{audio}", audio=audio, extra=("--audio-tracks", "2,0"))
                info = helper_media.probe(output, shutil.which("ffprobe"))
                tracks = helper_media.streams(info, "audio")
                self.assertEqual([s["channel_layout"] for s in tracks], ["5.1", "mono"])
                self.assertEqual([s["tags"]["title"] for s in tracks], ["Track 2 soundtrack", "Track 0 soundtrack"])
                self.assertEqual([s["codec_name"] for s in tracks], ["flac" if audio == "copy" else "opus"] * 2)
                self.assertEqual([s["disposition"]["default"] for s in tracks], [0, 0])
                self.assertEqual([s["disposition"]["forced"] for s in tracks], [1, 0])
                self.assertEqual(len(info["chapters"]), 2)
                self.assertEqual(len(helper_media.streams(info, "subtitle")), 1)
                self.assertEqual(len(helper_media.streams(info, "attachment")), 1)
                self.assert_video_packets(output)
                # Both tracks have different content and layouts. Verify that
                # source audio 2 really became output audio 0, not just its tags.
                raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output), "-ss", "0.5", "-t", "0.5", "-map", "0:a:0", "-ar", "48000", "-f", "f32le", "-"])
                values = struct.unpack(f"<{len(raw) // 4}f", raw)
                samples = values[0::6]
                crossings = sum(left <= 0 < right for left, right in zip(samples, samples[1:]))
                self.assertAlmostEqual(crossings / (len(samples) / 48000), 220, delta=8)

    def test_10_remove_all_audio(self):
        output = self.encode("removed-audio", extra=("--audio-tracks", "none"))
        info = helper_media.probe(output, shutil.which("ffprobe"))
        self.assertEqual(helper_media.streams(info, "audio"), [])
        self.assertEqual(len(info["chapters"]), 2)
        self.assertEqual(len(helper_media.streams(info, "subtitle")), 1)
        self.assertEqual(len(helper_media.streams(info, "attachment")), 1)
        self.assert_video_packets(output)
        # A discarded FLAC track should not prevent video-only WebM output.
        webm = self.encode("removed-webm", source=self.simple, audio="copy", extension=".webm", extra=("--audio-tracks", "none"))
        self.assertEqual(helper_media.streams(helper_media.probe(webm, shutil.which("ffprobe")), "audio"), [])

    def test_11_invalid_selection_and_selected_dry_run(self):
        directory = self.root / "selection parent does not exist"
        output = directory / "output.mkv"
        command = [sys.executable, str(self.script), "-i", str(self.source), "-o", str(output), "--crf", "35", "--audio", "opus"]
        result = self.run_command(command + ["--audio-tracks", "4"], expected=1)
        self.assertIn("index 4 is unavailable", result.stderr)
        self.assertFalse(directory.exists())
        result = self.run_command(command + ["--audio-tracks", "3,1", "--dry-run"])
        self.assertIn("-map 0:a:3 -map 0:a:1", result.stdout)
        self.assertIn("-channel_layout:a:0 7.1", result.stdout)
        self.assertIn("-channel_layout:a:1 stereo", result.stdout)
        self.assertNotIn("-channel_layout:a:2", result.stdout)
        self.assertFalse(directory.exists())

    def test_12_discarded_unsupported_track_does_not_block_opus(self):
        source = self.root / "mixed layouts.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-i", str(self.simple), "-f", "lavfi", "-i", "anullsrc=channel_layout=5.1(side):sample_rate=48000", "-map", "0:v", "-map", "0:a", "-map", "1:a", "-t", "2", "-c:v", "copy", "-c:a:0", "copy", "-c:a:1", "ac3", "-y", str(source)])
        output = self.encode("kept-supported", source=source, extra=("--audio-tracks", "0"))
        tracks = helper_media.streams(helper_media.probe(output, shutil.which("ffprobe")), "audio")
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["channel_layout"], "stereo")
        self.assertEqual(tracks[0]["codec_name"], "opus")

    def test_13_selected_mp4_track_titles(self):
        source = self.root / "mp4 selection input.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-i", str(self.source), "-map", "0:v", "-map", "0:a:0", "-map", "0:a:1", "-map", "0:a:3", "-map_chapters", "-1", "-c", "copy", "-y", str(source)])
        output = self.encode("selected-mp4", source=source, extension=".mp4", extra=("--audio-tracks", "2,1"))
        tracks = helper_media.streams(helper_media.probe(output, shutil.which("ffprobe")), "audio")
        self.assertEqual([s["channel_layout"] for s in tracks], ["7.1", "stereo"])
        self.assertEqual([s["tags"]["handler_name"] for s in tracks], ["Track 3 soundtrack", "Track 1 soundtrack"])

    def test_14_opt_in_side_surround_remap_preserves_each_channel(self):
        for layout, frequencies, target in [("5.0(side)", [220, 330, 440, 550, 660], "5.0"),
                                            ("5.1(side)", [220, 330, 440, 55, 550, 660], "5.1")]:
            source = self.root / (target + "-side.mkv")
            expression = "|".join(f"0.05*sin(2*PI*{frequency}*t)" for frequency in frequencies)
            self.run_command(["ffmpeg", "-v", "error", "-i", str(self.silent), "-f", "lavfi", "-i", f"aevalsrc={expression}:s=48000:d=2:c={layout}", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "eac3", "-metadata:s:a:0", "title=Side surround", "-y", str(source)])
            source_info = helper_media.probe(source, shutil.which("ffprobe"))
            self.assertEqual(helper_media.streams(source_info, "audio")[0]["channel_layout"], layout)
            for encoder in ("svt-av1", "libaom"):
                with self.subTest(layout=layout, encoder=encoder):
                    output = self.encode(f"remap-{target}-{encoder}", encoder=encoder, mode="vbr", source=source,
                                         extra=("--audio-tracks", "0", "--opus-remap-surround", "--audio-bitrate", "240k"))
                    info = helper_media.probe(output, shutil.which("ffprobe"))
                    track = helper_media.streams(info, "audio")[0]
                    self.assertEqual(track["channel_layout"], target)
                    self.assertEqual(track["channels"], len(frequencies))
                    self.assertEqual(track["tags"]["title"], "Side surround")
                    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output), "-ss", "0.5", "-t", "0.5", "-map", "0:a:0", "-ar", "48000", "-f", "f32le", "-"])
                    values = struct.unpack(f"<{len(raw) // 4}f", raw)
                    for channel, frequency in enumerate(frequencies):
                        samples = values[channel::len(frequencies)]
                        crossings = sum(left <= 0 < right for left, right in zip(samples, samples[1:]))
                        self.assertAlmostEqual(crossings / (len(samples) / 48000), frequency, delta=8,
                                               msg=f"Remapped channel {channel} changed content")

    def font_source(self):
        source = self.root / "with font.mkv"
        if not source.exists():
            font = self.root / "fixture.ttf"
            # A synthetic sfnt header is enough to exercise container font
            # classification; this test does not render the font.
            font.write_bytes(bytes.fromhex("000100000000000000000000"))
            self.run_command(["ffmpeg", "-v", "error", "-i", str(self.source), "-map", "0", "-c", "copy",
                              "-attach", str(font), "-metadata:s:t:1", "mimetype=application/x-truetype-font",
                              "-metadata:s:t:1", "filename=fixture.ttf", "-y", str(source)])
        return source

    def retained_fixture(self, name):
        output = self.encode(name + "-reference", source=self.font_source(), extra=("--audio-tracks", "2"))
        old_work = next(self.root.glob(f".{name}-reference.encode-*"))
        retained = self.root / (name + "-retained")
        retained.mkdir()
        shutil.copy2(output, retained / "encoded.mkv")
        shutil.copy2(old_work / "selected-input.mkv", retained / "selected-input.mkv")
        (retained / "chunk-stats.log").write_text("Keep completed chunk statistics.\n")
        return retained

    def file_hashes(self, directory):
        return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in directory.iterdir() if path.is_file()}

    def packet_hashes(self, path):
        result = self.run_command(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-map", "0:a",
                                   "-c", "copy", "-f", "streamhash", "-hash", "sha256", "-"])
        return result.stdout

    def recovery_arguments(self, retained, output):
        return ["-i", str(retained / "selected-input.mkv"), "-o", str(output),
                "--recover-workdir", str(retained), "--audio", "opus"]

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

    def make_mkvmerge_shim(self, directory):
        directory.mkdir()
        real = shutil.which("mkvmerge")
        if not real:
            self.skipTest("mkvmerge is needed for crash/resume tests")
        shim = directory / "mkvmerge"
        shim.write_text(f'''#!{sys.executable}
import os, sys
args = sys.argv[1:]
mode = os.environ.get("AV1AN_HELPER_TEST_MKV_FAILURE")
is_concat = any(a.startswith("@") for a in args) or any("group_output_" in a or "encoded.mkv" in a for a in args)
if mode == "startup" or (mode == "concat" and is_concat):
    print("terminate called after throwing an instance of 'std::runtime_error'\\n  what(): locale::facet::_S_create_c_locale name not valid", file=sys.stderr)
    sys.exit(2)
os.execv({real!r}, ["mkvmerge", *args])
''')
        shim.chmod(0o755)
        return directory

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

    def test_21_explicit_ffmpeg_concat(self):
        output = self.encode("explicit-ffmpeg-concat", extra=("--concat", "ffmpeg"))
        self.assert_video_packets(output)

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


    def grain_source(self):
        path = self.root / "grain source with metadata.mkv"
        if not path.exists():
            # Large flat areas allow native noise modeling; the luminance jump
            # at frame 24 also supplies two visibly different scenes.
            self.run_command(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                              "nullsrc=s=320x192:r=24:d=2,geq=lum='96+32*X/W+80*gte(N,24)':cb=128:cr=128,noise=alls=18:allf=t+u:all_seed=1234",
                              "-i", str(self.source), "-map", "0:v", "-map", "1:a", "-map", "1:s", "-map", "1:t",
                              "-map_metadata", "1", "-map_chapters", "1", "-c", "copy", "-c:v", "ffv1", "-y", str(path)])
        return path

    def assert_grain_decode(self, output, count=48, active=True, bit_depth=10):
        info = helper_grain.grain_signaling(output, shutil.which("ffmpeg"), frames=count)
        self.assertEqual(info["sequence_headers"], info["enabled_sequence_headers"])
        if active:
            self.assertGreater(info["active_frame_headers"], 0)
        digests = []
        for grain in (0, 1):
            result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-c:v", "libdav1d", "-filmgrain", str(grain),
                                     "-i", str(output), "-map", "0:v:0", "-pix_fmt", "yuv420p10le" if bit_depth == 10 else "yuv420p",
                                     "-f", "rawvideo", "-"], capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            expected_bytes = count * 320 * 192 * 3 // 2 * (2 if bit_depth == 10 else 1)
            self.assertEqual(len(result.stdout), expected_bytes)
            digests.append(hashlib.sha256(result.stdout).hexdigest())
        if active:
            self.assertNotEqual(*digests)
        return info

    def test_26_grain_matrix_both_encoders_modes_denoisers_and_depths(self):
        for encoder in ("svt-av1", "libaom"):
            for mode in ("crf", "vbr"):
                for denoise in (0, 1):
                    for depth in (8, 10):
                        with self.subTest(encoder=encoder, mode=mode, denoise=denoise, depth=depth):
                            output = self.encode(f"grain-{encoder}-{mode}-{denoise}-{depth}", encoder=encoder, mode=mode,
                                                 source=self.grain_source(), audio="copy", extra=("--speed", "6", "--film-grain", "8",
                                                 "--film-grain-denoise", str(denoise), "--pix-format", "yuv420p" if depth == 8 else "yuv420p10le"))
                            self.assert_grain_decode(output, bit_depth=depth)
                            self.assert_video_packets(output)
                            metadata = helper_media.probe(output, shutil.which("ffprobe"))
                            self.assertEqual(len(metadata["chapters"]), 2)
                            helper_media.verify_attachments(self.info, metadata)
                            self.assertEqual(len(helper_media.streams(metadata, "subtitle")), 1)

    def test_27_grain_clean_and_short_unmodellable_sources(self):
        clean = self.root / "grain clean.mkv"
        short = self.root / "grain short.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=320x192:r=24:d=2", "-c:v", "ffv1", "-y", str(clean)])
        self.run_command(["ffmpeg", "-v", "error", "-i", str(clean), "-frames:v", "4", "-c:v", "ffv1", "-y", str(short)])
        for encoder in ("svt-av1", "libaom"):
            for source, count in ((clean, 48), (short, 4), (self.silent, 48)):
                with self.subTest(encoder=encoder, source=source):
                    output = self.encode(f"grain-clean-{encoder}-{source.stem}", source=source, encoder=encoder, audio="copy",
                                         extra=("--speed", "6", "--film-grain", "8"))
                    info = self.assert_grain_decode(output, count=count, active=False)
                    if source == clean:
                        self.assertEqual(info["active_frame_headers"], 0)

    def test_28_grain_multichunk_selection_containers_and_recovery(self):
        original = helper_encoders.build_command
        def force_chunks(*args):
            return original(*args) + ["--split-method", "none", "--force-keyframes", "2,4,24"]
        for encoder in ("svt-av1", "libaom"):
            for concat in ("auto", "ffmpeg"):
                name = f"grain-chunks-{encoder}-{concat}"
                args = ["-i", str(self.grain_source()), "-o", str(self.root / (name + ".mkv")), "--encoder", encoder,
                        "--speed", "6", "--mode", "vbr", "--video-bitrate", "400", "--workers", "2", "--threads", "2",
                        "--film-grain", "8", "--film-grain-denoise", "1", "--audio", "opus", "--audio-tracks", "2,0",
                        "--concat", concat, "--keep-temp"]
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch.object(helper_workflows, "build_command", side_effect=force_chunks), redirect_stdout(stdout), redirect_stderr(stderr):
                    status = helper_cli.main(args)
                self.assertEqual(status, 0, stderr.getvalue() + stdout.getvalue())
                output = self.root / (name + ".mkv")
                work = next(self.root.glob("." + name + ".encode-*"))
                chunks = json.loads((work / "av1an" / "chunks.json").read_text())
                self.assertGreaterEqual(len(chunks), 3)
                for chunk in sorted((work / "av1an" / "encode").glob("*.ivf")):
                    self.assertGreater(helper_grain.grain_signaling(chunk, shutil.which("ffmpeg"))["enabled_sequence_headers"], 0)
                self.assert_grain_decode(output)
                audio = helper_media.streams(helper_media.probe(output, shutil.which("ffprobe")), "audio")
                self.assertEqual([track["channels"] for track in audio], [6, 1])
                # Repair intentionally dropped auxiliaries from a grain encode.
                retained = self.root / (name + "-retained")
                retained.mkdir()
                shutil.copy2(work / "selected-input.mkv", retained / "selected-input.mkv")
                self.run_command(["ffmpeg", "-v", "error", "-i", str(output), "-map", "0:v", "-map", "0:a",
                                  "-map_chapters", "-1", "-c", "copy", "-y", str(retained / "encoded.mkv")])
                before = self.file_hashes(retained)
                recovered = self.root / (name + "-recovered.mkv")
                packets = self.packet_hashes(retained / "encoded.mkv")
                with patch.object(helper_workflows, "run_av1an", side_effect=AssertionError("Recovery encoded")), redirect_stdout(io.StringIO()):
                    self.assertEqual(helper_cli.main(["-i", str(retained / "selected-input.mkv"), "-o", str(recovered),
                                                  "--recover-workdir", str(retained), "--audio", "opus"]), 0)
                self.assertEqual(self.file_hashes(retained), before)
                self.assertEqual(self.packet_hashes(recovered), packets)
                self.assert_grain_decode(recovered)
        # WebM/MP4 need compatible auxiliary tracks, unlike the MKV fixture.
        simple = self.root / "grain simple.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-i", str(self.grain_source()), "-map", "0:v", "-map", "0:a:1",
                          "-map_chapters", "-1", "-c", "copy", "-y", str(simple)])
        for extension in (".webm", ".mp4"):
            output = self.encode("grain-container" + extension, source=simple, extension=extension,
                                 extra=("--speed", "6", "--film-grain", "8"))
            self.assert_grain_decode(output)

    def test_29_grain_resume_reuses_chunks_without_preflight_or_encoders(self):
        output = self.encode("grain-resume-base", source=self.grain_source(), audio="copy",
                             extra=("--speed", "6", "--film-grain", "8", "--audio-tracks", "1"))
        work = next(self.root.glob(".grain-resume-base.encode-*"))
        source = work / "selected-input.mkv"
        before = self.file_hashes(work / "av1an" / "encode")
        resumed = self.root / "grain-resumed.mkv"
        args = ["-i", str(source), "-o", str(resumed), "--resume-workdir", str(work), "--speed", "6", "--crf", "35",
                "--film-grain", "8", "--workers", "1"]
        shim_dir = self.root / "grain-resume-encoder-shim"
        shim_dir.mkdir()
        shim = shim_dir / "SvtAv1EncApp"
        real = shutil.which("SvtAv1EncApp")
        shim.write_text(f'''#!{sys.executable}
import os, sys
if "--help" in sys.argv or "--version" in sys.argv:
    os.execv({real!r}, ["SvtAv1EncApp", *sys.argv[1:]])
print("Grain resume incorrectly invoked an encoder", file=sys.stderr)
sys.exit(99)
''')
        shim.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(shim_dir) + os.pathsep + os.environ["PATH"]}), \
             patch.object(helper_workflows, "grain_preflight", side_effect=AssertionError("Resume preflight encoded")), redirect_stdout(io.StringIO()):
            self.assertEqual(helper_cli.main(args), 0)
        self.assertEqual(self.file_hashes(work / "av1an" / "encode"), before)
        self.assertEqual(self.packet_hashes(resumed), self.packet_hashes(output))
        self.assert_grain_decode(resumed)
        wrong = self.run_command([sys.executable, str(self.script), *args, "-o", str(self.root / "grain-wrong-resume.mkv"),
                                  "--film-grain-denoise", "1"], expected=1)
        self.assertIn("Resume video settings differ", wrong.stderr)

    def test_30_grain_directory_cache_and_dry_run(self):
        source = self.root / "grain directory"
        source.mkdir()
        for name in ("first.mkv", "second.mkv"):
            shutil.copy2(self.grain_source(), source / name)
        before = self.file_hashes(source)
        output = self.root / "grain batch output"
        args = [sys.executable, str(self.script), "--input-dir", str(source), "--output-dir", str(output), "--speed", "6",
                "--crf", "35", "--film-grain", "8", "--workers", "1", "--audio-tracks", "1"]
        dry = self.run_command(args + ["--dry-run"])
        self.assertIn("native grain capability preflight", dry.stdout)
        self.assertFalse(output.exists())
        self.assertEqual(self.file_hashes(source), before)
        result = self.run_command(args)
        self.assertIn("2 succeeded, 0 failed", result.stdout)
        self.assertEqual(result.stdout.count("Checking native film grain encoding"), 1)
        self.assertIn("reuse successful capability check", result.stdout)
        self.assertEqual(self.file_hashes(source), before)
        for name in ("first.av1.mkv", "second.av1.mkv"):
            self.assert_grain_decode(output / name)

    def test_31_grain_unavailable_or_ignored_native_controls_protect_output(self):
        for encoder in ("svt-av1", "libaom"):
            binary = "SvtAv1EncApp" if encoder == "svt-av1" else "aomenc"
            for ignored in ((False, True) if encoder == "svt-av1" else (False,)):
                with self.subTest(encoder=encoder, ignored=ignored):
                    shim_dir = self.root / f"grain-unavailable-{encoder}-{ignored}"
                    shim_dir.mkdir()
                    shim = shim_dir / binary
                    real = shutil.which(binary)
                    shim.write_text(f'''#!{sys.executable}
import os, sys
args = sys.argv[1:]
if "--help" in args or "--version" in args:
    os.execv({real!r}, [{binary!r}, *args])
if {ignored!r}:
    for flag in ("--film-grain", "--film-grain-denoise"):
        if flag in args:
            index = args.index(flag)
            del args[index:index + 2]
    os.execv({real!r}, [{binary!r}, *args])
print("Grain control not compiled into this build", file=sys.stderr)
sys.exit(99)
''')
                    shim.chmod(0o755)
                    protected = self.root / f"grain-protected-{encoder}-{ignored}.mkv"
                    protected.write_bytes(b"Keep previous output")
                    env = os.environ.copy()
                    env["PATH"] = str(shim_dir) + os.pathsep + env["PATH"]
                    result = subprocess.run([sys.executable, str(self.script), "-i", str(self.grain_source()), "-o", str(protected),
                                             "--encoder", encoder, "--speed", "6", "--crf", "35", "--film-grain", "8", "--overwrite"],
                                            env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("Film grain preflight failed before video encoding", result.stderr)
                    self.assertNotIn("Scene detection", result.stdout + result.stderr)
                    self.assertEqual(protected.read_bytes(), b"Keep previous output")

    def test_32_grain_bounds_and_missing_final_signaling_protect_output(self):
        for encoder in ("svt-av1", "libaom"):
            for level in (1, 50):
                with self.subTest(encoder=encoder, level=level):
                    output = self.encode(f"grain-boundary-{encoder}-{level}", encoder=encoder, source=self.grain_source(), audio="copy",
                                         extra=("--speed", "6", "--film-grain", str(level)))
                    self.assert_grain_decode(output, active=False)
        baseline = self.encode("grain-off-valid", source=self.grain_source(), audio="copy")
        protected = self.root / "grain-missing-final.mkv"
        protected.write_bytes(b"Existing output must survive verification failure")
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(helper_workflows, "finalize_metadata", return_value=baseline), redirect_stdout(stdout), redirect_stderr(stderr):
            status = helper_cli.main(["-i", str(self.grain_source()), "-o", str(protected), "--speed", "6", "--crf", "35",
                                  "--film-grain", "8", "--overwrite"])
        self.assertEqual(status, 1)
        self.assertIn("lacks requested film grain signaling", stderr.getvalue())
        self.assertEqual(protected.read_bytes(), b"Existing output must survive verification failure")

    def test_33_audio_preflight_does_not_scan_late_matroska_subtitles(self):
        early = self.root / "early-preflight.srt"
        late = self.root / "late-preflight.srt"
        early.write_text("1\n00:00:00,100 --> 00:00:00,200\nEarly subtitle\n")
        late.write_text("1\n00:00:25,000 --> 00:00:27,000\nLate subtitle\n")
        source = self.root / "sparse-subtitles.mkv"
        self.run_command(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                          "testsrc2=size=640x360:rate=24:duration=30", "-f", "lavfi", "-i",
                          "anullsrc=r=48000:cl=5.1(side):d=30", "-i", str(early), "-i", str(late),
                          "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2:s", "-map", "3:s",
                          "-c:v", "ffv1", "-c:a", "flac", "-c:s", "ass", "-attach", str(self.root / "notes.txt"),
                          "-metadata:s:t:0", "mimetype=text/plain", "-metadata:s:a:0", "language=jpn",
                          "-metadata:s:a:1", "language=eng", "-metadata:s:a:1", "title=Selected soundtrack",
                          "-disposition:a:0", "default", "-disposition:a:1", "0", str(source)])
        info = helper_media.probe(source, shutil.which("ffprobe"))
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        tools = {name: shutil.which(name) for name in ("ffmpeg", "ffprobe", "mkvmerge") if shutil.which(name)}
        real_stream = helper_processes.stream_process
        real_probe = helper_media.probe
        def debug_stream(command, *args, **kwargs):
            # FFmpeg's I/O counter measures the real scan; verbosity changes no mapping or timing.
            command = list(command)
            command[command.index("-v") + 1] = "debug"
            return real_stream(command, *args, **kwargs)
        for audio in ("copy", "opus"):
            with self.subTest(audio=audio):
                work = self.root / ("sparse-preflight-" + audio)
                work.mkdir()
                output = self.root / ("sparse-preflight-" + audio + ".mkv")
                arguments = ["-i", str(source), "-o", str(output), "--crf", "35", "--audio", audio,
                             "--audio-tracks", "1", "--opus-remap-surround"]
                if audio == "copy":
                    arguments.remove("--opus-remap-surround")
                config = helper_legacy.get_config(helper_legacy.make_parser().parse_args(arguments))
                sampled = []
                def inspect_sample(path, ffprobe, **kwargs):
                    result = real_probe(path, ffprobe, **kwargs)
                    sampled.append(result)
                    return result
                with patch.object(helper_media, "stream_process", side_effect=debug_stream), \
                     patch.object(helper_media, "probe", side_effect=inspect_sample), redirect_stdout(io.StringIO()):
                    helper_media.audio_preflight(config, info, tools, work)
                self.assertEqual(len(sampled), 1)
                helper_media.verify_audio(info, sampled[0], config)
                self.assertFalse(helper_media.streams(sampled[0], "attachment"))
                self.assertFalse(helper_media.streams(sampled[0], "subtitle"))
                audio_stream = helper_media.streams(sampled[0], "audio")[0]
                self.assertEqual(audio_stream["tags"]["language"], "eng")
                self.assertGreater(int(audio_stream["duration_ts"]) if "duration_ts" in audio_stream else
                                   helper_media.duration(sampled[0]), 0)
                log = (work / "audio-preflight.log").read_text()
                bytes_read = [int(value) for value in re.findall(r"Statistics: (\d+) bytes read", log)]
                self.assertEqual(len(bytes_read), 1, log[-2000:])
                self.assertLess(bytes_read[0], source.stat().st_size / 2)
                self.assertIn("preflight status: complete", log)
                self.assertFalse(output.exists())
                self.assertFalse(list(work.glob("audio-check.*")))
                self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)

    def test_35_aspect_remux_containers_preserves_packets_and_decoded_timing(self):
        tools = {name: shutil.which(name) for name in ("ffmpeg", "ffprobe")}
        for expected_sar, wrong_sar in (("160:177", "1/1"), ("1:1", "160/177")):
            source = self.root / ("aspect-source-" + expected_sar.replace(":", "-") + ".mkv")
            self.run_command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=708x480:rate=24:duration=0.25",
                              "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=0.25", "-vf", "setsar=" + expected_sar.replace(":", "/") + ":max=100000",
                              "-c:v", "ffv1", "-c:a", "libopus", "-disposition:a:0", "default", str(source)])
            source_info = helper_media.probe(source, tools["ffprobe"])
            source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            for extension in ("mkv", "mp4", "webm"):
                with self.subTest(sar=expected_sar, extension=extension):
                    work = self.root / ("aspect-" + expected_sar.replace(":", "-") + "-" + extension)
                    work.mkdir()
                    staged = work / ("encoded." + extension)
                    self.run_command(["ffmpeg", "-v", "error", "-i", str(source), "-map", "0", "-vf", "setsar=" + wrong_sar + ":max=100000",
                                      "-c:v", "libaom-av1", "-cpu-used", "8", "-crf", "45", "-threads", "2", "-c:a", "copy", str(staged)])
                    config = helper_legacy.get_config(helper_legacy.make_parser().parse_args(
                        ["-i", str(source), "-o", str(work / ("output." + extension)), "--crf", "35"]))
                    def packets(path):
                        result = self.run_command(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
                                                   "-show_data_hash", "sha256", "-show_entries", "packet=data_hash", "-of", "json", str(path)])
                        return json.loads(result.stdout)["packets"]
                    def frames(path):
                        result = self.run_command(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames",
                                                   "-show_entries", "frame=best_effort_timestamp_time,pkt_duration_time", "-of", "json", str(path)])
                        return json.loads(result.stdout)["frames"]
                    original_packets, original_frames = packets(staged), frames(staged)
                    staged_hash = hashlib.sha256(staged.read_bytes()).hexdigest()
                    repaired = helper_media.finalize_metadata(staged, config, source_info, tools)
                    self.assertNotEqual(repaired, staged)
                    result = helper_media.probe(repaired, tools["ffprobe"])
                    self.assertEqual(result["streams"][0]["sample_aspect_ratio"], expected_sar)
                    helper_media.verify_output(source_info, result, config)
                    self.assertEqual(packets(repaired), original_packets)
                    self.assertEqual(frames(repaired), original_frames)
                    self.assertEqual(len(original_frames), 6)
                    self.assertEqual(hashlib.sha256(staged.read_bytes()).hexdigest(), staged_hash)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)

    def test_36_anamorphic_encode_selection_resume_recovery_with_and_without_vmaf(self):
        source = self.root / "anamorphic-original.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-i", str(self.source), "-map", "0", "-c", "copy", "-c:v", "ffv1",
                          "-vf", "scale=708:480,setsar=160/177:max=100000", str(source)])
        original_info = helper_media.probe(source, shutil.which("ffprobe"))
        self.assertEqual(original_info["streams"][0]["sample_aspect_ratio"], "160:177")
        original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        for analyze in (False, True):
            with self.subTest(vmaf=analyze):
                name = "anamorphic-vmaf" if analyze else "anamorphic-no-vmaf"
                extra = ("--audio-tracks", "2", "--concat", "ffmpeg", "--chunk-method", "hybrid")
                if analyze:
                    extra += ("--vmaf", "--vmaf-threads", "2")
                output = self.encode(name, source=source, extra=extra)
                work = next(self.root.glob(f".{name}.encode-*"))
                config = helper_legacy.get_config(helper_legacy.make_parser().parse_args(
                    ["-i", str(source), "-o", str(output), "--crf", "35", "--audio", "opus", "--audio-tracks", "2", "--overwrite"]))
                helper_media.verify_output(original_info, helper_media.probe(output, shutil.which("ffprobe")), config)
                if analyze:
                    summary = json.loads(output.with_name(output.stem + ".vmaf.summary.json").read_text())
                    self.assertEqual(summary["aspect_compatibility"]["status"], "compatible")
                # Simulate a retained assembly that lost SAR; manifests continue
                # to identify the original and selected source files exactly.
                encoded = work / "encoded.mkv"
                damaged = work / "wrong-aspect.mkv"
                self.run_command(["ffmpeg", "-v", "error", "-i", str(encoded), "-map", "0", "-c", "copy",
                                  "-aspect:v:0", "5:3", str(damaged)])
                damaged.replace(encoded)
                retained_hash = hashlib.sha256(encoded.read_bytes()).hexdigest()
                packet_hashes = self.packet_hashes(encoded)
                chunk_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (work / "av1an" / "encode").iterdir()}
                for operation in ("recover", "resume"):
                    destination = self.root / f"{name}-{operation}.mkv"
                    args = [operation, str(work), "-o", str(destination)]
                    if operation == "resume":
                        args += ["--concat", "ffmpeg", "--vmaf", "--vmaf-threads", "2"]
                    result = self.run_command([sys.executable, str(self.script), *args])
                    self.assertIn("Restoring source SAR", result.stdout)
                    info = helper_media.probe(destination, shutil.which("ffprobe"))
                    helper_media.verify_output(original_info, info, replace(config, output=destination))
                    self.assertEqual(self.packet_hashes(destination), packet_hashes)
                    self.assertEqual(chunk_hashes, {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in chunk_hashes})
                    if operation == "recover":
                        self.assertEqual(hashlib.sha256(encoded.read_bytes()).hexdigest(), retained_hash)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), original_hash)

    def test_34_audio_preflight_still_rejects_subtitle_container_changes(self):
        source = self.root / "ass-subtitles-for-mp4.mkv"
        self.run_command(["ffmpeg", "-v", "error", "-i", str(self.source), "-map", "0:v", "-map", "0:a:0",
                          "-map", "0:s", "-map_chapters", "-1", "-c", "copy", "-c:s", "ass", str(source)])
        info = helper_media.probe(source, shutil.which("ffprobe"))
        output = self.root / "incompatible-ass.mp4"
        config = helper_legacy.get_config(helper_legacy.make_parser().parse_args(
            ["-i", str(source), "-o", str(output), "--crf", "35", "--audio", "opus"]))
        work = self.root / "subtitle-container-preflight"
        work.mkdir()
        tools = {name: shutil.which(name) for name in ("ffmpeg", "ffprobe")}
        with self.assertRaisesRegex(helper_models.EncodeError, "preflight failed before video encoding"):
            helper_media.audio_preflight(config, info, tools, work)
        log = (work / "audio-preflight.log").read_text()
        self.assertIn("ass", log)
        self.assertIn("preflight status: failed", log)
        self.assertFalse(output.exists())

    def test_37_audio_preflight_includes_delayed_audio_packets(self):
        source = self.root / "delayed-dual-audio.mkv"
        self.run_command(["ffmpeg", "-nostdin", "-v", "error", "-i", str(self.simple),
                          "-itsoffset", "0.5", "-f", "lavfi", "-i",
                          "anullsrc=channel_layout=stereo:sample_rate=48000:duration=1.5",
                          "-map", "0:v", "-map", "1:a", "-map", "0:a", "-t", "2",
                          "-c:v", "copy", "-c:a:0", "eac3", "-c:a:1", "libopus",
                          "-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=English E-AC-3 2.0",
                          "-metadata:s:a:1", "language=jpn", "-metadata:s:a:1", "title=Japanese Opus 2.0",
                          "-disposition:a:0", "default", "-disposition:a:1", "0", str(source)])
        tools = {name: shutil.which(name) for name in ("ffmpeg", "ffprobe", "mkvmerge") if shutil.which(name)}
        info = helper_media.probe(source, tools["ffprobe"])
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        self.assertGreater(float(helper_media.streams(info, "audio")[0]["start_time"]), 0.25)
        real_probe = helper_media.probe
        for audio in ("copy", "opus"):
            for selection in ("all", "1,0", "1"):
                with self.subTest(audio=audio, selection=selection):
                    work = self.root / ("delayed-preflight-" + audio + "-" + selection)
                    work.mkdir()
                    config = helper_legacy.get_config(helper_legacy.make_parser().parse_args(
                        ["-i", str(source), "-o", str(work / "output.mkv"), "--crf", "35",
                         "--audio", audio, "--audio-tracks", selection]))
                    sampled = []
                    def inspect_sample(path, ffprobe, **kwargs):
                        result = real_probe(path, ffprobe, **kwargs)
                        sampled.append(result)
                        return result
                    with patch.object(helper_media, "probe", side_effect=inspect_sample), redirect_stdout(io.StringIO()):
                        helper_media.audio_preflight(config, info, tools, work)
                    self.assertEqual(len(sampled), 1)
                    helper_media.verify_audio(info, sampled[0], config)
                    for track in helper_media.streams(sampled[0], "audio"):
                        self.assertGreater(int(track["nb_read_packets"]), 0)
                        self.assertEqual(track["channel_layout"], "stereo")
                    self.assertIn("preflight status: complete", (work / "audio-preflight.log").read_text())
                    self.assertFalse(config.output.exists())
                    self.assertFalse(list(work.glob("audio-check.*")))
        output = self.encode("delayed-audio-encode", source=source, audio="copy",
                             extra=("--concat", "ffmpeg", "--chunk-method", "hybrid"))
        output_info = helper_media.probe(output, tools["ffprobe"])
        helper_media.verify_output(info, output_info, replace(config, audio="copy", audio_tracks=None, output=output))
        for index in range(2):
            def packets(path):
                result = self.run_command([tools["ffprobe"], "-v", "error", "-select_streams", f"a:{index}",
                                           "-show_packets", "-show_data_hash", "sha256", "-show_entries",
                                           "packet=pts_time,data_hash", "-of", "json", str(path)])
                return json.loads(result.stdout)["packets"]
            before, after = packets(source), packets(output)
            self.assertEqual([p["data_hash"] for p in before], [p["data_hash"] for p in after])
            for original, encoded in zip(before, after):
                self.assertAlmostEqual(float(original["pts_time"]), float(encoded["pts_time"]), delta=0.002)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)


if __name__ == "__main__":
    unittest.main(verbosity=2)
