# SpatiaLite gazetteer and resolver

Scope is merged HCMC only: post-2025 TP. Hồ Chí Minh, including the former
HCMC, Bình Dương and Bà Rịa–Vũng Tàu areas, plus Côn Đảo. Firestore keeps
mutable operational data. The gazetteer is a read-only SQLite + SpatiaLite
database; there is no JSON fallback and no legacy resolver fallback.

## Two-system architecture

### System 1: radio node runtime

Applies to Pi, local and cloud radio hosts.

1. `infra/radio/tools/gazetteer_sync.py` downloads the versioned SQLite
   artifact and manifest, verifies SHA-256/size, validates schema/scope and
   atomically swaps `runtime/gazetteer/current`.
2. `infra/radio/app/geodb.py` opens the artifact read-only/immutable as
   `GazetteerDB`.
3. `infra/radio/app/remote_extract.py` matches normalized aliases and sends a
   compact sampled candidate payload to the backend extraction endpoint.
4. `GET /health` and `/health/summary` expose the active pipeline, path,
   schema/SpatiaLite versions, build/admin metadata, entry counts and resolver
   health.
5. `radiotop` displays `geo:SPATIALITE` and `res:SPATIALITE` in the header. The
   `I` pipeline dialog shows full gazetteer and resolver details. A JSON path
   or missing database is explicitly flagged (`LEGACY-CONFIG` or `ERROR`), not
   silently accepted.

### System 2: cloud build and resolver

1. `infra/radio/cloud/gazetteer/refresh.py` runs in the weekly Cloud Run job
   `radio-gazetteer-refresh`. It builds `hcmc_gazetteer.sqlite` with
   `scripts/build_spatialite.py`, validates it with
   `scripts/validate_spatialite.py`, and publishes the versioned artifact and
   spatialite-only manifest to GCS.
2. `infra/radio/cloud/resolver/` is the Python Cloud Run service
   `radio-geo-resolver`. It loads/caches the same SQLite artifact from GCS,
   verifies its digest, opens it read-only and serves `GET /health`,
   `POST /resolve` and `POST /candidates`.
3. Firebase Functions sends the extraction clue payload to `/resolve` and
   fails closed when the resolver rejects or is unavailable. There is no
   MapTiler or TypeScript resolver fallback for incident placement. The
   resolver runs scale-to-zero on Cloud Run (`minScale=0`, `maxScale=5`,
   30 s service timeout); Functions uses `RADIO_GEO_RESOLVER_TIMEOUT_MS=15000`
   so 5–10 s cold starts complete instead of being dropped as
   `resolver_error`.

Both systems share schema v3, spatial indexes, admin data/version, alias
statistics and the Python resolver in `infra/radio/app/resolver.py`. The
resolver also reads schema v1 and v2 artifacts during staged rollouts so a new
resolver revision can be deployed before the v3 artifact is promoted.

## Schema v3

All geometry is SRID 4326 with SpatiaLite spatial indexes on
`admin_areas.geometry`, `road_components.geometry`, `intersections.geometry`
and `anchors.geometry`.

- `schema_meta`: schema version (3), SpatiaLite version, build time, OSM
  source, admin version/sources, scope and row counts.
- `admin_areas`: current merged HCMC, 168 current ward/commune polygons and
  three historical province polygons (`HIST.VNM.SG`, `HIST.VNM.BD`,
  `HIST.VNM.BRVT`), validity dates, sources and licenses.
- `admin_aliases`: normalized locality aliases.
- `roads`: logical roads split by historical province scope. Same-name roads
  in old HCMC/Bình Dương/Bà Rịa–Vũng Tàu are separate rows with stable
  `entity_id` values, component spans, ambiguity/generic/manual flags,
  `traffic_relevant` and OSM `highway_class` provenance. Non-motor-traffic
  ways (footways, pedestrian streets, steps, paths, cycleways, private/no
  access ways, and non-road bridge/tunnel objects) are excluded at build time.
- `road_components`: full unsampled geometry, representative point, length,
  point count, stable `component_id`, primary ward, historical/admin scope,
  traffic metadata, `bridge`, `tunnel`, `layer`, `oneway` attributes and
  `road_component_admin_areas` membership.
- `road_topology`: materialized road-to-road physical intersection graph
  (`road_a_id`, `road_b_id`, `intersection_id`, OSM node and coordinates)
  derived from shared intersection nodes, geometric crossings and linked
  `intersection_roads`.
