# VideoDup Improvement Roadmap

This roadmap is based on the current implementation in
[`src/videodup/__init__.py`](src/videodup/__init__.py) and its unit tests in
[`tests/test_videodup.py`](tests/test_videodup.py). It prioritizes trustworthy
duplicate recommendations first, followed by measured performance improvements.
It is a proposal only; no application code has been changed.

## 1. Improve duplicate-match confidence

**Priority: High — do this before changing removal recommendations.**

### Why

- Fingerprints come from five fixed points at 10%–90% of runtime
  ([`compute_video_hashes`](src/videodup/__init__.py#L159)).
  Short edits, different cuts, title cards, black frames, or shared intros and
  outros can be missed or overrepresented by those samples.
- Pair similarity is the average distance of comparable frames
  ([`average_hash_distance`](src/videodup/__init__.py#L210)). A single
  substantially different sample can be masked by several close samples.
- A pair is considered a duplicate based on one configurable average-distance
  threshold. The test suite checks matching and missing samples, but does not
  establish precision and recall on actual media.

### Proposed work

1. Build a small, labeled media corpus covering exact copies, remuxes,
   re-encodes, resized videos, near-duplicates with edits, shared
   intros/outros, variable-frame-rate media, and short/long clips.
2. Measure false-positive and false-negative rates for the existing sampling
   positions and threshold.
3. If the corpus shows weaknesses, compare adaptive or scene-aware sampling
   and robust per-frame aggregation against the current fixed samples and
   arithmetic mean. Keep the minimum-comparable-frame guard.
4. Preserve conservative removal behavior: do not infer that every member of
   a connected duplicate group matches the best-quality file. The current code
   only marks files directly matched to the selected keep candidate for the
   interactive removal script; retain that safeguard.

### Validation

- Add focused tests for the observed failure modes and boundary conditions.
- Report precision/recall on the labeled corpus, and require no regression in
  the agreed false-positive rate before changing defaults.

## 2. Benchmark and optimize frame extraction

**Priority: High — likely the largest per-video cost.**

### Why

For each fingerprinted video, the code starts one `ffmpeg` process but opens
the same file once per sample, with a separate input seek for each timestamp
([`compute_video_hashes`](src/videodup/__init__.py#L159)). This may be efficient
for some formats because it seeks near each sample, but can also incur repeated
open/seek/decode overhead. The best strategy depends on codec, duration,
storage, and seekability.

### Proposed work

1. Measure elapsed time and failure rate for frame extraction on representative
   codecs, file sizes, local/network storage, and durations.
2. Benchmark the current multi-input seek strategy against alternatives such
   as decoding once and selecting frames, or grouping nearby seeks. Compare
   both speed and the actual sampled frames; do not trade away timestamp
   correctness for a faster command.
3. Keep the best measured strategy, and make extraction performance
   reproducible with a small benchmark corpus rather than assumptions about
   FFmpeg behavior.

### Validation

- Record per-video extraction time, total scan time, and sample success rate.
- Confirm each strategy samples the intended positions on formats with
  non-zero start times, variable frame rates, and long-GOP codecs.

## 3. Add bounded parallelism for probing and hashing

**Priority: Medium — pursue after establishing a baseline.**

### Why

`collect_videos` probes files sequentially, and the CLI computes fingerprints
sequentially as candidate pairs are visited
([`collect_videos`](src/videodup/__init__.py#L224), [`main`](src/videodup/__init__.py#L350)).
Large libraries can spend substantial time waiting on independent FFmpeg
processes. Hashes are cached during a run, so each participating video is
fingerprinted at most once; preserve that property.

### Proposed work

1. Profile time spent in filesystem traversal, `ffprobe`, frame extraction,
   hashing, and pair comparisons to identify the actual bottleneck.
2. If subprocess work dominates, add a configurable or conservative bounded
   worker limit for independent probes and fingerprints. Avoid launching one
   FFmpeg process per pair: work should remain deduplicated per video.
3. Keep output deterministic, cap concurrent disk/CPU use, and surface
   per-file failures rather than losing them in worker results.
4. Consider persistent fingerprint caching only if repeated-run profiling
   justifies it. Cache invalidation must account for file changes and the
   fingerprint configuration (including FFmpeg/hash behavior).

### Validation

- Compare sequential and bounded runs on the same corpus for identical
  duplicate pairs and recommendations.
- Measure wall-clock improvement, peak resource use, and behavior when a
  subprocess fails or times out.

## 4. Make similarity and keep recommendations more explainable

**Priority: Medium — improve user trust before adding automation.**

### Why

The report presents the complement of an average 64-bit hash distance as
“Similarity” and chooses a keep candidate lexicographically by resolution,
bitrate, then file size
([`choose_keep`](src/videodup/__init__.py#L251), [`main`](src/videodup/__init__.py#L350)).
That score is only a heuristic: estimated bitrates are marked, but codec,
frame rate, bit depth, audio/subtitle streams, and other quality or
preservation considerations are not part of the decision.

### Proposed work

- Label the current percentage as a hash-distance-derived score, or report
  per-sample distances and the number of comparable samples so users do not
  mistake it for a calibrated probability.
- Explain the keep-selection criteria and clearly distinguish measured from
  estimated metadata.
- Evaluate additional stream/quality metadata before changing the keep
  heuristic. Keep the result as a suggestion requiring review; do not make
  deletion automatic.

### Validation

- Add report tests for missing samples and estimated metadata.
- Check recommendations against labeled examples where resolution, bitrate,
  or retained streams disagree, and document the intended tie-breaking policy.

## 5. Improve large-library operability and media coverage

**Priority: Lower — address after core matching and throughput.**

### Why

The scanner sorts and materializes every descendant path before filtering
([`collect_videos`](src/videodup/__init__.py#L224)). This can consume
unnecessary memory in very large directory trees. Current tests primarily
mock `ffprobe`/FFmpeg and validate individual logic, rather than exercising
real media end to end. The project README is currently empty.

### Proposed work

- Profile traversal memory and time on large trees; if material, filter during
  traversal and preserve deterministic result ordering where user-visible.
- Specify how symbolic links and unreadable files should be handled, then add
  tests for that behavior.
- Add a concise README covering installation, FFmpeg/FFprobe requirements,
  usage, matching limitations, and the interactive removal-script safeguard.
- Add a small end-to-end test using generated or checked-in redistributable
  media fixtures, while keeping most unit tests independent of FFmpeg.

### Validation

- Measure scan time and peak memory on a synthetic large tree.
- Run the end-to-end test with the supported FFmpeg environment and verify
  that the CLI reports duplicates without deleting files.

## Suggested implementation order

1. Establish the labeled-media accuracy baseline and address any high-impact
   false matches or misses.
2. Benchmark frame extraction, then select an extraction strategy based on
   measured accuracy and runtime.
3. Add bounded concurrency if profiling shows subprocess time dominates.
4. Improve report semantics and keep-candidate explanations.
5. Address large-tree behavior, integration coverage, and user documentation.
