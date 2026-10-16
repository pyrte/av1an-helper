"""Encode integration regressions."""
from __future__ import annotations
import shutil
import struct
import subprocess
import sys
from av1an_helper_core import media as helper_media
from tests.support.helper_integration import HelperIntegrationCase as _HelperIntegrationCase


class EncodeIntegration(_HelperIntegrationCase):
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

    def test_21_explicit_ffmpeg_concat(self):
        output = self.encode("explicit-ffmpeg-concat", extra=("--concat", "ffmpeg"))
        self.assert_video_packets(output)