- `intersections`: shared OSM nodes, named junctions and derived geometric
  crossings, with stable `entity_id`, coordinates, admin areas, `derived` flag
  and participating roads in `intersection_roads`. Geometric crossings are
  detected from road segments in a spatial grid, consolidated within 15 m,
  merged with nearby OSM intersection nodes, and exclude bridge, tunnel and
  grade-separated (`layer != 0`) segments.
- `anchors`: expanded traffic-relevant POIs (markets, hospitals, schools and
  universities, bus stations, fuel, police, town halls, malls, parks/stadiums,
  rail/public-transport stations, aerodromes, rest/service areas, tolls,
  named industrial areas and tourism/historic sites) plus places, wards and
  manual pins, with stable `entity_id`, coordinates, aliases, `poi_class`,
  admin scope, traffic metadata and generic/manual flags. Manual alias/tag
  corrections remain operational data in `gazetteer_overrides.json`.
- `aliases`: normalized search aliases for roads, anchors and intersections,
  including generated number/abbreviation variants from `app/searchtext.py`,
  with data-driven `collision_count`, `document_frequency` and `idf_weight`.
  Matching ranks aliases by similarity, IDF and collision metadata and abstains
  on near-tied alias collisions instead of greedily selecting one candidate.

Outside-region QA cues are generated separately from OSM + admin boundaries
by `scripts/build_region_lexicon.py` into
`data/outside_region_lexicon.json` (and the Functions TS mirror); the file is
data-derived and excludes names present inside the merged-HCMC scope. No
hardcoded street/landmark exception lists are used by resolver logic.

Full geometry lives in SQLite. Candidate payloads sent to Gemini are sampled
only for compact transport and include stable entity/component IDs where the
name maps to one entity; the resolver alone owns canonical labels, IDs,
coordinates, kind and precision.

## Query normalization and fuzzy retrieval

`infra/radio/app/searchtext.py` provides shared Vietnamese query handling
without hardcoded place-name exceptions:

- diacritic-stripped normalization, generic abbreviations (`ql`, `tp`, `p`,
  `q`, `h`, `x`, `kp`, ...), attached abbreviations (`ql1a`), Vietnamese
  number words/digits and attached forms (`mot51` → `151`, `quoc lo mot a` →
  `quoc lo 1a`);
- light phonetic keys for common ASR confusions (`tr/ch`, `s/x`, `r/g`,
  `c/k/q`, `ng/n`, `ph/f`);
- RapidFuzz scoring when installed, with a standard-library fallback.

Exact normalized lookup remains primary. For short entity-like clues, the
gazetteer also retrieves fuzzy candidates from the alias index and combines
them with exact candidates by calibrated similarity (WRatio plus edit ratio,
with token-subset handling for dropped words). Fuzzy candidates are proposals
only: the resolver still applies all scope, locality, anchor, component,
traffic-eligibility and ambiguity constraints, and fuzzy-grounding requires a
high match score plus evidence grounding. Responses carry `matchMethod`,
`matchScore`, `matchMargin`, `collisionCount`, `matchAlias` and
`clueDecisions`; Gemini and Cloudflare share the same path and output
contract. The alias cache/index is lazy, so resolver warm-up stays bounded.

Duplicate-name streets are represented as one entity with per-component
admin scopes. When an anchor road itself has components spanning multiple
scopes and no locality clue is present, intersection anchoring uses all
anchor components rather than one disconnected duplicate intersection. When
both a near clue and a landmark clue are supplied, every candidate component
must satisfy both within the near-anchor radius; otherwise the resolver
abstains or rejects the mismatch instead of silently accepting one
duplicate location. This prevents a result such as central `Lê Lợi` being
snapped to a same-name intersection in another ward; backfill and overrides
remain the repair path for historical records.

## Build and validate

```bash
cd infra/radio
python3 -m venv .venv-gazetteer
.venv-gazetteer/bin/pip install -r scripts/requirements-gazetteer.txt
python3 scripts/build_admin_areas.py --output data/hcmc_admin_areas.json
PYTHON_BIN=.venv-gazetteer/bin/python bash scripts/build_geo.sh
.venv-gazetteer/bin/python scripts/build_region_lexicon.py
python3 scripts/validate_spatialite.py \
  --input data/hcmc_gazetteer.sqlite \
  --boundary data/hcmc_boundary.json \
  --min-entries 30000 --require-metadata --require-scope
```

`build_region_lexicon.py` regenerates the outside-region QA lexicon from the
same PBF, boundary and admin data and refreshes the Functions TS mirror.
Validation rejects traffic-ineligible roads, missing stable entity/component
IDs, stale alias statistics, unlinked intersection roads, missing v3 columns,
derived intersections with fewer than two linked roads and schema-version
mismatches in addition to the v1 geometry/scope/ambiguity checks. Generated
hotwords are refreshed by `tools/gazetteer_sync.py` into
`runtime/gazetteer/hotwords.txt` after a version swap.

