#!/usr/bin/env python3

import json
import subprocess
import tempfile
import pathlib
import sys
import os

from PIL import Image
import imagehash

VIDEO_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov", ".m4v",
    ".wmv", ".webm", ".mpg", ".mpeg"
}

FRAME_POSITIONS = [0.10, 0.30, 0.50, 0.70, 0.90]

MAX_DURATION_DIFF = 1.0
PHASH_THRESHOLD = 8.0


def run(cmd):
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


def get_video_info(path):
    cmd = [
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_streams",
        "-show_format",
        str(path),
    ]

    result = run(cmd)

    if result.returncode:
        return None

    data = json.loads(result.stdout)

    video = None

    for stream in data["streams"]:
        if stream["codec_type"] == "video":
            video = stream
            break

    if not video:
        return None

    fmt = data["format"]

    duration = float(fmt.get("duration", 0))

    fps = 0.0
    rate = video.get("r_frame_rate", "0/1")
    if "/" in rate:
        n, d = rate.split("/")
        d = int(d)
        fps = int(n) / d if d else 0

    return {
        "path": str(path),
        "duration": duration,
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "fps": round(fps, 3),
        "video_bitrate": int(video.get("bit_rate", 0) or 0),
        "file_size": int(fmt.get("size", 0)),
    }


def extract_frame(video, timestamp, outfile):
    cmd = [
        "ffmpeg",
        "-loglevel", "error",
        "-y",
        "-ss", str(timestamp),
        "-i", video,
        "-frames:v", "1",
        outfile,
    ]

    result = run(cmd)
    return result.returncode == 0


def compute_frame_hashes(video_info):
    duration = video_info["duration"]

    hashes = []

    with tempfile.TemporaryDirectory() as tmpdir:
        for pct in FRAME_POSITIONS:

            ts = max(0.0, duration * pct)

            frame = os.path.join(
                tmpdir,
                f"{int(pct * 100)}.png"
            )

            if not extract_frame(video_info["path"], ts, frame):
                continue

            try:
                h = imagehash.phash(Image.open(frame))
                hashes.append(h)
            except Exception:
                continue

    return hashes


def average_hash_distance(hashes1, hashes2):

    if not hashes1 or not hashes2:
        return None

    n = min(len(hashes1), len(hashes2))

    distances = []

    for i in range(n):
        distances.append(hashes1[i] - hashes2[i])

    return sum(distances) / len(distances)


def collect_videos(root):
    found = []

    root = pathlib.Path(root)

    for path in root.rglob("*"):

        if not path.is_file():
            continue

        if path.suffix.lower() not in VIDEO_EXTS:
            continue

        print(f"Scanning: {path}")

        info = get_video_info(path)

        if info:
            found.append(info)

    return found


def metadata_match(a, b):

    if abs(a["duration"] - b["duration"]) > MAX_DURATION_DIFF:
        return False

    if a["width"] != b["width"]:
        return False

    if a["height"] != b["height"]:
        return False

    if abs(a["fps"] - b["fps"]) > 0.01:
        return False

    return True


def better_copy(a, b):

    if a["width"] * a["height"] > b["width"] * b["height"]:
        return a

    if b["width"] * b["height"] > a["width"] * a["height"]:
        return b

    if a["video_bitrate"] > b["video_bitrate"]:
        return a

    if b["video_bitrate"] > a["video_bitrate"]:
        return b

    if a["file_size"] > b["file_size"]:
        return a

    return b


def main():

    if len(sys.argv) != 3:
        print(
            "Usage: videodup.py DIR1 DIR2"
        )
        sys.exit(1)

    dir1 = sys.argv[1]
    dir2 = sys.argv[2]

    videos1 = collect_videos(dir1)
    videos2 = collect_videos(dir2)

    print()
    print("Building fingerprints...")
    print()

    cache = {}

    matches = []

    for a in videos1:

        for b in videos2:

            if not metadata_match(a, b):
                continue

            if a["path"] not in cache:
                cache[a["path"]] = compute_frame_hashes(a)

            if b["path"] not in cache:
                cache[b["path"]] = compute_frame_hashes(b)

            dist = average_hash_distance(
                cache[a["path"]],
                cache[b["path"]]
            )

            if dist is None:
                continue

            if dist > PHASH_THRESHOLD:
                continue

            similarity = (
                max(0, 64 - dist) / 64
            ) * 100

            keep = better_copy(a, b)

            matches.append({
                "a": a,
                "b": b,
                "distance": dist,
                "similarity": similarity,
                "keep": keep["path"],
            })

    matches.sort(
        key=lambda x: x["similarity"],
        reverse=True
    )

    print()
    print("=" * 80)
    print("POTENTIAL CONTENT DUPLICATES")
    print("=" * 80)
    print()

    if not matches:
        print("No matches found.")
        return

    for m in matches:

        print(
            f"Similarity: {m['similarity']:.2f}%"
        )

        print(
            f"A: {m['a']['path']}"
        )

        print(
            f"B: {m['b']['path']}"
        )

        print(
            f"Suggested keep: {m['keep']}"
        )

        print(
            f"Bitrates: "
            f"{m['a']['video_bitrate'] / 1_000_000:.2f} Mbps vs "
            f"{m['b']['video_bitrate'] / 1_000_000:.2f} Mbps"
        )

        print("-" * 80)


if __name__ == "__main__":
    main()
