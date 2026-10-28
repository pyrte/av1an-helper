"""Media unit regressions."""
from __future__ import annotations
from copy import deepcopy
from contextlib import redirect_stdout, redirect_stderr
from av1an_helper_core.models import replace_config as replace
from fractions import Fraction
import io
from unittest.mock import patch
from av1an_helper_core import media as helper_media
from av1an_helper_core import models as helper_models
from av1an_helper_core import workflows as helper_workflows
from tests.support.helper_unit import HelperUnitCase as _HelperUnitCase


class MediaTests(_HelperUnitCase):
    def test_packet_interleave_scan_ignores_subtitles_and_uses_dts(self):
        info = {"streams": [{"index": 0, "codec_type": "video"}, {"index": 1, "codec_type": "audio"},
                            {"index": 2, "codec_type": "subtitle"}]}
        def run(lines):
            def stream(command, work, log, callback, timeout):
                self.assertIn("packet=stream_index,dts_time", command)
                for line in lines:
                    callback(line, None, 0)
            with patch.object(helper_media, "stream_process", side_effect=stream):
                return helper_media.packet_interleave_backstep(self.root / "encoded.mkv", info, "ffprobe", self.root / "log")
        self.assertEqual(run(["1,-0.007,Skip Samples", "0,0", "2,500", "1,0.2", "0,0.1"]), 0.1)
        self.assertAlmostEqual(run(["0,0", "1,0", "1,90", "0,0.04"]), 89.96)
        with self.assertRaisesRegex(helper_models.EncodeError, "missing usable DTS"):
            run(["0,0", "1,N/A"])

    def test_packet_interleave_repair_and_fail_closed(self):
        info = self.audio_info()
        staged = self.root / "encoded.mkv"
        tools = {"ffprobe": "ffprobe", "mkvmerge": "mkvmerge"}
        with patch.object(helper_media, "probe", return_value=info), \
             patch.object(helper_media, "packet_interleave_backstep", return_value=0.2), \
             patch.object(helper_media, "captured") as remux, redirect_stdout(io.StringIO()):
            self.assertEqual(helper_media.finalize_interleaving(staged, tools), staged)
            remux.assert_not_called()
        with patch.object(helper_media, "probe", return_value=info), \
             patch.object(helper_media, "packet_interleave_backstep", side_effect=[90.0, 0.2]), \
             patch.object(helper_media, "captured") as remux, redirect_stdout(io.StringIO()):
            fixed = helper_media.finalize_interleaving(staged, tools)
        self.assertEqual(fixed.name, "interleaved.mkv")
        self.assertEqual(remux.call_args.args[0], ["mkvmerge", "--quiet", "-o", str(fixed), str(staged)])
        with patch.object(helper_media, "probe", return_value=info), \
             patch.object(helper_media, "packet_interleave_backstep", return_value=90), \
             patch.object(helper_media.shutil, "which", return_value=None), redirect_stdout(io.StringIO()), \
             self.assertRaisesRegex(helper_models.EncodeError, "Install mkvmerge"):
            helper_media.finalize_interleaving(staged, {"ffprobe": "ffprobe"})
        with patch.object(helper_media, "probe", return_value=info), \
             patch.object(helper_media, "packet_interleave_backstep", side_effect=[90, 30]), \
             patch.object(helper_media, "captured"), redirect_stdout(io.StringIO()), \
             self.assertRaisesRegex(helper_models.EncodeError, "still has"):
            helper_media.finalize_interleaving(staged, tools)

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

    def test_unsupported_webm_tracks_fail_before_encoding(self):
        config = replace(self.config("--crf", "30"), output=self.root / "output.webm")
        with self.assertRaisesRegex(helper_models.EncodeError, "WebM audio"):
            helper_media.check_input(self.audio_info(), config)

    def test_verification_rejects_duration_drift(self):
        config = self.config("--crf", "30")
        source = self.audio_info()
        encoded = deepcopy(source)
        encoded["streams"][0]["codec_name"] = "av1"
        encoded["format"]["duration"] = "3.000"
        with self.assertRaisesRegex(helper_models.EncodeError, "Duration changed"):
            helper_media.verify_output(source, encoded, config)