`build_geo.sh` produces only `data/hcmc_gazetteer.sqlite`. The radio image,
cloud builder image and cloud resolver image install
`libsqlite3-mod-spatialite` on Debian bookworm and bundle the generated
lexicon. On a development host without the package, set
`SPATIALITE_EXTENSION_PATH` and `LD_LIBRARY_PATH` to a compatible
`mod_spatialite` build.

## Manifest and GCS layout

```text
gs://<project>-radio-gazetteer/gazetteer/
  versions/<version>/
    hcmc_gazetteer.sqlite
    validation.json
    manifest.json
  current/manifest.json
```

Manifest schema version 3:

- `format: "spatialite"` only; JSON manifests are rejected by sync and resolver
- `artifactUrl`, `artifactSha256`, `artifactBytes` point at SQLite
- `spatialite` descriptor with URL, SHA-256, bytes, schema/SpatiaLite versions,
  counts
- `generatedAt`, OSM URL/MD5, admin version/sources, licenses, counts,
  ambiguity ratio and validation URL
- no `json`/`jsonUrl`/`jsonSha256` fields

The job reads `GAZETTEER_PUBLISH_CURRENT` (set via
`RADIO_GAZETTEER_PUBLISH_CURRENT` when installing/updating the job with
`cloud/gazetteer/setup.sh`): `0` stages a version without changing
`current/manifest.json`; `1` promotes it after artifacts are verified and
nodes are prepared.

## Clue extraction and resolution

Gemini and Cloudflare extraction schemas include:

- `nearText`: `gần`, `cạnh`, `ngay chân`, `trước`, `sau`, `đối diện` anchors.
- `directionText`: travel direction/destination (for example
  `hướng đi Tây Ninh`); never reported as the incident point.
- `localityText`: ward, district, province or historical province names.

All clue fields must be supported by `evidenceQuote` or its immediate
sentence. Ungrounded model clues are cleared and deterministic Vietnamese cue
parsing from that window is the backup.

Resolver order:

1. Validate quote in transcript and reject outside-region cues.
2. Ground clues, parse deterministic backups, resolve locality through
   `admin_areas`/`admin_aliases`, filter road components by admin scope.
3. Resolve the road/anchor name via normalized variants, then fuzzy alias
   candidates for short corrupted clues; load all components for the resolved
   name and keep match provenance.
4. `fromText`/`toText`: snap shared intersections when available, otherwise
   project anchor geometry onto the full polyline and take the midpoint along
   the projected interval (`segment` or `intersection`).
5. `nearText`/`landmarkText`: resolve landmark, road or junction anchors,
   snap intersections or project tightly onto the component
   (`near`/`intersection`).
6. `directionText`: destination point may rank components only; it is never
   the reported point. Long unanchored roads remain rejected.
7. Reject weak/tied candidates, alias-collision ties and spread-out
   intersection ambiguity; return ambiguity metadata with accepted
   `intersection`, `segment`, `near`, `direction` or `component` precision.
8. Return resolver-owned canonical label plus `entityId`, `componentId`,
   `kind`, `trafficRelevant`, `resolverVersion`, structural metadata and
   `matchMethod`/`matchScore`/`matchMargin`/`collisionCount`. Gemini/Cloudflare
   extraction only returns clues or candidate IDs; both providers pass through
   the identical post-validation and resolver path.

Publish gate and projection:

- Functions publish rejects and logs structural quarantine reasons
  (`traffic_ineligible`, `missing_entity_id`, `missing_component_id`,
  `missing_label`, `missing_kind`, `non_road_kind`, `missing_precision`,
  `invalid_precision`) before publishing.
- Functions/Pi dedupe and watch clustering compare component/entity identity
  first, falling back to labels only for legacy records without identity.
- Pi `IncidentStore` stores a `quarantined` state plus `quarantineReason` for
  records that fail the structural resolver gate (`resolverVersion` ≥ 2), and
  projection/audit surfaces those states.

## Runtime checks, replay and backfill

```bash
cd infra/radio
.venv-gazetteer/bin/python -m pytest tests -q
.venv-gazetteer/bin/python tools/replay_resolver.py \
  --db data/hcmc_gazetteer.sqlite --origin archive
.venv-gazetteer/bin/python tools/backfill_ledger.py \
  --db data/hcmc_gazetteer.sqlite --output runtime/audit/backfill-preview.json
.venv-gazetteer/bin/python tools/backfill_ledger.py \
  --db data/hcmc_gazetteer.sqlite --apply
```

