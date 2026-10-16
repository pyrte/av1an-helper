"""Encoders unit regressions."""
from __future__ import annotations
from av1an_helper_core.models import replace_config as replace
from decimal import Decimal
import shutil
from unittest.mock import patch
from av1an_helper_core import encoders as helper_encoders
from av1an_helper_core import legacy as helper_legacy
from av1an_helper_core import models as helper_models
from av1an_helper_core import tools as helper_tools
from tests.support.helper_unit import HelperUnitCase as _HelperUnitCase


class EncodersTests(_HelperUnitCase):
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

    def test_explicit_concat_overrides_installed_mkvmerge(self):
        config = self.config("--crf", "30", "--concat", "ffmpeg")
        tools = {"av1an": "av1an", "ffmpeg": "ffmpeg", "mkvmerge": "mkvmerge"}
        command = helper_encoders.build_command(config, self.audio_info(), tools, self.root)
        self.assertEqual(command[command.index("--concat") + 1], "ffmpeg")
        with self.assertRaisesRegex(helper_models.EncodeError, "requires .mkv"):
            self.config("--crf", "30", "--concat", "mkvmerge", "-o", str(self.root / "output.mp4"))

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
