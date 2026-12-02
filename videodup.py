#!/usr/bin/env python3

import json
import os
import pathlib
import subprocess
import tempfile
from collections import defaultdict
from itertools import combinations

import click
from PIL import Image
import imagehash

VIDEO_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov",
    ".m4v", ".wmv", ".webm",
    ".mpeg", ".mpg", ".ts"
}

FRAME_POSITIONS = [0.10, 0.30, 0.50, 0.70, 0.90]

MAX_DURATION_DIFF = 1.0
PHASH_DISTANCE_THRESHOLD = 8.0


def run(cmd):
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False
    )


def ffprobe(path):

    result = run([
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_streams",
        "-show_format",
        str(path)
    ])

    if result.returncode:
        return None

    try:
        data = json.loads(result.stdout)
    except Exception:
        return None

    video_stream = None

    for stream in data.get("streams", []):
        if stream.get("codec_type") == "video":
            video_stream = stream
            break

    if not video_stream:
        return None

    fps = 0.0

    rate = video_stream.get(
        "r_frame_rate",
        "0/1"
    )

    try:
        num, den = rate.split("/")
        fps = float(num) / float(den)
    except Exception:
        pass

    return {
        "path": str(path),
        "duration": float(
            data["format"].get("duration", 0)
        ),
        "width": int(
            video_stream.get("width", 0)
        ),
        "height": int(
            video_stream.get("height", 0)
        ),
        "fps": round(fps, 3),
        "video_bitrate": int(
            video_stream.get("bit_rate", 0) or 0
        ),
        "file_size": int(
            data["format"].get("size", 0)
        )
    }


def extract_frame(video, timestamp, outfile):

    result = run([
        "ffmpeg",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        str(timestamp),
        "-i",
        video,
        "-frames:v",
        "1",
        outfile
    ])

    return result.returncode == 0


def compute_video_hashes(info):

    hashes = []

    with tempfile.TemporaryDirectory() as tmp:

        duration = info["duration"]

        for pct in FRAME_POSITIONS:

            ts = duration * pct

            frame = os.path.join(
                tmp,
                f"{int(pct * 100)}.png"
            )

            ok = extract_frame(
                info["path"],
                ts,
                frame
            )

            if not ok:
                continue

            try:
                h = imagehash.phash(
                    Image.open(frame)
                )

                hashes.append(h)

            except Exception:
                pass

    return hashes


def average_hash_distance(hashes1, hashes2):

    if not hashes1 or not hashes2:
        return None

    count = min(len(hashes1), len(hashes2))

    distances = []

    for i in range(count):
        distances.append(
            hashes1[i] - hashes2[i]
        )

    return (
        sum(distances) / len(distances)
        if distances
        else None
    )


def collect_videos(root):

    root = pathlib.Path(root)

    videos = []

    for path in root.rglob("*"):

        if not path.is_file():
            continue

        if path.suffix.lower() not in VIDEO_EXTS:
            continue

        print(f"Scanning {path}")

        info = ffprobe(path)

        if info:
            videos.append(info)

    return videos


def build_buckets(videos):

    buckets = defaultdict(list)

    for video in videos:

        key = (
            video["width"],
            video["height"],
            round(video["fps"], 1),
            round(video["duration"])
        )

        buckets[key].append(video)

    return buckets


def choose_keep(a, b):

    score_a = (
        a["width"] * a["height"],
        a["video_bitrate"],
        a["file_size"]
    )

    score_b = (
        b["width"] * b["height"],
        b["video_bitrate"],
        b["file_size"]
    )

    return a if score_a >= score_b else b


class UnionFind:

    def __init__(self):
        self.parent = {}

    def find(self, x):

        if self.parent.setdefault(x, x) != x:
            self.parent[x] = self.find(
                self.parent[x]
            )

        return self.parent[x]

    def union(self, a, b):

        ra = self.find(a)
        rb = self.find(b)

        if ra != rb:
            self.parent[rb] = ra


def format_size(size):

    return f"{size / (1024**2):.1f} MB"


@click.command()
@click.argument(
    "directory",
    type=click.Path(
        exists=True,
        file_okay=False,
        dir_okay=True,
        readable=True,
        path_type=pathlib.Path
    )
)
@click.option(
    "--max-duration-diff",
    type=click.FloatRange(min=0),
    default=MAX_DURATION_DIFF,
    show_default=True,
    help="Maximum duration difference for candidate videos, in seconds."
)
@click.option(
    "--phash-distance-threshold",
    type=click.FloatRange(min=0, max=64),
    default=PHASH_DISTANCE_THRESHOLD,
    show_default=True,
    help="Maximum average 64-bit perceptual-hash distance."
)
def main(
    directory: pathlib.Path,
    max_duration_diff: float,
    phash_distance_threshold: float
):
    """Find visually similar videos beneath DIRECTORY."""
    videos = collect_videos(directory)

    print()
    print(
        f"Found {len(videos)} video files"
    )
    print()

    buckets = build_buckets(videos)

    cache = {}

    uf = UnionFind()

    duplicate_pairs = []

    for bucket in buckets.values():

        if len(bucket) < 2:
            continue

        for a, b in combinations(bucket, 2):

            if abs(
                a["duration"] -
                b["duration"]
            ) > max_duration_diff:
                continue

            if a["path"] not in cache:
                cache[a["path"]] = \
                    compute_video_hashes(a)

            if b["path"] not in cache:
                cache[b["path"]] = \
                    compute_video_hashes(b)

            dist = average_hash_distance(
                cache[a["path"]],
                cache[b["path"]]
            )

            if dist is None:
                continue

            if dist > phash_distance_threshold:
                continue

            similarity = (
                (64 - dist) / 64
            ) * 100

            uf.union(
                a["path"],
                b["path"]
            )

            duplicate_pairs.append({
                "a": a,
                "b": b,
                "similarity": similarity
            })

    groups = defaultdict(list)

    for video in videos:

        root = uf.find(video["path"])

        groups[root].append(video)

    dup_groups = [
        g for g in groups.values()
        if len(g) > 1
    ]

    print()
    print("=" * 80)
    print("POTENTIAL CONTENT DUPLICATE GROUPS")
    print("=" * 80)
    print()

    remove_script = []

    for idx, group in enumerate(
        dup_groups,
        start=1
    ):

        keep = sorted(
            group,
            key=lambda v: (
                v["width"] * v["height"],
                v["video_bitrate"],
                v["file_size"]
            ),
            reverse=True
        )[0]

        print(
            f"GROUP {idx}"
        )

        print(
            f"Keep: {keep['path']}"
        )

        print()

        for video in sorted(
            group,
            key=lambda v: v["path"]
        ):

            print(
                f"  {video['path']}"
            )

            print(
                f"      bitrate: "
                f"{video['video_bitrate']/1_000_000:.2f} Mbps"
            )

            print(
                f"      size: "
                f"{format_size(video['file_size'])}"
            )

            if video["path"] != keep["path"]:
                remove_script.append(
                    f"rm -i '{video['path']}'"
                )

        print()
        print("-" * 80)
        print()

    with open(
        "remove_candidates.sh",
        "w"
    ) as f:

        f.write("#!/bin/bash\n\n")

        for line in remove_script:
            f.write(line + "\n")

    print(
        f"Wrote remove_candidates.sh "
        f"with {len(remove_script)} candidates."
    )


if __name__ == "__main__":
    main()