Replay reports accepted/rejected counts, reasons, precision distribution, drift
buckets, label changes, entity/component coverage and resolver versions without
mutating runtime state. Backfill re-resolves the retained ledger through the
same resolver, writes a backup before `--apply`, updates canonical structural
metadata and marks rejected/wrong records for quarantine. It also treats
`location-overrides.json` as authoritative: reject overrides are never
auto-resolved (`override_reject`), relocate overrides keep exact human
coordinates and align structural IDs from the override point
(`method: override`), and keep overrides preserve the reviewed point/label
instead of snapping to another feature. `audit_daily.py` reports both the
recent window and full-ledger invariants, including cross-scope outlier
clusters, backfill methods and override alignment failures.

## Evaluation harness

`tools/eval_accuracy.py` provides frozen, offline baselines without API calls:

```bash
cd infra/radio
python3 tools/eval_accuracy.py --modes overrides --output /tmp/overrides.json
python3 tools/eval_accuracy.py --modes fuzzy --fuzzy-samples 60 --output /tmp/fuzzy.json
python3 tools/eval_accuracy.py --modes archive --output /tmp/archive.json
python3 tools/eval_accuracy.py --modes overrides --address-dataset /path/addresses.jsonl
python3 tools/eval_accuracy.py --modes overrides --asr-results /path/asr-results.json
```

The override mode is the operational gold suite (81 human decisions); fuzzy is
a deterministic synthetic corruption suite over unambiguous gazetteer aliases
(delete, transpose, substitute, phonetic, token drop/swap, number word); archive
replays the existing transcript/ledger archive; optional address and ASR
adapters score public dataset files when supplied locally. Public datasets are
not bundled with the runtime.

`tools/nightly_eval.py` (via `tools/nightly_eval.sh`) runs the same offline overrides, archive and fuzzy
suites against a temporary read-only snapshot, adds coverage/queue/fallback/
resolver-integrity checks, records `runtime/audit/eval-daily.json` and
`eval-history.jsonl`, and is scheduled by `radio-eval.timer` at 02:30
Asia/Ho_Chi_Minh. It never publishes or mutates production records; reports
are exposed through `GET /audit/evaluation` and the radiotop Evaluation tab.

Reference baseline with the v2 artifact: override alignment improved from
18/81 before authoritative override handling to 81/81 after backfill; the
420-query synthetic corruption suite reached 91.9% top-1 / 96.2% top-5
retrieval (the pre-fuzzy exact matcher hit 5.7% correct and chose a wrong
partial alias 53.6% of the time). Token-drop remains the weakest slice because
many numbered alleys share the remaining tokens; resolver ambiguity abstention
is intentional there. The v3 artifact was validated with schema v3, increased
POI anchors (8,162 → 9,685) and alias variants (67,685 → 125,590) with zero
outside-boundary components and zero orphan aliases.

## Known limitations

- Scope is merged HCMC only; national sharding is not implemented.
- Admin polygons are simplified. Historical province polygons use
  geoBoundaries ADM1 with Côn Đảo added from COD-AB. Border mismatches can fall
  back to merged HCMC admin scope.
- OSM-derived coverage limits: missing/renamed roads, limited manual
  overrides, geometric crossing consolidation is approximate (~15 m) and
  excludes bridge/tunnel/layer crossings, POI coverage depends on mapped OSM
  tags, no turn restrictions or lane-level routing semantics, and
  clipping/component-chaining approximations. Component bridge/tunnel/layer/
  oneway metadata is aggregated per road group where chained pieces mix tags.
- Resolver limitations: deterministic Vietnamese parsing is conservative;
  fuzzy retrieval is candidate generation only and remains weakest for
  ambiguous token-drop aliases with many similar numbered alleys; grounding and
  ambiguity rules reject uncertain incidents; direction-only clues do not
  localize long unanchored roads; locality aliases are merged-HCMC scoped.
  Replay of the legacy archive has lower acceptance because old records lack
  the new clue fields. Fuzzy matching uses RapidFuzz when installed in the
  resolver image and a slower standard-library fallback otherwise.
- SpatiaLite-only operation is fail-closed: missing/corrupt database, invalid
  manifest, checksum failure or sync failure stops startup or rejects sync. No
  JSON fallback exists. Deployment requires staging SQLite and per-node atomic
  cutover; rollback relies on backups/previous release artifacts during rollout.
