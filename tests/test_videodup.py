import io
import json
import pathlib
import shlex
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import imagehash
from click.testing import CliRunner

import videodup


def video(path, duration=10.0, width=640, height=360, fps=30.0):
    return {
        "path": str(path),
        "duration": duration,
        "width": width,
        "height": height,
        "fps": fps,
        "video_bitrate": 1_000_000,
        "video_bitrate_estimated": False,
        "file_size": 1_000_000,
        "video_stream_index": 0,
        "video_stream_ordinal": 0
    }


class VideoDupTests(unittest.TestCase):

    def test_hash_distance_uses_matching_positions_only(self):
        zero = imagehash.hex_to_hash("0" * 16)
        ones = imagehash.hex_to_hash("f" * 16)

        distance = videodup.average_hash_distance(
            [zero, None, zero, zero, None],
            [zero, ones, zero, zero, ones]
        )

        self.assertEqual(distance, 0)

    def test_hash_distance_requires_enough_comparable_frames(self):
        zero = imagehash.hex_to_hash("0" * 16)

        distance = videodup.average_hash_distance(
            [zero, None, zero, None, None],
            [zero, zero, zero, zero, zero]
        )

        self.assertIsNone(distance)

    def test_duration_candidates_include_boundary_and_transcoded_sizes(self):
        first = video("first.mp4", duration=10.49, width=640, fps=24)
        second = video("second.mp4", duration=10.51, width=1280, fps=30)
        third = video("third.mp4", duration=12.0)

        pairs = list(videodup.candidate_pairs(
            [first, second, third],
            max_duration_diff=1.0
        ))

        self.assertEqual([(a["path"], b["path"]) for a, b in pairs], [
            ("first.mp4", "second.mp4")
        ])

    def test_connected_group_does_not_make_transitive_removal_candidate(self):
        first = video("a.mp4")
        second = video("b.mp4")
        third = video("c.mp4")
        pairs = [
            {"a": first, "b": second},
            {"a": second, "b": third}
        ]

        groups = videodup.duplicate_groups(
            [first, second, third],
            pairs
        )

        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 3)
        self.assertEqual(
            videodup.paths_matched_to(first, groups[0], pairs),
            {"b.mp4"}
        )

    def test_remove_script_quotes_paths_and_refuses_overwrite(self):
        path = "/tmp/video's ; name.mp4"
        script = videodup.render_remove_script([path])
        command = script.splitlines()[3]

        self.assertEqual(shlex.split(command), ["rm", "-i", "--", path])

        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "existing.sh"
            target.write_text("keep this", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                videodup.write_remove_script(target, [path])
            self.assertEqual(target.read_text(encoding="utf-8"), "keep this")

    def test_ffprobe_ignores_attached_picture_and_uses_average_rate(self):
        payload = {
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "width": 600,
                    "height": 600,
                    "disposition": {"attached_pic": 1}
                },
                {
                    "index": 1,
                    "codec_type": "video",
                    "width": 1920,
                    "height": 1080,
                    "avg_frame_rate": "24000/1001",
                    "r_frame_rate": "24/1",
                    "disposition": {"attached_pic": 0}
                }
            ],
            "format": {"duration": "2.0", "size": "1234"}
        }
        result = subprocess.CompletedProcess(
            args=["ffprobe"],
            returncode=0,
            stdout=json.dumps(payload),
            stderr=""
        )

        with patch("videodup.run", return_value=result):
            info = videodup.ffprobe(pathlib.Path("movie.mp4"))

        self.assertEqual(info["video_stream_index"], 1)
        self.assertEqual(info["video_stream_ordinal"], 0)
        self.assertEqual(info["width"], 1920)
        self.assertAlmostEqual(info["fps"], 23.976, places=3)

    def test_frame_extraction_maps_video_ordinal_when_video_is_not_stream_zero(self):
        info = video("audio-first.wmv")
        info["video_stream_index"] = 1
        result = subprocess.CompletedProcess(
            args=["ffmpeg"],
            returncode=1,
            stdout="",
            stderr="test extraction failure"
        )

        with patch("videodup.run", return_value=result) as run, patch(
            "videodup.click.echo"
        ):
            videodup.compute_video_hashes(info)

        command = run.call_args.args[0]
        map_selectors = [
            command[index + 1]
            for index, value in enumerate(command[:-1])
            if value == "-map"
        ]
        self.assertEqual(
            map_selectors,
            [f"{index}:V:0" for index in range(len(videodup.FRAME_POSITIONS))]
        )

    def test_ffprobe_uses_video_stream_duration_over_container_duration(self):
        payload = {
            "streams": [{
                "index": 1,
                "codec_type": "video",
                "width": 64,
                "height": 64,
                "duration": "1.8"
            }],
            "format": {"duration": "2.092", "size": "1234"}
        }
        result = subprocess.CompletedProcess(
            args=["ffprobe"],
            returncode=0,
            stdout=json.dumps(payload),
            stderr=""
        )

        with patch("videodup.run", return_value=result):
            info = videodup.ffprobe(pathlib.Path("audio-first.wmv"))

        self.assertEqual(info["duration"], 1.8)

    def test_ffprobe_estimates_missing_video_bitrate_from_container_and_audio(self):
        payload = {
            "streams": [
                {
                    "index": 0,
                    "codec_type": "audio",
                    "bit_rate": "128000"
                },
                {
                    "index": 1,
                    "codec_type": "video",
                    "width": 640,
                    "height": 360,
                    "duration": "2.0"
                }
            ],
            "format": {
                "duration": "2.0",
                "size": "100000",
                "bit_rate": "528000"
            }
        }
        result = subprocess.CompletedProcess(
            args=["ffprobe"],
            returncode=0,
            stdout=json.dumps(payload),
            stderr=""
        )

        with patch("videodup.run", return_value=result):
            info = videodup.ffprobe(pathlib.Path("sample.wmv"))

        self.assertEqual(info["video_bitrate"], 400000)
        self.assertTrue(info["video_bitrate_estimated"])

    def test_ffprobe_falls_back_to_average_file_bitrate(self):
        payload = {
            "streams": [{
                "index": 0,
                "codec_type": "video",
                "width": 640,
                "height": 360,
                "duration": "2.0"
            }],
            "format": {"duration": "2.0", "size": "250000"}
        }
        result = subprocess.CompletedProcess(
            args=["ffprobe"],
            returncode=0,
            stdout=json.dumps(payload),
            stderr=""
        )

        with patch("videodup.run", return_value=result):
            info = videodup.ffprobe(pathlib.Path("sample.wmv"))

        self.assertEqual(info["video_bitrate"], 1_000_000)
        self.assertTrue(info["video_bitrate_estimated"])

    def test_click_cli_help_and_existing_output_validation(self):
        runner = CliRunner()
        self.assertEqual(runner.invoke(videodup.main, ["--help"]).exit_code, 0)

        with tempfile.TemporaryDirectory() as directory:
            output = pathlib.Path(directory) / "existing.sh"
            output.write_text("", encoding="utf-8")
            result = runner.invoke(
                videodup.main,
                [directory, "--remove-script", str(output)]
            )

        self.assertEqual(result.exit_code, 2)
        self.assertIn("already exists", result.output)

    def test_click_cli_rejects_non_finite_thresholds(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as directory:
            with patch("videodup.collect_videos", return_value=[]), patch(
                "videodup.shutil.which",
                return_value="/usr/bin/ffmpeg"
            ):
                for option in (
                    "--max-duration-diff",
                    "--phash-distance-threshold"
                ):
                    with self.subTest(option=option):
                        result = runner.invoke(
                            videodup.main,
                            [directory, option, "nan"]
                        )
                        self.assertEqual(result.exit_code, 2)
                        self.assertIn("finite number", result.output)

    def test_cli_does_not_create_removal_script_by_default(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as directory:
            with patch("videodup.collect_videos", return_value=[]), patch(
                "videodup.shutil.which",
                return_value="/usr/bin/ffmpeg"
            ), patch("videodup.write_remove_script") as write_script:
                result = runner.invoke(videodup.main, [directory])

            self.assertEqual(result.exit_code, 0, result.output)
            write_script.assert_not_called()

    def test_duplicate_report_uses_group_and_pair_summary_format(self):
        first = video("/videos/a.mp4")
        first["file_size"] = 2 * 1024 * 1024
        second = video(
            "/videos/b.mp4",
            width=1280,
            height=720
        )
        second["file_size"] = 3 * 1024 * 1024
        hashes = [imagehash.hex_to_hash("0" * 16)] * len(
            videodup.FRAME_POSITIONS
        )
        runner = CliRunner()

        with tempfile.TemporaryDirectory() as directory:
            with patch("videodup.collect_videos", return_value=[first, second]), \
                    patch("videodup.compute_video_hashes", return_value=hashes), \
                    patch("videodup.shutil.which", return_value="/usr/bin/ffmpeg"):
                result = runner.invoke(videodup.main, [directory])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Building fingerprints...", result.output)
        self.assertIn("POTENTIAL CONTENT DUPLICATES", result.output)
        self.assertIn("GROUP 1 (2 files)", result.output)
        self.assertIn("Similarity: 100.00%", result.output)
        self.assertIn("A: /videos/a.mp4", result.output)
        self.assertIn("B: /videos/b.mp4", result.output)
        self.assertIn("Suggested keep: /videos/b.mp4", result.output)
        self.assertIn("Bitrates: 1.00 Mbps vs 1.00 Mbps", result.output)
        self.assertIn("Resolution: 360p vs 720p", result.output)
        self.assertIn("File Size: 2.00 MB vs 3.00 MB", result.output)

    def test_format_resolution_falls_back_to_dimensions_for_nonstandard_height(self):
        self.assertEqual(
            videodup.format_resolution(video("odd-size.mp4", width=700, height=400)),
            "700x400"
        )

    def test_scanning_progress_has_colon_after_label(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "sample.mp4"
            path.touch()
            output = io.StringIO()
            with patch("videodup.ffprobe", return_value=video(path)), \
                    redirect_stdout(output):
                videodup.collect_videos(directory)

        self.assertIn(f"Scanning: {path.resolve()}", output.getvalue())


if __name__ == "__main__":
    unittest.main()
