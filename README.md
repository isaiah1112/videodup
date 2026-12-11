# VideoDup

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

To generate a removal script for candidates directly matched to the suggested
keep file:

```sh
uv run videodup /path/to/videos --remove-script review-removals.sh
```

The script uses `rm -i` and is never executed by VideoDup. Review its contents
and each interactive prompt carefully. Files that are only connected through
other matches are left for manual review, and an existing script is never
overwritten.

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
