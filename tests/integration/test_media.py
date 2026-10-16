"""Media integration regressions."""
from __future__ import annotations
from contextlib import redirect_stdout
from av1an_helper_core.models import replace_config as replace
import hashlib
import io
import json
import re
import shutil
import sys
from unittest.mock import patch
from av1an_helper_core import legacy as helper_legacy
from av1an_helper_core import media as helper_media
from av1an_helper_core import models as helper_models
from av1an_helper_core import processes as helper_processes
from tests.support.helper_integration import HelperIntegrationCase as _HelperIntegrationCase


class MediaIntegration(_HelperIntegrationCase):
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
