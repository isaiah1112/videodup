import io
import json
import pathlib
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import MagicMock, call, patch

import imagehash
from click.testing import CliRunner

import videodup


def video(path, duration=10.0, width=640, height=360, fps=30.0):
    return {
        "path": str(path),
        "duration": duration,
        "width": width,
        "height": height,
        "video_codec": "h264",
        "pixel_format": "yuv420p",
        "audio_stream_count": 0,
        "subtitle_stream_count": 0,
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

    def test_hash_distances_preserve_each_comparable_sample(self):
        zero = imagehash.hex_to_hash("0" * 16)
        ones = imagehash.hex_to_hash("f" * 16)

        self.assertEqual(
            videodup.hash_distances([zero, None, ones], [zero, ones, zero]),
            [0, 64]
        )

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

    def test_candidate_videos_only_includes_files_with_duration_neighbors(self):
        first = video("first.mp4", duration=10)
        second = video("second.mp4", duration=10.5)
        isolated = video("isolated.mp4", duration=20)

        self.assertEqual(
            [item["path"] for item in videodup.candidate_videos(
                [first, second, isolated],
                max_duration_diff=1
            )],
            ["first.mp4", "second.mp4"]
        )

    def test_candidate_video_set_matches_all_duration_pairs(self):
        videos = [
            video("a.mp4", duration=1),
            video("b.mp4", duration=1.9),
            video("c.mp4", duration=2),
            video("d.mp4", duration=2.1),
            video("isolated.mp4", duration=10)
        ]
        expected = {
            candidate["path"]
            for pair in videodup.candidate_pairs(videos, max_duration_diff=1)
            for candidate in pair
        }

        self.assertEqual(
            {item["path"] for item in videodup.candidate_videos(videos, 1)},
            expected
        )

    def test_removal_candidates_include_transitive_group_members(self):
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
            videodup.removal_candidates(groups[0], first),
            ["b.mp4", "c.mp4"]
        )

    def test_remove_duplicate_files_removes_paths_in_stable_order(self):
        with tempfile.TemporaryDirectory() as directory:
            first = pathlib.Path(directory) / "a.mp4"
            second = pathlib.Path(directory) / "b.mp4"
            first.touch()
            second.touch()

            removed = videodup.remove_duplicate_files([str(second), str(first)])

        self.assertEqual(removed, 2)
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())

    def test_remove_duplicate_files_reports_partial_failure(self):
        with patch(
            "videodup.os.remove",
            side_effect=[None, PermissionError("permission denied")]
        ) as remove:
            with self.assertRaises(videodup.click.ClickException) as error:
                videodup.remove_duplicate_files(["a.mp4", "b.mp4"])

        self.assertEqual(remove.call_args_list, [call("a.mp4"), call("b.mp4")])
        self.assertIn("Removed 1 duplicate file(s)", str(error.exception))
        self.assertIn("b.mp4", str(error.exception))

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
                    "codec_name": "h264",
                    "pix_fmt": "yuv420p",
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
        self.assertEqual(info["video_codec"], "h264")
        self.assertEqual(info["pixel_format"], "yuv420p")
        self.assertEqual(info["audio_stream_count"], 0)
        self.assertEqual(info["subtitle_stream_count"], 0)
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
                    "codec_type": "subtitle"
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
        self.assertEqual(info["audio_stream_count"], 1)
        self.assertEqual(info["subtitle_stream_count"], 1)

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

    def test_click_cli_help_and_removal_script_option_is_not_supported(self):
        runner = CliRunner()
        help_result = runner.invoke(videodup.main, ["--help"])
        self.assertEqual(help_result.exit_code, 0)
        self.assertIn("--remove-duplicates", help_result.output)

        with tempfile.TemporaryDirectory() as directory:
            result = runner.invoke(
                videodup.main,
                [directory, "--remove-script", "review-removals.sh"]
            )

        self.assertEqual(result.exit_code, 2)
        self.assertIn("No such option", result.output)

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

    def test_click_cli_limits_worker_count(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as directory:
            result = runner.invoke(videodup.main, [directory, "--workers", "9"])

        self.assertEqual(result.exit_code, 2)
        self.assertIn("8", result.output)

    def test_cli_does_not_remove_duplicate_files_by_default(self):
        runner = CliRunner()
        progress = MagicMock()
        progress.__enter__.return_value = progress
        progress.__exit__.return_value = False
        with tempfile.TemporaryDirectory() as directory:
            with patch("videodup.collect_videos", return_value=[]), patch(
                "videodup.shutil.which",
                return_value="/usr/bin/ffmpeg"
            ), patch("videodup.os.remove") as remove, patch(
                "videodup.click.progressbar",
                return_value=progress
            ) as progressbar:
                result = runner.invoke(videodup.main, [directory])

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("No potential duplicate groups found.", result.output)
            remove.assert_not_called()
            progressbar.assert_called_once_with(
                length=0,
                label="Building fingerprints",
                width=30,
                show_eta=False,
                show_percent=True,
                show_pos=True
            )
            progress.update.assert_not_called()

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
        progress = MagicMock()
        progress.__enter__.return_value = progress
        progress.__exit__.return_value = False

        with tempfile.TemporaryDirectory() as directory:
            with patch("videodup.collect_videos", return_value=[first, second]), \
                    patch(
                        "videodup.compute_video_hashes",
                        return_value=hashes
                    ) as hash_function, \
                    patch("videodup.shutil.which", return_value="/usr/bin/ffmpeg"), \
                    patch(
                        "videodup.click.progressbar",
                        return_value=progress
                    ) as progressbar, \
                    patch("videodup.os.remove") as remove:
                result = runner.invoke(videodup.main, [directory])

        self.assertEqual(result.exit_code, 0, result.output)
        remove.assert_not_called()
        self.assertIn(
            "Use --remove-duplicates to remove them after confirmation.",
            result.output
        )
        self.assertEqual(hash_function.call_count, 2)
        progressbar.assert_called_once_with(
            length=2,
            label="Building fingerprints",
            width=30,
            show_eta=False,
            show_percent=True,
            show_pos=True
        )
        self.assertEqual(progress.update.call_args_list, [call(1), call(1)])
        self.assertIn("POTENTIAL CONTENT DUPLICATES", result.output)
        self.assertIn("GROUP 1 (2 files)", result.output)
        self.assertIn("Group keep candidate: /videos/b.mp4", result.output)
        self.assertIn(
            "Hash agreement (heuristic; not a probability): 100.00% (5/5 samples)",
            result.output
        )
        self.assertIn("Per-sample Hamming distances (sample:distance): 1:0, 2:0, 3:0, 4:0, 5:0", result.output)
        self.assertIn("A: /videos/a.mp4", result.output)
        self.assertIn("B: /videos/b.mp4", result.output)
        self.assertIn("Suggested keep: /videos/b.mp4 (higher pixel count)", result.output)
        self.assertIn("Bitrates: 1.00 Mbps vs 1.00 Mbps", result.output)
        self.assertIn("Resolution: 360p vs 720p", result.output)
        self.assertIn("Video format: h264 / yuv420p vs h264 / yuv420p", result.output)
        self.assertIn("Audio/subtitle tracks: 0/0 vs 0/0", result.output)
        self.assertIn("File Size: 2.00 MB vs 3.00 MB", result.output)

    def test_remove_duplicates_declines_by_default(self):
        first = video("/videos/a.mp4")
        second = video("/videos/b.mp4")
        hashes = [imagehash.hex_to_hash("0" * 16)] * len(
            videodup.FRAME_POSITIONS
        )
        runner = CliRunner()

        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "videodup.collect_videos",
                return_value=[first, second]
            ), patch(
                "videodup.compute_video_hashes",
                return_value=hashes
            ), patch(
                "videodup.shutil.which",
                return_value="/usr/bin/ffmpeg"
            ), patch("videodup.os.remove") as remove:
                result = runner.invoke(
                    videodup.main,
                    [directory, "--workers", "1", "--remove-duplicates"],
                    input="\n"
                )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Files selected for removal:", result.output)
        self.assertIn("Permanently remove these 1 file(s)?", result.output)
        self.assertIn("No files were removed.", result.output)
        remove.assert_not_called()

    def test_remove_duplicates_keeps_only_group_candidate_after_confirmation(self):
        first = video("/videos/a.mp4")
        second = video("/videos/b.mp4")
        third = video("/videos/c.mp4")
        hashes_by_path = {
            first["path"]: [
                imagehash.hex_to_hash("0" * 16)
            ] * len(videodup.FRAME_POSITIONS),
            second["path"]: [
                imagehash.hex_to_hash("0" * 14 + "ff")
            ] * len(videodup.FRAME_POSITIONS),
            third["path"]: [
                imagehash.hex_to_hash("0" * 12 + "ffff")
            ] * len(videodup.FRAME_POSITIONS)
        }
        runner = CliRunner()

        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "videodup.collect_videos",
                return_value=[first, second, third]
            ), patch(
                "videodup.compute_video_hashes",
                side_effect=lambda info, diagnostics: hashes_by_path[info["path"]]
            ), patch(
                "videodup.shutil.which",
                return_value="/usr/bin/ffmpeg"
            ), patch("videodup.os.remove") as remove:
                result = runner.invoke(
                    videodup.main,
                    [
                        directory,
                        "--workers", "1",
                        "--phash-distance-threshold", "8",
                        "--remove-duplicates"
                    ],
                    input="y\n"
                )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("GROUP 1 (3 files)", result.output)
        self.assertIn("Group keep candidate: /videos/a.mp4", result.output)
        self.assertIn("  /videos/b.mp4", result.output)
        self.assertIn("  /videos/c.mp4", result.output)
        self.assertNotIn("  /videos/a.mp4", result.output)
        self.assertEqual(
            remove.call_args_list,
            [call("/videos/b.mp4"), call("/videos/c.mp4")]
        )
        self.assertIn("Removed 2 duplicate file(s).", result.output)

    def test_format_resolution_falls_back_to_dimensions_for_nonstandard_height(self):
        self.assertEqual(
            videodup.format_resolution(video("odd-size.mp4", width=700, height=400)),
            "700x400"
        )

    def test_scanning_progress_is_indeterminate_and_displays_label(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "sample.mp4"
            path.touch()
            output = io.StringIO()
            with patch("videodup.ffprobe", return_value=video(path)), \
                    patch(
                        "videodup.click.progressbar",
                        wraps=videodup.click.progressbar
                    ) as progressbar, \
                    redirect_stdout(output):
                videos = videodup.collect_videos(directory)

        self.assertEqual(len(videos), 1)
        self.assertIn("Scanning videos", output.getvalue())
        self.assertNotIn("Scanning:", output.getvalue())
        self.assertIsNone(progressbar.call_args.kwargs["length"])
        self.assertFalse(progressbar.call_args.kwargs["show_eta"])
        self.assertFalse(progressbar.call_args.kwargs["show_percent"])
        self.assertTrue(progressbar.call_args.kwargs["show_pos"])

    def test_parallel_probe_diagnostics_follow_sorted_path_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for name in ("b.mp4", "a.mp4"):
                (root / name).touch()
            error_output = io.StringIO()

            def failing_probe(path, diagnostics=None):
                diagnostics.append(f"problem: {path.name}")
                return None

            with patch("videodup.ffprobe", side_effect=failing_probe), \
                    redirect_stderr(error_output), \
                    redirect_stdout(io.StringIO()):
                videos = videodup.collect_videos(root, workers=2)

        self.assertEqual(videos, [])
        self.assertLess(
            error_output.getvalue().index("problem: a.mp4"),
            error_output.getvalue().index("problem: b.mp4")
        )

    def test_collect_videos_skips_symlinked_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            actual = root / "actual"
            actual.mkdir()
            target = actual / "movie.mp4"
            target.touch()
            linked_directory = root / "linked"
            linked_file = root / "alias.mp4"
            try:
                linked_directory.symlink_to(actual, target_is_directory=True)
                linked_file.symlink_to(target)
            except (NotImplementedError, OSError):
                self.skipTest("directory symlinks are unavailable")

            with patch("videodup.ffprobe", return_value=video(target)) as probe:
                videos = videodup.collect_videos(root)

        self.assertEqual(len(videos), 2)
        self.assertEqual(probe.call_count, 2)

    def test_keep_choice_reports_first_deciding_metric(self):
        lower = video("lower.mp4", width=640, height=360, fps=30)
        higher = video("higher.mp4", width=1280, height=720, fps=30)

        keep, reason = videodup.choose_keep_with_reason(lower, higher)

        self.assertEqual(keep["path"], "higher.mp4")
        self.assertEqual(reason, "higher pixel count")


if __name__ == "__main__":
    unittest.main()
