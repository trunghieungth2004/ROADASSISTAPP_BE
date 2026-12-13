# YAMNet music-filter audit

The Pi uses Coral YAMNet as a pre-ASR filter. It scores each 60-second queue
segment and marks a job `SKIPPED` when the music fraction is at least 0.95 and
the maximum Speech score is below 0.20. This audit checks whether that rule is
safe to run as an enforced filter, not just a shadow score.

## Snapshot

Audit window: 2026-12-11 09:48 to 2026-12-13 15:30 Asia/Ho_Chi_Minh.

| Metric | Value |
|---|---:|
| Scored segments | 3,378 |
| Music-only detections | 679 |
| Jobs actually skipped | 653 |
| Music-only jobs that reached ASR | 26 |
| Skip rate of music-only detections | 96.17% |
| Scoring errors | 0 |
| Coral inference p95 | about 2.3 ms per window |

The 3,378 scored segments are mostly speech. The filter is conservative: it
only removes segments that are music for almost the whole minute and have
almost no speech.

## Speech and hazard check

Across the 653 skipped segments, the stored YAMNet top classes were:

- 71,636 windows `Music`
- 61 windows `Speech`
- 48 windows `Silence`
- 36 windows `Chant`
- 28 windows `Singing`

The speech windows are 0.085% of the skipped windows. No skipped segment had a
Speech score at or above the 0.20 keep threshold. The maximum hazard-feature
scores in skipped segments were siren 0.332, horn 0.148, crash 0.148 and
traffic noise 0.043. Those are sparse sound effects inside music, not a
traffic report; no skipped segment had traffic-noise evidence.

The queue confirms the 26 live leaks: 653 music-only jobs are `SKIPPED` and 26
are `DONE`. Every one of the 26 `DONE` transcripts was written after YAMNet
scored the segment. The cause is the claim race, not a bad music
classification.

Two additional historical transcripts belong to music-only rows that are now
`SKIPPED`, but those transcripts predate their YAMNet scores. They are not live
filter failures.

## Claim race

The ASR worker claimed live jobs after a 3-second grace. The gate polled every
2 seconds, so an unlucky poll could arrive after the worker had already marked
the job `RUNNING`. The old gate then set `skipped=1` in its own ledger even
when its queue update changed zero rows, which made the miss look like a skip.

The fix has three parts:

- poll the queue every second
- wait 8 seconds before the ASR worker claims a new live job
- count `skipped` only when the queue row was actually changed, and expose
  `missed` in `/health`

The defaults and setup write `RADIO_MUSIC_INTERVAL=1` and
`RADIO_JOB_CLAIM_GRACE_SECONDS=8`.

## Applied verification

The gate image was rebuilt and the radio and gate containers were recreated on
2026-12-13 at 15:35 Asia/Ho_Chi_Minh. The new environment is active:

- `RADIO_MUSIC_INTERVAL=1`
- `RADIO_JOB_CLAIM_GRACE_SECONDS=8`
- gate mode `skip`, Coral online, zero errors

Immediately after the restart the gate reported 3,401 scored segments, 686
music-only, 660 skipped and 26 historical misses. The 26 are the old claim-race
rows; the startup reconciliation moved them out of the skipped count. A new
music segment was scored and skipped, the radio queue drained to zero, and no
new miss appeared in the following segments.

## Reproduce

Run the read-only audit against a node:

```bash
cd infra/radio
python3 tools/yamnet_filter_audit.py \
  --state runtime/music-gate/state.db \
  --queue runtime/queue.db \
  --transcripts runtime/transcripts \
  --output runtime/audit/yamnet-filter.json
```

The report separates actual skips, queue-status mismatches, transcripts
written after scoring, skipped hazard features, and skipped top classes.

## Verdict

YAMNet is accurate enough to keep as an enforced music filter on the Pi. It
does not remove speech or traffic content in this window. The remaining work
is closing the claim race so the 3.8% of music-only detections that still
reach ASR are filtered too.
