#!/usr/bin/env python3

import argparse
import pathlib
import shutil
import statistics
import subprocess
import tempfile
import time

import imagehash
from PIL import Image

import videodup


def decode_once_hashes(info, output_directory):
    timestamps = [
        info["duration"] * position
        for position in videodup.FRAME_POSITIONS
    ]
    graph = (
        f"[0:V:{info['video_stream_ordinal']}]split={len(timestamps)}"
        + "".join(f"[video{index}]" for index in range(len(timestamps)))
        + ";"
    )
    graph += ";".join(
        f"[video{index}]select='gte(t,{timestamp:.6f})',"
        f"trim=end_frame=1[frame{index}]"
        for index, timestamp in enumerate(timestamps)
    )
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "error",
        "-nostdin",
        "-y",
        "-i", info["path"],
        "-filter_complex", graph
    ]
    frame_paths = []
    for index in range(len(timestamps)):
        frame_path = output_directory / f"decode-once-{index}.png"
        frame_paths.append(frame_path)
        command.extend([
            "-map", f"[frame{index}]",
            "-frames:v", "1",
            str(frame_path)
        ])

    subprocess.run(command, check=True, capture_output=True, text=True)
    hashes = []
    for frame_path in frame_paths:
        with Image.open(frame_path) as frame:
            hashes.append(imagehash.phash(frame))
    return hashes


def measure(function, repeats):
    function()
    elapsed = []
    result = None
    for _ in range(repeats):
        started = time.perf_counter()
        result = function()
        elapsed.append(time.perf_counter() - started)
    return statistics.median(elapsed), result


def main():
    parser = argparse.ArgumentParser(
        description="Compare seek-based and decode-once frame sampling."
    )
    parser.add_argument(
        "--durations",
        type=float,
        nargs="+",
        default=[8, 30, 60],
        help="Generated clip durations in seconds (default: 8 30 60)."
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=3,
        help="Timed repetitions per strategy after one warm-up (default: 3)."
    )
    parser.add_argument(
        "--codec",
        default="mpeg4",
        help="Encoder name available in this FFmpeg build (default: mpeg4)."
    )
    arguments = parser.parse_args()
    if arguments.runs < 1:
        parser.error("--runs must be at least 1")
    if any(duration <= 0 for duration in arguments.durations):
        parser.error("--durations must be positive")
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        parser.error("ffmpeg and ffprobe must be available on PATH")

    with tempfile.TemporaryDirectory() as temporary:
        root = pathlib.Path(temporary)
        for duration in arguments.durations:
            path = root / f"testsrc-{duration:g}.mp4"
            subprocess.run([
                "ffmpeg",
                "-hide_banner",
                "-loglevel", "error",
                "-y",
                "-f", "lavfi",
                "-i", f"testsrc2=size=128x72:rate=10:duration={duration:g}",
                "-an",
                "-c:v", arguments.codec,
                "-q:v", "4",
                str(path)
            ], check=True, capture_output=True, text=True)
            info = videodup.ffprobe(path)
            if info is None:
                raise RuntimeError(f"Could not probe generated clip: {path}")

            seek_time, seek_hashes = measure(
                lambda: videodup.compute_video_hashes(info),
                arguments.runs
            )
            decode_time, decode_hashes = measure(
                lambda: decode_once_hashes(info, root),
                arguments.runs
            )
            distances = [
                int(distance)
                for distance in videodup.hash_distances(seek_hashes, decode_hashes)
            ]
            print(
                f"{arguments.codec} {duration:g}s: seek={seek_time:.3f}s, "
                f"decode-once={decode_time:.3f}s, "
                f"per-sample pHash distances={distances}"
            )


if __name__ == "__main__":
    main()
