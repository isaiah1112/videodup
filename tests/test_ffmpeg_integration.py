import io
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr

from click.testing import CliRunner

import videodup


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"),
    "ffmpeg and ffprobe are required for media integration tests"
)
class FFmpegIntegrationTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = pathlib.Path(cls.temporary.name)
        cls.original = cls.root / "original.mp4"
        cls.copy = cls.root / "copy.mp4"
        cls.resized = cls.root / "resized.mp4"
        cls.negated = cls.root / "negated.mp4"
        cls.shared_endpoints = cls.root / "shared-endpoints.mp4"

        cls.run_ffmpeg([
            "-f", "lavfi",
            "-i", "testsrc2=size=128x72:rate=10:duration=8",
            "-an",
            "-c:v", "mpeg4",
            "-q:v", "4",
            str(cls.original)
        ])
        shutil.copyfile(cls.original, cls.copy)
        cls.run_ffmpeg([
            "-i", str(cls.original),
            "-vf", "scale=96:54",
            "-an",
            "-c:v", "mpeg4",
            "-q:v", "3",
            str(cls.resized)
        ])
        cls.run_ffmpeg([
            "-i", str(cls.original),
            "-vf", "negate",
            "-an",
            "-c:v", "mpeg4",
            "-q:v", "4",
            str(cls.negated)
        ])
        graph = (
            "[0:v]split=2[first][last];"
            "[first]trim=start=0:duration=2,setpts=PTS-STARTPTS[a];"
            "[1:v]setpts=PTS-STARTPTS[b];"
            "[last]trim=start=6:duration=2,setpts=PTS-STARTPTS[c];"
            "[a][b][c]concat=n=3:v=1:a=0[out]"
        )
        cls.run_ffmpeg([
            "-i", str(cls.original),
            "-f", "lavfi",
            "-i", "smptebars=size=128x72:rate=10:duration=4",
            "-filter_complex", graph,
            "-map", "[out]",
            "-an",
            "-c:v", "mpeg4",
            "-q:v", "4",
            str(cls.shared_endpoints)
        ])

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    @staticmethod
    def run_ffmpeg(arguments):
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *arguments],
            check=True,
            capture_output=True,
            text=True
        )

    def test_labeled_media_precision_and_recall(self):
        paths = [
            self.original,
            self.copy,
            self.resized,
            self.negated,
            self.shared_endpoints
        ]
        videos = [videodup.ffprobe(path) for path in paths]
        self.assertTrue(all(videos))
        hashes = {
            info["path"]: videodup.compute_video_hashes(info)
            for info in videos
        }
        expected = {
            frozenset((str(self.original), str(self.copy))),
            frozenset((str(self.original), str(self.resized))),
            frozenset((str(self.copy), str(self.resized)))
        }
        detected = set()

        for first, second in videodup.candidate_pairs(videos, 1.0):
            distance = videodup.average_hash_distance(
                hashes[first["path"]],
                hashes[second["path"]]
            )
            if distance is not None and distance <= videodup.PHASH_DISTANCE_THRESHOLD:
                detected.add(frozenset((first["path"], second["path"])))

        self.assertEqual(detected, expected)
        self.assertEqual(len(detected & expected) / len(detected), 1.0)
        self.assertEqual(len(detected & expected) / len(expected), 1.0)

    def test_cli_removes_confirmed_non_keep_files_and_preserves_other_media(self):
        library = self.root / "library"
        library.mkdir()
        library_files = []
        for path in (
            self.original,
            self.copy,
            self.resized,
            self.negated,
            self.shared_endpoints
        ):
            library_path = library / path.name
            shutil.copyfile(path, library_path)
            library_files.append(library_path)

        result = CliRunner().invoke(
            videodup.main,
            [str(library), "--workers", "2", "--remove-duplicates"],
            input="y\n"
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("GROUP 1 (3 files)", result.output)
        self.assertIn("Hash agreement (heuristic; not a probability)", result.output)
        self.assertIn("Permanently remove these 2 file(s)?", result.output)
        keep_line = next(
            line for line in result.output.splitlines()
            if line.startswith("Group keep candidate: ")
        )
        keep_path = pathlib.Path(keep_line.split(": ", maxsplit=1)[1])
        self.assertTrue(keep_path.exists())
        self.assertEqual(
            {path.name for path in library_files if path.exists()},
            {"negated.mp4", "shared-endpoints.mp4", keep_path.name}
        )
        for path in (
            self.original,
            self.copy,
            self.resized,
            self.negated,
            self.shared_endpoints
        ):
            self.assertTrue(path.exists())

    def test_timestamp_offset_clip_yields_comparable_samples(self):
        shifted = self.root / "shifted.mp4"
        self.run_ffmpeg([
            "-itsoffset", "1.25",
            "-i", str(self.original),
            "-map", "0:v:0",
            "-c", "copy",
            str(shifted)
        ])
        info = videodup.ffprobe(shifted)
        self.assertIsNotNone(info)
        hashes = videodup.compute_video_hashes(info)

        self.assertGreaterEqual(
            sum(sample is not None for sample in hashes),
            videodup.MIN_COMPARABLE_FRAMES
        )
        self.assertLessEqual(
            videodup.average_hash_distance(
                videodup.compute_video_hashes(videodup.ffprobe(self.original)),
                hashes
            ),
            videodup.PHASH_DISTANCE_THRESHOLD
        )

    def test_remux_and_variable_frame_rate_clips_are_comparable(self):
        remuxed = self.root / "remuxed.mkv"
        variable_rate = self.root / "variable-rate.mp4"
        self.run_ffmpeg([
            "-i", str(self.original),
            "-map", "0:v:0",
            "-c", "copy",
            str(remuxed)
        ])
        self.run_ffmpeg([
            "-i", str(self.original),
            "-vf", "setpts=PTS+0.01*sin(N)",
            "-fps_mode", "vfr",
            "-an",
            "-c:v", "mpeg4",
            "-q:v", "4",
            str(variable_rate)
        ])
        baseline = videodup.compute_video_hashes(
            videodup.ffprobe(self.original)
        )

        for path in (remuxed, variable_rate):
            with self.subTest(path=path.name):
                info = videodup.ffprobe(path)
                self.assertIsNotNone(info)
                distance = videodup.average_hash_distance(
                    baseline,
                    videodup.compute_video_hashes(info)
                )
                self.assertIsNotNone(distance)
                self.assertLessEqual(distance, videodup.PHASH_DISTANCE_THRESHOLD)

    def test_short_clip_uses_exact_minimum_comparable_sample_count(self):
        short = self.root / "short.mp4"
        self.run_ffmpeg([
            "-i", str(self.original),
            "-t", "0.2",
            "-an",
            "-c:v", "mpeg4",
            "-q:v", "4",
            str(short)
        ])
        diagnostic_output = io.StringIO()
        with redirect_stderr(diagnostic_output):
            hashes = videodup.compute_video_hashes(videodup.ffprobe(short))

        comparable = sum(sample is not None for sample in hashes)
        self.assertEqual(comparable, videodup.MIN_COMPARABLE_FRAMES)
        self.assertIsNotNone(videodup.average_hash_distance(hashes, hashes))
        self.assertIn("Could not hash sample", diagnostic_output.getvalue())


if __name__ == "__main__":
    unittest.main()
