# VideoDup Improvement Roadmap

This roadmap is based on the current implementation in
[`src/videodup/__init__.py`](src/videodup/__init__.py) and its unit tests in
[`tests/test_videodup.py`](tests/test_videodup.py). It prioritizes trustworthy
duplicate recommendations first, followed by measured performance improvements.
Implementation notes and validation outcomes are recorded below.

## Implementation status

- Added generated-media precision/recall coverage for copies, resized
  transcodes, visibly transformed clips, and clips with shared endpoints but a
  different center, plus remux, VFR, short-clip, and timestamp-offset checks.
  No threshold or aggregation default was changed: the labeled test set did
  not justify changing matching behavior.
- Added sample-by-sample Hamming distances and comparable-sample counts to the
  report. The reported agreement score is explicitly identified as a heuristic,
  not a probability.
- Added video codec, pixel format, and audio/subtitle track counts to pair
  details for manual preservation review. They do not silently alter the
  existing keep ranking.
- Added a repeatable seek-versus-decode-once benchmark at
  [`benchmarks/benchmark_frame_extraction.py`](benchmarks/benchmark_frame_extraction.py).
  Across repeated three-run benchmark invocations, medians ranged from
  0.055–0.069s for seeks vs 0.053–0.065s for decode-once (8s), and
  0.055–0.072s vs 0.055–0.073s (30s), with identical sampled pHashes. The
  difference was too small and inconsistent to justify replacing seeks.
- Added bounded, deterministic `--workers` parallelism (1–8, default 2) for
  probing and fingerprinting; preserved caching so each candidate video is
  fingerprinted once.
- Reduced traversal memory by collecting only video paths, made directory
  symlink behavior explicit, and added real-FFmpeg integration tests and usage
  documentation.

## 1. Improve duplicate-match confidence

**Priority: High — do this before changing removal recommendations.**

### Why

- Fingerprints come from five fixed points at 10%–90% of runtime
  ([`compute_video_hashes`](src/videodup/__init__.py#L182)).
  Short edits, different cuts, title cards, black frames, or shared intros and
  outros can be missed or overrepresented by those samples.
- Pair similarity is the average distance of comparable frames
  ([`average_hash_distance`](src/videodup/__init__.py#L255)). A single
  substantially different sample can be masked by several close samples.
- A pair is considered a duplicate based on one configurable average-distance
  threshold. Synthetic controlled media can exercise known cases, but cannot
  establish general precision and recall for real-world libraries.

### Implemented and measured

- Added a generated labeled-media corpus with exact copies, resized
  transcodes, visibly changed content, and clips with shared endpoints but a
  different center. The current defaults produced 100% precision and recall
  on these controlled pairs.
- Added generated-media checks for remuxing, VFR, short clips, and non-zero
  timestamp offsets.
- Did not alter threshold or aggregation defaults: the synthetic corpus did
  not establish a need to change matching behavior. A larger representative
  corpus should precede such a change.
- Actual deletion is opt-in and requires a default-no confirmation after all
  selected paths are displayed. Confirming removes every non-keep member of
  each connected duplicate group, including transitive members.

### Validation

- Generated-media precision/recall checks and minimum-comparable-frame tests
  pass in `tests/test_ffmpeg_integration.py` and `tests/test_videodup.py`.

## 2. Benchmark and optimize frame extraction

**Priority: High — benchmarked; current strategy retained.**

### Why

For each fingerprinted video, the code starts one `ffmpeg` process but opens
the same file once per sample, with a separate input seek for each timestamp
([`compute_video_hashes`](src/videodup/__init__.py#L182)). This may be efficient
for some formats because it seeks near each sample, but can also incur repeated
open/seek/decode overhead. The best strategy depends on codec, duration,
storage, and seekability.

### Implemented and measured

- Added a reproducible seek-versus-decode-once benchmark script. On generated
  8s and 30s MPEG-4 clips, repeated three-run medians ranged from 0.055–0.069s
  for seeks vs 0.053–0.065s for decode-once (8s), and 0.055–0.072s vs
  0.055–0.073s (30s), with identical sampled pHashes.
- The small, inconsistent difference does not justify replacing the seek
  approach: decode-once processes the entire clip and could regress long
  videos. The application therefore retains its current extraction strategy.
- The benchmark accepts other available encoders and clip durations; network
  storage and a broader codec corpus remain useful future measurements.

### Validation

- Record per-video extraction time, total scan time, and sample success rate.
- Confirm each strategy samples the intended positions on formats with
  non-zero start times, variable frame rates, and long-GOP codecs.

## 3. Add bounded parallelism for probing and hashing

**Priority: Medium — implemented with a bounded default.**

### Why

The CLI now runs independent probing and fingerprinting through a bounded
worker pool. Concurrent FFmpeg processes can still contend for CPU, memory, or
storage, so the worker limit remains user-controlled.

### Implemented

- Added `--workers` (1–8, default 2); one worker selects the sequential path.
- Candidate videos are fingerprinted once per run, even when they appear in
  many candidate pairs. Pair and diagnostic output stays deterministic.
- Deferred persistent caching because the current benchmark does not establish
  that repeat-run savings justify cache invalidation complexity.

### Validation

- Unit tests cover bounded worker validation, deterministic parallel
  diagnostics, and one fingerprint per candidate video.

## 4. Make similarity and keep recommendations more explainable

**Priority: Medium — implemented without changing the keep ranking.**

### Why

The percentage is a hash-distance-derived heuristic, not a calibrated
probability. Keep selection remains lexicographic by pixel count, bitrate, and
file size; codec and stream-retention details should inform manual review.

### Implemented

- Reports now identify the hash score as a heuristic, include comparable
  sample counts and per-sample distances, and explain the first metric that
  decided each pair's keep candidate.
- Added codec, pixel format, and audio/subtitle track counts for manual review.
  These fields do not silently change the ranking, and bitrate estimates keep
  their `~` marker.
- Deletion is opt-in and default-no; the exact candidate paths are displayed
  before confirmation because the similarity groups are heuristic.

## 5. Improve large-library operability and media coverage

**Priority: Lower — implemented after the core work.**

### Why

The scanner now filters during tree traversal and sorts only video paths,
rather than materializing all descendant paths. It still retains video paths
and probed metadata for the run, which is needed for candidate comparison.

### Implemented

- Directory symlinks are not traversed; symlinks to regular video files are
  included. Unreadable/invalid media and traversal errors are reported.
- Added real-FFmpeg generated-media tests and README usage/limitations/
  safeguard documentation.
- Unit and FFmpeg integration tests verify default-no confirmation, removal
  of non-keep group members, and preservation of the keep candidate and
  unrelated media.

## Implementation order followed

1. Establish media-match confidence and conservatively preserve existing
   thresholds.
2. Benchmark frame extraction before changing FFmpeg sampling strategy.
3. Add bounded, deterministic parallelism.
4. Explain pair confidence and keep-candidate metadata.
5. Improve traversal behavior, integration coverage, and user documentation.
