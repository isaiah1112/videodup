import json
import math
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypedDict

import click
import imagehash
from imagehash import ImageHash
from PIL import Image


class VideoInfo(TypedDict):
    path: str
    duration: float
    width: int
    height: int
    video_codec: str | None
    pixel_format: str | None
    audio_stream_count: int
    subtitle_stream_count: int
    fps: float
    video_bitrate: int
    video_bitrate_estimated: bool
    file_size: int
    video_stream_index: int
    video_stream_ordinal: int


class DuplicatePair(TypedDict):
    a: VideoInfo
    b: VideoInfo
    distance: float
    comparable_samples: int
    sample_distances: list[int | None]
    hash_agreement_percent: float


VIDEO_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov",
    ".m4v", ".wmv", ".webm",
    ".mpeg", ".mpg", ".ts"
}

FRAME_POSITIONS = [0.10, 0.30, 0.50, 0.70, 0.90]

MAX_DURATION_DIFF = 1.0
PHASH_DISTANCE_THRESHOLD = 8.0
MIN_COMPARABLE_FRAMES = 3
FFPROBE_TIMEOUT_SECONDS = 30
FFMPEG_TIMEOUT_SECONDS = 300


def run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout
    )


def ffprobe(
    path: pathlib.Path,
    diagnostics: list[str] | None = None
) -> VideoInfo | None:
    def report(message: str) -> None:
        if diagnostics is None:
            click.echo(message, err=True)
        else:
            diagnostics.append(message)

    try:
        result = run([
            "ffprobe",
            "-v", "error",
            "-print_format", "json",
            "-show_entries",
            (
                "format=duration,size,bit_rate:stream=index,codec_type,"
                "width,height,codec_name,pix_fmt,r_frame_rate,avg_frame_rate,"
                "bit_rate,duration,disposition"
            ),
            str(path)
        ], timeout=FFPROBE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        report(f"Skipping {path}: ffprobe timed out.")
        return None

    if result.returncode:
        detail = result.stderr.strip() or "unknown ffprobe error"
        report(f"Skipping {path}: {detail}")
        return None

    try:
        data: Any = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        report(f"Skipping {path}: invalid ffprobe JSON: {error}")
        return None

    if not isinstance(data, dict) or not isinstance(data.get("streams"), list):
        report(f"Skipping {path}: ffprobe returned unexpected JSON.")
        return None

    video_streams = [
        stream for stream in data["streams"]
        if isinstance(stream, dict)
        and stream.get("codec_type") == "video"
        and not (stream.get("disposition") or {}).get("attached_pic", 0)
    ]

    if not video_streams:
        report(f"Skipping {path}: no video stream found.")
        return None

    video_stream = video_streams[0]
    format_info = data.get("format")
    if not isinstance(format_info, dict):
        format_info = {}
    try:
        duration_value = video_stream.get("duration")
        if duration_value in (None, "", "N/A"):
            duration_value = format_info.get("duration")
        if duration_value is None or duration_value in ("", "N/A"):
            raise ValueError("missing duration")
        duration = float(duration_value)
        width = int(video_stream["width"])
        height = int(video_stream["height"])
        stream_index = int(video_stream["index"])
        size_value = format_info.get("size")
        file_size = int(
            size_value if size_value not in (None, "", "N/A")
            else path.stat().st_size
        )
    except (KeyError, OSError, TypeError, ValueError) as error:
        report(f"Skipping {path}: incomplete video metadata: {error}")
        return None

    try:
        video_bitrate = int(video_stream.get("bit_rate") or 0)
    except (TypeError, ValueError):
        video_bitrate = 0
    bitrate_is_estimated = video_bitrate <= 0
    if bitrate_is_estimated:
        try:
            container_bitrate = int(format_info.get("bit_rate") or 0)
        except (TypeError, ValueError):
            container_bitrate = 0

        audio_bitrates = []
        for stream in data["streams"]:
            if not isinstance(stream, dict) or stream.get("codec_type") != "audio":
                continue
            try:
                audio_bitrates.append(int(stream.get("bit_rate") or 0))
            except (TypeError, ValueError):
                continue

        if container_bitrate > 0:
            video_bitrate = max(0, container_bitrate - sum(audio_bitrates))
        if video_bitrate <= 0 and duration > 0:
            video_bitrate = round(file_size * 8 / duration)

    if not math.isfinite(duration) or duration <= 0 or width <= 0 or height <= 0:
        report(f"Skipping {path}: invalid duration or video dimensions.")
        return None

    fps = 0.0
    for rate in (
        video_stream.get("avg_frame_rate"),
        video_stream.get("r_frame_rate")
    ):
        try:
            numerator, denominator = map(int, rate.split("/"))
            if denominator:
                fps = numerator / denominator
                break
        except (AttributeError, ValueError):
            continue

    return {
        "path": str(path),
        "duration": duration,
        "width": width,
        "height": height,
        "video_codec": video_stream.get("codec_name"),
        "pixel_format": video_stream.get("pix_fmt"),
        "audio_stream_count": sum(
            isinstance(stream, dict) and stream.get("codec_type") == "audio"
            for stream in data["streams"]
        ),
        "subtitle_stream_count": sum(
            isinstance(stream, dict) and stream.get("codec_type") == "subtitle"
            for stream in data["streams"]
        ),
        "fps": round(fps, 3),
        "video_bitrate": video_bitrate,
        "video_bitrate_estimated": bitrate_is_estimated,
        "file_size": file_size,
        "video_stream_index": stream_index,
        "video_stream_ordinal": video_streams.index(video_stream)
    }


def _ffprobe_with_diagnostics(
    path: pathlib.Path
) -> tuple[VideoInfo | None, list[str]]:
    diagnostics = []
    info = ffprobe(path, diagnostics)
    return info, diagnostics


def compute_video_hashes(
    info: VideoInfo,
    diagnostics: list[str] | None = None
) -> list[ImageHash | None]:
    def report(message: str) -> None:
        if diagnostics is None:
            click.echo(message, err=True)
        else:
            diagnostics.append(message)

    timestamps = [info["duration"] * pct for pct in FRAME_POSITIONS]
    hashes = [None] * len(timestamps)
    with tempfile.TemporaryDirectory() as tmp:
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
            "-nostdin",
            "-y"
        ]
        for timestamp in timestamps:
            command.extend([
                "-ss", f"{timestamp:.6f}",
                "-i", info["path"]
            ])

        frame_paths = []
        for index in range(len(timestamps)):
            frame_path = pathlib.Path(tmp) / f"{index}.png"
            frame_paths.append(frame_path)
            command.extend([
                "-map", f"{index}:V:{info['video_stream_ordinal']}",
                "-frames:v", "1",
                str(frame_path)
            ])

        try:
            result = run(command, timeout=FFMPEG_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            report(f"Frame sampling timed out: {info['path']}")
            return hashes

        if result.returncode:
            detail = result.stderr.strip() or "unknown ffmpeg error"
            report(f"Frame sampling failed for {info['path']}: {detail}")
            return hashes

        for index, frame_path in enumerate(frame_paths):
            try:
                with Image.open(frame_path) as frame:
                    hashes[index] = imagehash.phash(frame)
            except (OSError, ValueError) as error:
                report(
                    f"Could not hash sample {index + 1} from {info['path']}: {error}"
                )

    return hashes


def _hashes_with_diagnostics(
    info: VideoInfo
) -> tuple[str, list[ImageHash | None], list[str]]:
    diagnostics = []
    hashes = compute_video_hashes(info, diagnostics)
    return info["path"], hashes, diagnostics


def hash_distances(
    hashes1: list[ImageHash | None],
    hashes2: list[ImageHash | None]
) -> list[int]:
    if not hashes1 or not hashes2:
        return []

    return [
        hash1 - hash2
        for hash1, hash2 in zip(hashes1, hashes2)
        if hash1 is not None and hash2 is not None
    ]


def average_hash_distance(
    hashes1: list[ImageHash | None],
    hashes2: list[ImageHash | None]
) -> float | None:
    distances = hash_distances(hashes1, hashes2)
    if len(distances) < MIN_COMPARABLE_FRAMES:
        return None
    return sum(distances) / len(distances)


def collect_videos(root: pathlib.Path, workers: int = 1) -> list[VideoInfo]:
    root = pathlib.Path(root).resolve()
    paths: list[pathlib.Path] = []
    diagnostics: list[str] = []

    def report_walk_error(error: OSError) -> None:
        diagnostics.append(f"Could not scan {error.filename}: {error}")

    for current, directories, filenames in os.walk(
        root,
        followlinks=False,
        onerror=report_walk_error
    ):
        directories[:] = sorted(
            name for name in directories
            if not (pathlib.Path(current) / name).is_symlink()
        )
        for filename in filenames:
            path = pathlib.Path(current) / filename
            if path.suffix.lower() in VIDEO_EXTS and path.is_file():
                paths.append(path)

    paths.sort()
    videos: list[VideoInfo] = []

    def collect_results(
        results: Iterable[tuple[VideoInfo | None, list[str]]]
    ) -> None:
        with click.progressbar(
            results,
            length=None,
            label="Scanning videos",
            width=30,
            show_eta=False,
            show_percent=False,
            show_pos=True
        ) as progress:
            for info, file_diagnostics in progress:
                diagnostics.extend(file_diagnostics)
                if info:
                    videos.append(info)

    if workers == 1:
        results = (_ffprobe_with_diagnostics(path) for path in paths)
        collect_results(results)
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            results = (
                result
                for result in executor.map(_ffprobe_with_diagnostics, paths)
            )
            collect_results(results)

    for message in diagnostics:
        click.echo(message, err=True)
    return videos


def candidate_pairs(
    videos: list[VideoInfo],
    max_duration_diff: float
) -> Iterator[tuple[VideoInfo, VideoInfo]]:
    ordered = sorted(videos, key=lambda video: video["duration"])
    for index, first in enumerate(ordered):
        next_index = index + 1
        while next_index < len(ordered):
            second = ordered[next_index]
            if second["duration"] - first["duration"] > max_duration_diff:
                break
            yield first, second
            next_index += 1


def candidate_videos(
    videos: list[VideoInfo],
    max_duration_diff: float
) -> list[VideoInfo]:
    ordered = sorted(videos, key=lambda video: video["duration"])
    duration_events = [0] * (len(ordered) + 1)
    selected = [False] * len(ordered)
    end = 0

    for start, first in enumerate(ordered):
        end = max(end, start + 1)
        while (
            end < len(ordered)
            and ordered[end]["duration"] - first["duration"] <= max_duration_diff
        ):
            end += 1
        if end > start + 1:
            selected[start] = True
            duration_events[start + 1] += 1
            duration_events[end] -= 1

    active_ranges = 0
    for index in range(len(ordered)):
        active_ranges += duration_events[index]
        if active_ranges:
            selected[index] = True

    return [video for index, video in enumerate(ordered) if selected[index]]


def keep_score(video: VideoInfo) -> tuple[int, int, int]:
    return (
        video["width"] * video["height"],
        video["video_bitrate"],
        video["file_size"]
    )


def choose_keep_with_reason(
    a: VideoInfo,
    b: VideoInfo
) -> tuple[VideoInfo, str]:
    labels = ("pixel count", "video bitrate", "file size")
    score_a = keep_score(a)
    score_b = keep_score(b)
    for label, value_a, value_b in zip(labels, score_a, score_b):
        if value_a != value_b:
            keep = a if value_a > value_b else b
            return keep, f"higher {label}"
    return a, "metadata tied; first candidate retained"


def choose_keep(a: VideoInfo, b: VideoInfo) -> VideoInfo:
    return choose_keep_with_reason(a, b)[0]


def format_sample_distances(
    hashes1: list[ImageHash | None],
    hashes2: list[ImageHash | None]
) -> str:
    samples = []
    for index, (hash1, hash2) in enumerate(zip(hashes1, hashes2), start=1):
        distance = "n/a" if hash1 is None or hash2 is None else str(hash1 - hash2)
        samples.append(f"{index}:{distance}")
    return ", ".join(samples)


def format_resolution(video: VideoInfo) -> str:
    width = video["width"]
    height = video["height"]
    if height <= 0:
        return f"{width}x{height}"

    standard_heights = {
        2160: "2160p",
        1440: "1440p",
        1080: "1080p",
        720: "720p",
        576: "576p",
        480: "480p",
        360: "360p",
        240: "240p"
    }
    if height in standard_heights:
        return standard_heights[height]
    return f"{width}x{height}"


def format_size(size: int) -> str:
    return f"{size / (1024 ** 2):.2f} MB"


def format_bitrate(video: VideoInfo) -> str:
    estimate_marker = "~" if video.get("video_bitrate_estimated", False) else ""
    return f"{estimate_marker}{video['video_bitrate'] / 1_000_000:.2f} Mbps"


def duplicate_groups(
    videos: list[VideoInfo],
    pairs: list[DuplicatePair]
) -> list[list[VideoInfo]]:
    video_by_path = {video["path"]: video for video in videos}
    adjacency = defaultdict(set)
    for pair in pairs:
        path_a = pair["a"]["path"]
        path_b = pair["b"]["path"]
        adjacency[path_a].add(path_b)
        adjacency[path_b].add(path_a)

    groups = []
    unvisited = set(adjacency)
    while unvisited:
        start = min(unvisited)
        pending = [start]
        component = set()
        while pending:
            path = pending.pop()
            if path in component:
                continue
            component.add(path)
            pending.extend(adjacency[path] - component)
        unvisited -= component
        groups.append([video_by_path[path] for path in sorted(component)])

    return groups


def paths_matched_to(
    keep: VideoInfo,
    group: list[VideoInfo],
    pairs: list[DuplicatePair]
) -> set[str]:
    group_paths = {video["path"] for video in group}
    matched_paths = set()
    for pair in pairs:
        path_a = pair["a"]["path"]
        path_b = pair["b"]["path"]
        if path_a == keep["path"] and path_b in group_paths:
            matched_paths.add(path_b)
        elif path_b == keep["path"] and path_a in group_paths:
            matched_paths.add(path_a)
    return matched_paths


def render_remove_script(paths: Iterable[str]) -> str:
    commands = [
        f"rm -i -- {shlex.quote(path)}"
        for path in sorted(paths)
    ]
    return "#!/bin/sh\nset -eu\n\n" + "\n".join(commands) + "\n"


def write_remove_script(path: pathlib.Path, paths: Iterable[str]) -> None:
    with pathlib.Path(path).open("x", encoding="utf-8") as output:
        output.write(render_remove_script(paths))


@click.command(epilog="Requires ffmpeg and ffprobe on PATH.")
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
@click.option(
    "--workers",
    type=click.IntRange(min=1, max=8),
    default=2,
    show_default=True,
    help="Maximum concurrent ffprobe and ffmpeg jobs (1 disables parallel work)."
)
@click.option(
    "--remove-script",
    type=click.Path(file_okay=True, dir_okay=False, path_type=pathlib.Path),
    default=None,
    help="Write an interactive removal script to a new file (never overwrites)."
)
def main(
    directory: pathlib.Path,
    max_duration_diff: float,
    phash_distance_threshold: float,
    workers: int,
    remove_script: pathlib.Path | None
) -> None:
    """Find visually similar videos beneath DIRECTORY."""
    if not math.isfinite(max_duration_diff):
        raise click.BadParameter(
            "must be a finite number",
            param_hint="--max-duration-diff"
        )
    if not math.isfinite(phash_distance_threshold):
        raise click.BadParameter(
            "must be a finite number",
            param_hint="--phash-distance-threshold"
        )

    if remove_script is not None:
        if remove_script.exists():
            raise click.BadParameter(
                "file already exists; choose a new path",
                param_hint="--remove-script"
            )
        if not remove_script.parent.is_dir():
            raise click.BadParameter(
                "parent directory does not exist",
                param_hint="--remove-script"
            )

    missing_tools = [
        executable for executable in ("ffprobe", "ffmpeg")
        if shutil.which(executable) is None
    ]
    if missing_tools:
        raise click.ClickException(
            f"Required executable(s) not found on PATH: {', '.join(missing_tools)}"
        )

    videos = collect_videos(directory, workers)

    possible_videos = candidate_videos(videos, max_duration_diff)
    cache: dict[str, list[ImageHash | None]] = {}
    diagnostics = []
    with click.progressbar(
        length=len(possible_videos),
        label="Building fingerprints",
        width=30,
        show_eta=False,
        show_percent=True,
        show_pos=True
    ) as progress:
        if workers == 1:
            for info in possible_videos:
                file_diagnostics = []
                cache[info["path"]] = compute_video_hashes(
                    info,
                    file_diagnostics
                )
                diagnostics.extend(file_diagnostics)
                progress.update(1)
        else:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                hash_results = executor.map(
                    _hashes_with_diagnostics,
                    possible_videos
                )
                for path, hashes, file_diagnostics in hash_results:
                    cache[path] = hashes
                    diagnostics.extend(file_diagnostics)
                    progress.update(1)

    for message in diagnostics:
        click.echo(message, err=True)
    click.echo()

    duplicate_pairs: list[DuplicatePair] = []

    for a, b in candidate_pairs(videos, max_duration_diff):
        hashes_a = cache[a["path"]]
        hashes_b = cache[b["path"]]
        sample_distances = [
            None if hash_a is None or hash_b is None else hash_a - hash_b
            for hash_a, hash_b in zip(hashes_a, hashes_b)
        ]
        comparable_samples = sum(
            distance is not None for distance in sample_distances
        )
        dist = average_hash_distance(hashes_a, hashes_b)
        if dist is None or dist > phash_distance_threshold:
            continue

        duplicate_pairs.append({
            "a": a,
            "b": b,
            "distance": dist,
            "comparable_samples": comparable_samples,
            "sample_distances": sample_distances,
            "hash_agreement_percent": ((64 - dist) / 64) * 100
        })

    dup_groups = duplicate_groups(videos, duplicate_pairs)

    click.echo("=" * 80)
    click.echo("POTENTIAL CONTENT DUPLICATES")
    click.echo("=" * 80)
    click.echo()

    remove_paths = set()

    for idx, group in enumerate(
        dup_groups,
        start=1
    ):

        keep = group[0]
        for candidate in group[1:]:
            keep = choose_keep(keep, candidate)

        click.echo(f"GROUP {idx} ({len(group)} files)")
        click.echo(f"Group keep candidate: {keep['path']}")
        click.echo(
            "Keep heuristic: pixel count, then video bitrate, then file size; "
            "bitrate estimates are marked with '~'."
        )
        click.echo()

        group_paths = {video["path"] for video in group}
        for pair in duplicate_pairs:
            if (
                pair["a"]["path"] not in group_paths
                or pair["b"]["path"] not in group_paths
            ):
                continue
            pair_keep, keep_reason = choose_keep_with_reason(pair["a"], pair["b"])
            click.echo(
                "Hash agreement (heuristic; not a probability): "
                f"{pair['hash_agreement_percent']:.2f}% "
                f"({pair['comparable_samples']}/{len(FRAME_POSITIONS)} samples)"
            )
            click.echo(
                "Per-sample Hamming distances (sample:distance): "
                f"{format_sample_distances(cache[pair['a']['path']], cache[pair['b']['path']])}"
            )
            click.echo(f"A: {pair['a']['path']}")
            click.echo(f"B: {pair['b']['path']}")
            click.echo(
                f"Suggested keep: {pair_keep['path']} ({keep_reason})"
            )
            click.echo(
                f"Bitrates: {format_bitrate(pair['a'])} "
                f"vs {format_bitrate(pair['b'])}"
            )
            click.echo(
                f"Resolution: {format_resolution(pair['a'])} "
                f"vs {format_resolution(pair['b'])}"
            )
            click.echo(
                f"Video format: {pair['a'].get('video_codec') or 'unknown'} / "
                f"{pair['a'].get('pixel_format') or 'unknown'} vs "
                f"{pair['b'].get('video_codec') or 'unknown'} / "
                f"{pair['b'].get('pixel_format') or 'unknown'}"
            )
            click.echo(
                f"Audio/subtitle tracks: "
                f"{pair['a'].get('audio_stream_count', 0)}/"
                f"{pair['a'].get('subtitle_stream_count', 0)} vs "
                f"{pair['b'].get('audio_stream_count', 0)}/"
                f"{pair['b'].get('subtitle_stream_count', 0)}"
            )
            click.echo(
                f"File Size: {format_size(pair['a']['file_size'])} "
                f"vs {format_size(pair['b']['file_size'])}"
            )
            click.echo("-" * 80)

        directly_matched = paths_matched_to(keep, group, duplicate_pairs)
        for video in group:
            if video["path"] != keep["path"] and video["path"] in directly_matched:
                remove_paths.add(video["path"])
        unmatched = [
            video["path"] for video in group
            if video["path"] != keep["path"]
            and video["path"] not in directly_matched
        ]
        if unmatched:
            click.echo(
                "  Manual review only (not directly matched to keep candidate):"
            )
            for path in sorted(unmatched):
                click.echo(f"    {path}")
        click.echo()

    if remove_script is not None and remove_paths:
        try:
            write_remove_script(remove_script, remove_paths)
        except FileExistsError:
            raise click.ClickException(
                f"Refusing to overwrite existing file: {remove_script}"
            ) from None
        except OSError as error:
            raise click.ClickException(
                f"Could not write removal script {remove_script}: {error}"
            ) from error
        click.echo(
            f"Wrote {remove_script} with {len(remove_paths)} directly matched candidates."
        )
    elif remove_script is not None:
        click.echo("No directly matched removal candidates; no script written.")
    else:
        click.echo(
            f"Found {len(remove_paths)} directly matched removal candidates. "
            "Use --remove-script PATH to write an interactive script."
        )


if __name__ == "__main__":
    main()