- Cloud resolver limits: cold starts download about 85 MB from GCS;
  min-instances=0 adds latency; single region; resolver outages reject
  incidents; OIDC/shared-secret auth and IAM are required.
- Platform limits: native `mod_spatialite` must be present in amd64 and arm64
  images; database size is about 85 MB; sync runs in the maintenance window;
  GCS bucket is public-read with OSM/COD-AB/geoBoundaries attribution.
- Teardown limits: `scripts/teardown.sh` and `cleanup_legacy_geo.py` are
  dry-run by default; `--apply` and `--purge` are explicit; shared Firestore,
  Storage, Functions and Artifact Registry resources are kept unless selected;
  source files are never deleted automatically.

## Legacy pipeline retirement

The legacy JSON gazetteer, segment index, TS resolver, MapTiler incident
fallback and legacy manifest fields are removed from active build/runtime
code. The legacy pipeline is documented here only as retired and removable via
explicit teardown; it is never a runtime option.

## Deployment plan

1. Preflight: run Python, TS, TUI, container and replay checks; run
   `tools/eval_accuracy.py` baselines; back up GCS, Pi/local/cloud runtime,
   `.env`, Functions revision and image digests.
2. Build/publish cloud builder/resolver images; run the v3 gazetteer job with
   `RADIO_GAZETTEER_PUBLISH_CURRENT=0` to stage SQLite, validation and
   manifest without moving `current`.
3. Deploy `radio-geo-resolver` against the staged v3 manifest (temporary
   versioned manifest URL) while schema-v1/v2 compatibility remains intact;
   verify `/health` reports schema 3, authenticated `/resolve` returns
   `entityId`/`componentId`/`resolverVersion` and match provenance, and
   ambiguity rejects.
4. Cut over each node during maintenance:
   - back up current release/runtime/ledger
   - deploy new radio image/config first (resolver reads schema v1/v2 during
     stage)
   - download/validate staged v3 SQLite (`gazetteer_sync.py --stage-only`) and
     atomically switch `current` symlink; verify `hotwords.txt` refresh
   - verify `/health` reports schema 3 and `geo:SPATIALITE`
   - run replay and backfill preview, then `backfill_ledger.py --apply`,
     restart radio, inspect override alignment/quarantine/outliers and rollback
     old image + previous symlink only if validation fails.
5. Promote the verified v3 manifest to `current/manifest.json` and redeploy
   `radio-geo-resolver` against the current URL; verify health/IAM/secret and
   sync dry-run/update behavior on each node.
6. Deploy Functions using the resolver-only contract; verify extraction,
   Cloudflare fallback parity, match provenance, structural quarantine,
   entity-aware dedupe and no legacy resolver/MapTiler logs.
7. Keep backups/GCS versions through the observation window before legacy
   artifact cleanup.

## Master teardown

`scripts/teardown.sh` is dry-run by default and delegates to existing
component teardown scripts:

```bash
scripts/teardown.sh --dry-run
scripts/teardown.sh --only resolver --apply
scripts/teardown.sh --only gazetteer --apply
scripts/teardown.sh --only legacy-gazetteer --scope all --apply
scripts/teardown.sh --only sqlite-gazetteer --scope all --apply
scripts/teardown.sh --only radio --scope local --apply
scripts/teardown.sh --only radio --scope cloud --apply
scripts/teardown.sh --only engine --apply
```

Options: `--only engine|radio|gazetteer|resolver|legacy-gazetteer|sqlite-gazetteer|watch-tiles|gateway|all`,
`--scope local|pi|cloud|all`, `--purge` for radio data disks/models/env and
resolver secret deletion, `--include-shared` to relax default shared-resource
retention. Cloud GCS artifact removals are printed as explicit commands for
operator approval; shared Firestore, Storage, Functions and Artifact Registry
resources are kept unless explicitly torn down. Pi teardown steps that need
interactive SSH confirmation are printed rather than executed remotely.
`cleanup_legacy_geo.py` supports `dry-run`, `cleanup-legacy`,
`teardown-legacy`, `teardown-sqlite`, `teardown-all` with `--apply`/`--force`.

Pi cloud/radio removal: `RADIO_SSH_TARGET=<user@host> bash infra/radio/setup.sh -remove`
or `RADIO_PURGE=on` for full decommission; uninstall sync timer with
`sudo bash <radio-root>/tools/install_gazetteer_sync.sh --root <radio-root> --uninstall`.
Cloud gazetteer job/scheduler: `infra/radio/cloud/gazetteer/setup.sh remove`.
Cloud resolver: `infra/radio/cloud/resolver/setup.sh remove` (secret deletion
with `--purge`).
