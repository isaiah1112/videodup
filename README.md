# VideoDup

[![Architecture diagram](https://gitdiagram.com/diagram-badge.svg)](https://gitdiagram.com/isaiah1112/videodup?utm_source=readme&utm_medium=badge)

VideoDup scans a directory tree for videos with similar visual content. It
filters pairs by duration, samples five frames from each candidate, and compares
perceptual hashes. Results are suggestions for manual review, not proof that two
files are identical.

## Requirements

- Python 3.15 or newer
- `ffmpeg` and `ffprobe` available on `PATH`

Install the project with [uv](https://docs.astral.sh/uv/):

```sh
uv sync --group dev
```

## Usage

```sh
uv run videodup /path/to/videos
```

By default, VideoDup uses up to two concurrent `ffprobe`/`ffmpeg` jobs. Set
`--workers 1` for sequential processing, or choose another value from 1 to 8.
Candidate selection and hash thresholds can be adjusted:

```sh
uv run videodup /path/to/videos \
  --max-duration-diff 1.0 \
  --phash-distance-threshold 8 \
  --workers 2
```

The report includes the hash distance for each sampled position and explains
the keep heuristic (pixel count, then video bitrate, then file size). The
reported hash-agreement percentage is a heuristic, not a calibrated
probability. Bitrates prefixed with `~` are estimates.
Video codec, pixel format, and audio/subtitle track counts are shown for manual
preservation review; these fields do not change the keep ranking.
Directory symlinks are not traversed; symlinks to regular video files are
included in the scan.

Removal is opt-in. To permanently delete duplicate files while keeping each
group's suggested candidate:

```sh
uv run videodup /path/to/videos --remove-duplicates
```

VideoDup displays the exact paths selected for removal and asks for
confirmation; the prompt defaults to **no**. No files are removed without the
option and confirmation. Confirming permanently deletes every other file in
each connected duplicate group, including files linked transitively rather
than directly to the keep candidate. Duplicate matches are heuristic, so
carefully review the paths before confirming and keep backups of files you may
need to restore.

## Testing and benchmarking

Run the unit and generated-media integration tests with the project environment:

```sh
.venv/bin/pytest -v
.venv/bin/ruff check src/videodup/
.venv/bin/ty check src/videodup/
```

The generated-media integration tests are skipped when FFmpeg tools are not
available. To compare the current seek-based sampling with a decode-once
prototype on generated clips:

```sh
.venv/bin/python benchmarks/benchmark_frame_extraction.py
```

The benchmark reports median extraction times and per-sample perceptual-hash
distances. Results depend on FFmpeg build, codec, storage, and machine; the
decode-once strategy is not used by the application. Use `--codec` to choose
another encoder available in the local FFmpeg build, and `--durations` to
compare other clip lengths.
