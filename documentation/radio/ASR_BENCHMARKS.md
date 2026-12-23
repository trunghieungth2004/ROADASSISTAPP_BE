# Vietnamese ASR benchmark

## Goal

Compare compact Vietnamese ASR models for the Raspberry Pi 5 radio pipeline.
The Pi runs the small Zipformer tier; the local x86 runs the medium tier and is
the benchmark machine.

## Dataset

- Real VOV91 FM 91.0 radio audio from the Pi backlog.
- 21 fixed 60-second segments.
- Reference: PhoWhisper-small transcripts captured before the Zipformer
  deployment; retained as a fixed relative reference.
- All scores are relative to that reference, not human ground truth.
- Normalized Vietnamese CER/WER; punctuation, case and accents normalized.
- Local benchmark: four CPU threads.

## Results

| Model | Params | Local RTF | Pi RTF | WER | CER | Notes |
|---|---:|---:|---:|---:|---:|---|
| PhoWhisper-small CT2 | 244M | 5.68× | ~0.5× | 21.68% | 19.26% | 238 MB; legacy baseline |
| PhoWhisper-base CT2 | 74M | 30.03× | not run | 28.70% | 25.54% | 74 MB; faster, accuracy loss |
| PhoWhisper-medium CT2 | 769M | 3.56× | not run | 21.60% | 18.98% | 740 MB; no gain vs small |
| Zipformer-30M int8 | 30M | 70.86× | 9.64× | 17.77% | 15.80% | 33 MB; Pi tier; NC-ND |
| Zipformer-68M 70k int8 | 68M | 65.01× | not run | 17.77% | 15.47% | 74 MB; local tier; Apache-2.0 |
| Zipformer-68M 70k fp32 | 68M | 57.27× | not run | 17.78% | 15.50% | 258 MB; no gain over int8 |
| PhoWhisper-tiny CT2 | 39M | not run | not run | not run | not run | HF download blocked |
| Whisper.cpp small/base | 244M/74M | not run | not run | not run | not run | ARM runtime candidate |
| Wav2Vec2 Vietnamese base | ~95M | not run | not run | not run | not run | licence review required |

Zipformer Pi WER/CER on the same 21 segments was 17.80% / 15.85%, matching the
local result. Pi wall time was 107.29 seconds for 1,034.45 seconds of audio.

The WER/CER reference is the PhoWhisper-small benchmark transcript captured
before the Zipformer deployment, not human ground truth, so these numbers
measure agreement with that fixed reference and relative model quality. Manual
spot checks confirmed the Zipformer preserves traffic phrases and street names;
a human-labelled set is still the next step for absolute accuracy.

Location preservation on the 21-segment set, measured as gazetteer names present
in the reference that also appear in the hypothesis:

- PhoWhisper-small: 75 of 85 reference mentions = 88.2%
- Zipformer-30M: 75 of 85 = 88.2%
- Zipformer-68M int8: 72 of 85 = 84.7%
- Zipformer-68M fp32: 71 of 85 = 83.5%

Zipformer-30M matches the small model on location mentions while running about
9× faster on the Pi. It is the only tested model that sustains a live
60-second VOV91 source on the Pi 5.

PhoWhisper-medium was run at 4 and 8 threads on the same 21 segments:

| Threads | RTF | WER | CER |
|---:|---:|---:|---:|
| 4 | 3.56× | 21.60% | 18.98% |
| 8 | 4.05× | 21.67% | 19.07% |

It is essentially tied with PhoWhisper-small on this set, behind Zipformer on
17 of 21 segments and ahead on 3. It is 740 MB and about 14× slower than
Zipformer at four threads. Spot checks show Zipformer fixes medium errors such
as “hơi đau” for “hơi đông” and “ông lâm” for “long lâm”, while medium
occasionally fixes a Zipformer tail. Medium is useful as an offline second
opinion, not as the Pi live model. The reference-bias caveat applies here too:
the reference is small-model text, so medium is partly penalized for different
but valid wording.

The Apache-2.0 68M model was tested in int8 and full precision:

- **68M int8**: 65.01× local, 17.77% WER, 15.47% CER, 84.7% location recall.
- **68M fp32**: 57.27× local, 17.78% WER, 15.50% CER, 83.5% location recall.

The 68M int8 is a near-tie with the 30M model: same WER, slightly better CER,
but lower location recall and about 8% slower. Full precision adds no measurable
quality and is 3.5× larger. There is no ready Vietnamese Zipformer tier above
68M in sherpa format.

