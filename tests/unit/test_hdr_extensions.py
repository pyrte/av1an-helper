"""Tests for the new CLI, HDR metadata plans and fail-closed dynamic HDR."""
from __future__ import annotations
from dataclasses import replace
from pathlib import Path
import json
from unittest.mock import patch
from av1an_helper_core import cli, encoders, hdr, media, planning, preprocessing, retained, tools, vmaf
from av1an_helper_core.models import EncodeError, VmafOptions
from tests.support.helper_unit import HelperUnitCase

class HdrExtensions(HelperUnitCase):
    def new_config(self, *args):
        return planning.plan_request(cli.parse_request([
            "encode", str(self.source), "-o", str(self.root / "out.mkv"), "--crf", "24", *args
        ])).jobs[0]

    def pq_info(self, *sides):
        return {"streams": [{"codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160,
                             "pix_fmt": "yuv420p10le", "color_primaries": "bt2020", "color_transfer": "smpte2084",
                             "color_space": "bt2020nc", "color_range": "tv", "avg_frame_rate": "24/1",
                             "side_data_list": list(sides)}]}

    def hdr_config(self, *args, sides=()):
        config = self.new_config("--encoder", "svt-av1-hdr", *args)
        with patch.object(hdr, "frame_side_data", return_value=[]):
            return hdr.resolve_hdr(config, self.pq_info(*sides), "ffprobe")

    def test_tune_params_and_default_hdr_speed(self):
        config = self.hdr_config("--tune", "6", "--ac-bias", "4.0", "--encoder-param", "tf-strength=1")
        params = encoders.video_params(config)
        self.assertEqual(config.speed, 4)
        for key, value in (("--tune", "6"), ("--ac-bias", "4.0"), ("--tf-strength", "1"),
                           ("--transfer-characteristics", "16"), ("--color-primaries", "9")):
            self.assertEqual(params[params.index(key)+1], value)
        command = encoders.build_command(config, self.pq_info(), {"av1an": "av1an"}, self.root)
        self.assertEqual(command[command.index("--encoder")+1], "svt-av1")

    def test_tune_default_not_forced(self):
        self.assertNotIn("--tune", encoders.video_params(self.new_config()))

    def test_validation_rejects_conflicts_and_bad_values(self):
        for args in (("--encoder-param", "crf=10"), ("--encoder-param", "ac-bias=20"),
                     ("--encoder-param", "ac-bias=2", "--ac-bias", "3"),
                     ("--noise", "4", "--film-grain", "4"), ("--tune", "7"),
                     ("--encoder", "libaom", "--tune", "6"), ("--crop", "319:192:0:0"),
                     ("--temporal-filtering", "on", "--disable-temporal-filtering"),
                     ("--content-light", "99999,1"), ("--extra-split", "-1")):
            with self.subTest(args=args), self.assertRaises(EncodeError):
                self.new_config(*args)

    def test_hdr_auto_probes_static_side_data(self):
        side = {"side_data_type": "Content light level metadata", "max_content": 449, "max_average": 331}
        config = self.hdr_config(sides=(side,))
        self.assertEqual(config.video_options.hdr_mode, "hdr10")
        self.assertEqual(dict(config.video_options.color_params)["content-light"], "449,331")

    def test_mastering_metadata_rational_conversion(self):
        data = {"red_x": "35400/50000", "red_y": "14600/50000", "green_x": "8500/50000", "green_y": "39850/50000",
                "blue_x": "6550/50000", "blue_y": "2300/50000", "white_point_x": "15635/50000",
                "white_point_y": "16450/50000", "max_luminance": "10000000/10000", "min_luminance": "1/10000"}
        self.assertEqual(hdr.mastering_string(data), "G(0.17,0.797)B(0.131,0.046)R(0.708,0.292)WP(0.3127,0.329)L(1000,0.0001)")
        hdr.validate_color_params([("mastering-display", hdr.mastering_string(data))])

    def test_unknown_hdr_does_not_silently_become_sdr(self):
        info = self.pq_info()
        del info["streams"][0]["color_transfer"]
        with patch.object(hdr, "frame_side_data", return_value=[]), self.assertRaisesRegex(EncodeError, "no supported transfer"):
            hdr.resolve_hdr(self.new_config(), info, "ffprobe")

    def test_hdr_requires_compatible_pixel_format(self):
        for args in (("--bit-depth", "8"), ("--hdr", "sdr"), ("--hdr", "hlg")):
            with self.subTest(args=args), self.assertRaises(EncodeError):
                self.hdr_config(*args)

    def test_dynamic_hdr_forces_single_chunk(self):
        record = {"side_data_type": "DOVI configuration record", "dv_profile": 7}
        config = self.hdr_config(sides=(record,))
        self.assertEqual(config.video_options.dolby_vision_rpu, "auto")
        self.assertEqual((config.workers, config.execution.split_method, config.execution.extra_split, config.concat),
                         (1, "none", 0, "mkvmerge"))
        command = encoders.build_command(config, self.pq_info(), {"av1an": "av1an"}, self.root)
        self.assertEqual(command[command.index("--extra-split")+1], "0")
        for opts in (("--workers", "2"), ("--crop", "3840:1608:0:276"), ("--concat", "ffmpeg")):
            with self.subTest(opts=opts), self.assertRaises(EncodeError):
                self.hdr_config(*opts, sides=(record,))

    def test_explicit_hdr10_fallback(self):
        config = self.hdr_config("--hdr", "hdr10", sides=({"side_data_type": "DOVI configuration record", "dv_profile": 7},))
        self.assertIsNone(config.video_options.dolby_vision_rpu)

    def test_hdr_output_verification_fails_if_color_dropped(self):
        config = self.hdr_config()
        info = self.pq_info()
        with patch.object(hdr, "probe", return_value=info), patch.object(hdr, "frame_side_data", return_value=[]):
            hdr.verify_hdr(config, self.source, {"ffprobe": "ffprobe"})
            info["streams"][0]["color_space"] = "bt709"
            with self.assertRaisesRegex(EncodeError, "matrix-coefficients"):
                hdr.verify_hdr(config, self.source, {"ffprobe": "ffprobe"})

    def test_dynamic_chunk_count_verification(self):
        config = self.hdr_config(sides=({"side_data_type": "DOVI configuration record", "dv_profile": 7},))
        (self.root / "chunks.json").write_text("[{},{}]")
        with self.assertRaisesRegex(EncodeError, "more than one chunk"):
            hdr.verify_single_chunk(config, self.root)
        (self.root / "chunks.json").write_text("[{}]")
        hdr.verify_single_chunk(config, self.root)

    def test_crop_and_scene_command_manifest_round_trip(self):
        config = self.hdr_config("--speed", "-1", "--tune", "6", "--crop", "3840:1608:0:276",
                                 "--split-method", "av-scenechange", "--extra-split", "120",
                                 "--scenes", str(self.root / "scenes.json"))
        self.assertEqual(retained.deserialize_config(retained.serialize_config(config)), config)
        command = encoders.build_command(config, self.pq_info(), {"av1an": "av1an"}, self.root)
        self.assertEqual(command[command.index("-f")+1], "-vf crop=3840:1608:0:276")
        self.assertEqual(preprocessing.cropped_video(self.pq_info()["streams"][0], config.video_options.crop)["height"], 1608)

    def test_crop_consensus_preserves_agreed_rectangle(self):
        video = self.pq_info()["streams"][0]
        with patch.object(preprocessing, "captured", return_value="crop=3840:1608:0:276"):
            self.assertEqual(preprocessing.detect_crop(self.source, video, 100, "ffmpeg"), "3840:1608:0:276")

    def test_crop_encloses_zoolander_samples(self):
        video = {"width": 1920, "height": 1080}
        samples = ["1920:816:0:132", "1920:816:0:132", "1920:664:0:284",
                   "1920:816:0:132", "1732:816:188:132"]
        with patch.object(preprocessing, "captured", side_effect=["crop=" + crop for crop in samples]):
            self.assertEqual(preprocessing.detect_crop(self.source, video, 100, "ffmpeg"), "1920:816:0:132")

    def test_crop_encloses_different_left_top_right_bottom_edges(self):
        video = {"width": 1920, "height": 1080}
        samples = ["1600:800:0:160", "1620:820:300:100", "1700:860:100:120"]
        with patch.object(preprocessing, "captured", side_effect=["crop=" + crop for crop in samples + samples[:2]]):
            self.assertEqual(preprocessing.detect_crop(self.source, video, 100, "ffmpeg"), "1920:880:0:100")

    def test_crop_full_frame_sample_prevents_cropping(self):
        video = self.pq_info()["streams"][0]
        with patch.object(preprocessing, "captured", side_effect=["crop=3840:1608:0:276"]*4+["crop=3840:2160:0:0"]):
            self.assertEqual(preprocessing.detect_crop(self.source, video, 100, "ffmpeg"), "3840:2160:0:0")

    def test_crop_rejects_out_of_bounds_sample(self):
        video = {"width": 1920, "height": 1080}
        with patch.object(preprocessing, "captured", side_effect=["crop=1920:816:0:132"]*4+["crop=1920:816:2:132"]):
            with self.assertRaisesRegex(EncodeError, "exceeds source dimensions"):
                preprocessing.detect_crop(self.source, video, 100, "ffmpeg")

    def test_crop_rejects_missing_sample(self):
        with patch.object(preprocessing, "captured", side_effect=["crop=1920:816:0:132"]*4+["no detection"]):
            with self.assertRaisesRegex(EncodeError, "did not produce a rectangle"):
                preprocessing.detect_crop(self.source, {"width": 1920, "height": 1080}, 100, "ffmpeg")

    def test_mixed_audio_tracks_are_output_order_and_serialized(self):
        config = self.new_config("--audio-tracks", "1,0", "--audio-track-mode", "1=opus:192k")
        info = self.audio_info()
        info["streams"].append({**info["streams"][1], "index": 2, "codec_name": "truehd"})
        media.check_input(info, config)
        params = media.audio_params(config, info)
        self.assertEqual(params[params.index("-c:a:0")+1], "copy")
        self.assertEqual(params[params.index("-c:a:1")+1], "libopus")
        self.assertEqual(params[params.index("-b:a:1")+1], "192000")
        self.assertEqual(retained.deserialize_config(retained.serialize_config(config)), config)

    def test_hdr10plus_json_frame_alignment(self):
        payload = self.root / "meta.json"
        payload.write_text(json.dumps({"SceneInfo":[{"SequenceFrameIndex":0},{"SequenceFrameIndex":1}]}))
        config = self.hdr_config("--hdr10plus-json", str(payload))
        work = self.root / "work"
        work.mkdir()
        with patch.object(hdr, "count_frames", return_value=2):
            prepared = hdr.prepare_dynamic(config, {"ffprobe": "ffprobe"}, work)
        self.assertEqual(Path(prepared.video_options.hdr10plus_json).parent, work)
        with patch.object(hdr, "count_frames", return_value=3), self.assertRaisesRegex(EncodeError, "count differs"):
            hdr.prepare_dynamic(config, {"ffprobe": "ffprobe"}, work)

    def test_hdr_model_and_crop_graph(self):
        model = self.root / "hdr-model.json"
        model.write_text("{}")
        options = VmafOptions(model=model, hdr=True, features=("cambi", "psnr", "ssim"), crop="3840:1608:0:276")
        reference = self.pq_info()
        distorted = self.pq_info()
        distorted["streams"][0]["height"] = 1608
        vmaf.check_comparison(reference, distorted, options)
        command = vmaf.vmaf_command(self.source, self.root / "out.mkv", "ffmpeg", 4, options)
        graph = command[command.index("-filter_complex")+1]
        self.assertIn("crop=3840:1608:0:276", graph)
        self.assertIn("model=path=vmaf-model.json", graph)
        self.assertIn("feature=name=cambi|name=psnr|name=float_ssim", graph)
        with self.assertRaises(EncodeError):
            vmaf.check_comparison(reference, distorted)

    def test_hdr_model_required(self):
        with self.assertRaisesRegex(EncodeError, "requires --vmaf-model"):
            self.new_config("--metrics", "vmaf-hdr,cambi")

    def test_capability_gate_for_hdr_fork_and_tune(self):
        config = self.hdr_config("--tune", "6")
        with patch.object(tools.shutil, "which", side_effect=lambda name: "/fixture/" + name), patch.object(tools, "captured", return_value="--preset [0-13] --lp --crf --tune"):
            with self.assertRaisesRegex(EncodeError, "does not advertise HDR fork"):
                tools.dependencies(config, self.pq_info())
        with patch.object(tools.shutil, "which", side_effect=lambda name: "/fixture/" + name), patch.object(tools, "captured", return_value="SVT-AV1-HDR --preset [0-13] --lp --crf --tune"):
            with self.assertRaisesRegex(EncodeError, "lacks requested controls"):
                tools.dependencies(config, self.pq_info())