On the 187-file VOV91 archive (2.98 hours), the two models were also close:

- 30M: 67.1× realtime
- 68M int8: 63.2× realtime
- pairwise CER: 7.83% mean, 5.32% median
- pairwise word F1: 92.5% mean
- location Jaccard: 84.7%
- incident-keyword agreement: 182 of 187 segments

The 68M model is the Apache-licensed medium tier, not an accuracy upgrade over
the 30M small tier on this data.

The small-model WER is not zero because the benchmark processes full 60-second
audio while production uses silence-based 24-second chunks. The comparison is
still on identical audio and reference text.

## Decision

Use a tiered Zipformer family:

**Pi small tier — Zipformer-30M int8**

```env
ASR_BACKEND=sherpa
ASR_MODEL=/models/zipformer-vi-30m-int8
ASR_CPU_THREADS=4
```

On the Pi this is approximately **9.6× realtime** on four threads, enough to
drain the historical VOV91 backlog and keep up with one live 60-second source.
The model is CC-BY-NC-ND, which is acceptable for private non-commercial use
but not for redistributing modified weights.

**Local/backlog medium tier — Zipformer-68M 70k int8**

```env
ASR_BACKEND=sherpa
ASR_MODEL=/models/zipformer-vi-70k-int8
ASR_CPU_THREADS=8
```

This is Apache-2.0, runs at about **65× realtime** locally, and is a near-tie
with the 30M model on the VOV91 benchmark. It is the license-safe tier for
local, backlog, cloud, and shared deployments.

There is no ready Vietnamese Zipformer larger than 68M in sherpa format. The
full-precision 68M model adds no measurable accuracy over int8, so int8 is the
practical top tier.

## Pi 5 acceptance

Measured on 2026-12-11 UTC with the production VOV91/60-second source:

- All 298 exported backlog jobs finished `DONE`; zero failed.
- Queue after drain: 0 pending, 602 done, 81 music-skipped, 0 failed at the
  acceptance snapshot.
- Throughput during the drain: 248 to 596 completed jobs in about 45 minutes,
  roughly 7.7 segments per minute.
- Latest processed segment was about 45 seconds behind capture, so the live
  queue is flat rather than growing.
- Peak drain load: 82.5% CPU, load average 3.6, 3.0/8.0 GB RAM, 56.8 °C,
  fan 8,183 rpm, `throttled=0x0`, 47 GB free.
- A direct `/transcribe` check after the final rebuild returned lowercase
  Zipformer text and the expected traffic/location phrases.
- Publish queue ended at 0 pending, 0 failed. The 28 stale backlog items were
  closed as `stale_queue` audit entries with queue status `EXPIRED` instead of
  being sent as hours-old live flags; the freshness guard is
  `RADIO_PUBLISH_MAX_AGE_SECONDS` (default 1200) and UTC `heardAt` is preserved
  through the queue.

The backlog was first exported to the local x86. Once the Pi benchmark showed
9.64× realtime, the local one-off worker was stopped and the Pi drained the
remaining queue itself at about 7.7 segments per minute. The exported local copy
remains available as an archive; all 298 exported jobs are `DONE` on the Pi.

## Reproduction

The benchmark runners are `infra/radio/tools/asr_bench.py` for PhoWhisper and
`infra/radio/tools/sherpa_bench.py` for Zipformer. Model files are in
`models/zipformer-vi-30m-int8`, `models/zipformer-vi-70k-int8`, and
`models/zipformer-vi-70k-fp32`.

The manifest is a JSON list of `{segment, audio, reference, duration}` rows.
Audio is copied from the Pi backlog; `reference` is the production transcript
for the same segment. Keep the manifest and audio fixed when comparing models.

Zipformer:

```bash
cd infra/radio
docker run --rm \
  -v /tmp/opencode:/tmp/opencode \
  -v "$PWD/tools:/tools:ro" \
  -v "$PWD/models:/models:ro" \
  asr-bench:latest python /tools/sherpa_bench.py \
  --model-dir /models/zipformer-vi-70k-int8 \
  --manifest /tmp/opencode/asr-bench-manifest.json \
  --out /tmp/opencode/sherpa-68m-21.json \
  --threads 4
```

PhoWhisper:

```bash
cd infra/radio
docker run --rm \
  -v /tmp/opencode:/work \
  -v "$PWD/models:/models" \
  asr-bench:latest python /work/asr_bench.py \
  --manifest /work/asr-bench-manifest.json \
  --models /models --out /work/asr-bench-results.json \
  --threads 4 --beam 5
```

Copy `tools/asr_bench.py` into `/tmp/opencode` first, or mount this directory
and run `python /work/tools/asr_bench.py`. The Pi measurement is recorded in
the table above; the Pi benchmark container is not kept in production.

## Hotword contextual biasing (Zipformer-30M)

The selected Zipformer-30M model also supports sherpa-onnx contextual biasing
through `modified_beam_search`; no model change is required. The existing model
directory has `bpe.model` but not `bpe.vocab`, and `tokens.txt` uses uppercase
BPE pieces, so hotword phrases must be uppercase and punctuation-cleaned.

Export the vocabulary once with `sentencepiece`:

```bash
cd infra/radio
python tools/export_bpe_vocab.py   --bpe-model models/zipformer-vi-30m-int8/bpe.model   --output models/zipformer-vi-30m-int8/bpe.vocab
```

Generate a focused hotword list from the active gazetteer (no hand-maintained
name list):

```bash
python tools/build_hotwords.py   --db runtime/gazetteer/current/hcmc_gazetteer.sqlite   --output runtime/gazetteer/hotwords.txt   --limit 1200 --min-length 6 --max-df 20
```

`gazetteer_sync.py` refreshes `runtime/gazetteer/hotwords.txt` after a version
swap. The builder keeps traffic-relevant, non-generic canonical names, favors
bridges/tunnels/junctions/manual names and filters names that are not encodable
with the model BPE vocabulary when validated offline. Punctuation is replaced
by spaces and phrases are uppercased.

Runtime controls are opt-in:

```env
ASR_SHERPA_DECODING=greedy_search
ASR_SHERPA_HOTWORDS_FILE=
ASR_SHERPA_HOTWORDS_SCORE=1.5
ASR_SHERPA_MODELING_UNIT=bpe
ASR_SHERPA_BPE_VOCAB=
ASR_SHERPA_MAX_ACTIVE_PATHS=4
```

Setting `ASR_SHERPA_HOTWORDS_FILE=/data/gazetteer/hotwords.txt` switches the
recognizer to `modified_beam_search` automatically; `ASR_SHERPA_BPE_VOCAB`
defaults to `bpe.vocab` beside the model. The default remains
`greedy_search` because the hotword accuracy gate has not been shown to justify
the latency cost yet.

Pi 5 measurement on 8 failed 60-second radio segments (479.69 seconds of audio,
3 decoder threads):

| Configuration | Wall seconds | RTF | Notes |
|---|---:|---:|---|
| `greedy_search` | 21.94 | 21.86× | default |
| `modified_beam_search` + 1,200 hotwords | 27.73 | 17.30× | about 26% slower |

The hotword list loaded cleanly after uppercase/punctuation cleanup; before
cleanup the encoder rejected many lines containing `<unk>` pieces. Transcript
differences were mixed road-name swaps/fixes (for example An Sương/An Xương)
without a clear net location-recall gain on this small slice. The benchmark
runner now accepts `--hotwords-file`, `--hotwords-score`, `--modeling-unit`,
`--bpe-vocab` and `--max-active-paths`; use the full failed-audio export and
public ASR manifests for the final A/B gate before enabling the options in
production. Keep hotwords opt-in until location recall improves without a
general WER/CER or Pi latency/RSS regression.

## Chunked sherpa decoding and memory

`sherpa-onnx` keeps ONNX Runtime CPU arena allocations for the full input
length. A single 60-second Zipformer decode raised Pi RSS to ~1.84 GB with
1–2 threads and ~2.54 GB with 3 threads, then plateaued. Decoding the same
segments in silence-aligned chunks of at most 20 seconds
(`ASR_SHERPA_MAX_CHUNK_SECONDS`, with `ASR_SHERPA_MIN_CHUNK_SECONDS` and
`ASR_SHERPA_CHUNK_PAD_SECONDS`) reduced the arena to ~0.40 GB in the Pi test and kept the live radio
process around ~0.65 GB RSS with 2.5–4.5 s latency; set the max to `0` to
return to whole-segment decoding. Trailing chunks shorter than 0.5 seconds are
merged into the previous chunk and clips under 0.5 seconds are skipped, so
tiny decoder tails (such as the 0.015 s remainder of a 60.015 s segment)
cannot trigger ONNX `Invalid input shape` failures. The deployed Pi image
includes this guard and the regression tests cover 60.015 s and 40.01 s
segments.
