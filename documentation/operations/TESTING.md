# Testing

Backend tested with **Jest** across two tiers — 105 unit suites (1265 tests) and 25 integration suites (216 tests), all green:

- **Unit tests** — mocked Firestore, run offline, no credentials needed.
- **Integration tests** — real Firestore + Auth emulators, exercise the full request lifecycle.

## How to run

```bash
cd functions
npm test                    # unit tests only (mocked db)
npm run test:integration    # integration tests (starts/stops the emulators automatically)
npm run test:all            # both tiers sequentially
npm test -- <file>          # single unit test file
npm run test:integration -- <file>  # single integration test file
npm test -- --watch         # re-run on change
```

The `firebase.json` predeploy hook runs `lint` + `build` + `test:all` before every deploy, so `firebase deploy --only functions` **will fail and abort** if any test is red.

> Do not pre-start the emulators before `test:integration` — the script starts its own instances with `--project test-project` and kills them afterwards. A manually started set (default project) causes cross-project Auth failures that look like real test failures.

## Radio Python tests

```bash
cd infra/radio
python3 -m pytest tests
cd tools/radiotop && PYTHONPATH=. python3 -m pytest tests
cd ../../../valhalla && python3 -m pytest tests
cd tools/routetop && PYTHONPATH=.:.. python3 -m pytest tests
cd ../../../fan
python3 -m venv fantop/.venv
fantop/.venv/bin/pip install -q -r fantop/requirements.txt
fantop/.venv/bin/python -m unittest discover -s tests -v
python3 -m unittest discover -s ../watch-tiles/tests -v
cd ../watch-tiles/tools/watchtop && ./run --help >/dev/null
.venv/bin/python -m unittest discover -s tests -v
```

Pytest covers 333 radio tests (42 skipped) for queue UTC/expiry/batching and
terminal-failure `finished_at`, queue-DB coverage accounting including
skipped/failed segments and transcript fallback, sherpa tiny-tail chunk
merging and sub-0.5 s clip guarding, nightly evaluation snapshot/read-only/
verdict/baseline regression tests including new-versus-historical queue
failure delta, failure categories and baseline skip, evaluation
API/staleness/health-summary tests, worker publish filtering and music skip
fail-open, music-gate `/score`
cache/watchdog/freshness, gate regression fixtures, cluster diameter cap,
incremental projection equivalence and cursor queries, capture fallback/url
refresh, backup/restore sanitization, health monitor thresholds,
merged-HCMC candidate span clamping, and non-resolver error attribution; the
Jest radio resolver/resilience suites add 15 s timeout default/override
coverage, Cloudflare confidence parity, Gemini 429 retry, quota circuit
open/skip and circuit telemetry tests. The
radiotop suite adds 47 client/UI tests including focus, Enter
detail/dialogs, empty states, worker-music window errors, equal-height
capture-exit rows, retention thresholds, Evaluation tab KPI/checks/detail/
history/badge with new-failure cards and new-vs-historical examples, provider
Gemini circuit display and evaluation client auth.
The standalone fan suite adds 27 tests for curve
steps, fixed/override modes, API validation, sysfs PWM, tach
startup/recovery, fail-safe status, official Pi fan telemetry and fantop
focus/curve editing UI. The routing tools suite adds 11 tests for tile
sync/rollback, health audit/coverage/retention, bearer scoping and remote
telemetry; routetop adds 16 formatting/UI tests including route detail, logs
focus, stale tiles and probe-error surfacing.

### Watch map tile sync tests

Watch-tiles health uses `pi/watch_audit.py` and the same unit install
(`WATCH_TILES_SYSTEMD_SCOPE=user` on the current Pi); run it manually with
`python3 pi/watch_audit.py --root ... --manifest-url ...`.

Master TUI: `cd infra/mastertop && ./run --help && .venv/bin/python -m unittest discover -s tests -v` covers grouped/shared CLI options (`--tz-offset`, `--ssh-host`/`--ssh-key`, `--fan-url`, `--watch-root`, `--watch-refresh`), rejection of removed duplicate flags, tab switching/cycling, plain numeric tab prefixes, focus defaults and preservation, Enter incident/route/fan/preview opening, dialog focus restore, modal guards, symbol badges only (no telemetry detail), responsive widths, lazy active-pane lifecycle, empty states, and aggregate `--once` output; the four standalone TUI suites still run through their original wrappers.

`infra/watch-tiles/tools/watchtop/tests/test_watchtop.py` covers status
badges, tile counts, stale/error states, heartbeat versus update age, failed
check warnings, health-audit latest/history fields, token-file reading,
enriched latest pull/manifest/bundle/check metadata, host/Pi resources fields,
shared fan attachment for master Watch resources, real verify pass/fail, local
tile reads, batched SSH tile reads, viewport geometry, half-block viewport
rendering, async status/sync/verify/logs, and full-viewport preview
pan/zoom/theme/missing tiles. UI tests require Textual, Rich, and Pillow and
are skipped by a bare system Python that lacks them; the `./run --help` step
above creates the `.venv` used for the full suite.

`infra/watch-tiles/tests/test_watch_tiles_sync.py` covers manifest install,
current symlink swap, unchanged-version heartbeat update without swapping,
checksum failure preserving the previous version, unsafe bundle path
rejection, tile-count validation, and keeping two versions. Radio tests also
cover candidate payload caps, retryable/permanent extraction errors, removed
cooldown suppression, capture exit reasons, windowed music errors, source
capture-gap checks, and multi-scope duplicate-street anchors. Run with:

```bash
python3 -m unittest discover -s infra/watch-tiles/tests -v
```

## Structure

```
functions/
├── jest config (in package.json "jest")     ← unit test config (test/unit only)
├── jest.integration.config.js               ← integration test config
└── test/
    ├── setup/
    │   ├── unit.ts              ← jest.mock('config/firebase'), CACHE_ENABLED=false
    │   └── integration.ts       ← emulator host env vars, CACHE_ENABLED=false
    ├── utils/
    │   ├── stubs.ts             ← stubRequireAuth/Role (unit) + integration variants
    │   ├── app.ts               ← buildUnitApp(), buildIntegrationApp() — all 29 route modules wired
    │   └── seed.ts              ← cleanAll + per-collection seed helpers
    │   └── valhalla.ts          ← trip/alternates fixtures for the engine wire tests
    ├── unit/
    │   ├── utils/geo.test.ts
    │   ├── utils/cache.test.ts
    │   ├── utils/cacheManager.test.ts
    │   ├── utils/sanitize.test.ts
    │   ├── utils/valhalla.test.ts
    │   ├── validation/schemas.test.ts
    │   ├── middleware/auth.test.ts
    │   ├── service/
    │       ├── userService.test.ts
    │       ├── roleService.test.ts
    │       ├── vehicleProfileService.test.ts
    │       ├── flagService.test.ts
    │       ├── landmarkService.test.ts
    │       ├── placesService.test.ts
    │       ├── savedPlaceService.test.ts
    │       ├── savedRouteService.test.ts
    │       ├── routing/
    │       │   ├── getRoute.test.ts
    │       │   ├── alternatives.test.ts
    │       ├── detour.test.ts
    │       ├── corridor.test.ts
    │       └── widthGate.test.ts
    │       ├── closureService.test.ts
    │       ├── providerService.test.ts
    │       ├── docs.test.ts
    │       ├── dispatch/            ← create/read/transition/destination/tow/accept/board/shop/push suites
    │       ├── ratingService.test.ts
    │       └── taskQueueService.test.ts
    │   └── repository/
    │       ├── dispatchRepository.test.ts
    │       ├── fcmTokenRepository.test.ts
    │       ├── providerLocationRepository.test.ts
    │       ├── routingCacheRepository.test.ts
    │       └── userRepository.test.ts
    │   └── index/
    │       ├── clientIpKey.test.ts
    │       └── cors.test.ts
    ├── integration/
    │   ├── auth.test.ts
    │   ├── cors.test.ts
    │   ├── rateLimit.test.ts
    │   ├── user.test.ts
    │   ├── role.test.ts
    │   ├── status.test.ts
    │   ├── vehicleProfile.test.ts
    │   ├── flag.test.ts
    │   ├── landmark.test.ts
    │   ├── places.test.ts
    │   ├── savedPlace.test.ts
    │   ├── savedRoute.test.ts
    │   ├── routing.test.ts
    │   ├── routingAlternatives.test.ts
    │   ├── routingDetour.test.ts
    │   ├── provider.test.ts
    │   ├── dispatch.test.ts
    │   ├── ratings.test.ts
    │   └── validation.test.ts
    ├── reporters/
    │   └── markdownReporter.js
    └── ../test-report/            ← gitignored output: junit.xml, latest-result.md
```

### test/setup/

| File | Purpose |
|------|---------|
| `unit.ts` | `jest.mock('../../config/firebase')` — chainable Firestore stub (`db` proxy, `auth` with `createUser`/`updateUser`/`verifyIdToken`, `Timestamp`, `FieldValue`). Sets `GCLOUD_PROJECT`, `ALLOWED_ORIGINS`, `VALHALLA_URL`, and `CACHE_ENABLED=false` (disables the in-memory cache so mock-call assertions stay deterministic). Loaded as `setupFiles` by the unit Jest config. |
| `integration.ts` | Sets `WRITE_LIMIT_DISABLED=true` (rate-limit tests re-enable it), `FIRESTORE_EMULATOR_HOST=localhost:8081`, `FIREBASE_AUTH_EMULATOR_HOST=localhost:9099` (**bare host, no scheme** — the Admin SDK misparses a full URL), `STORAGE_EMULATOR_HOST`, `GCLOUD_PROJECT=test-project`, `ALLOWED_ORIGINS=https://roadassistapp-c2e37.web.app` (for the CORS preflight suite), and `CACHE_ENABLED=false` (fresh seeded data must never be served from cache) so `firebase-admin` connects to the local emulators instead of production. Loaded as `setupFiles` by the integration Jest config. |

### test/utils/

| File | Purpose |
|------|---------|
| `stubs.ts` | Four auth stubs: `stubRequireAuth`/`stubRequireRole` (unit — ignore request, set admin defaults) and `integrationRequireAuth`/`integrationRequireRole` (read `Authorization: Bearer <uid>`, load that uid's `users` doc for `userRole`, 401/404/403 otherwise — mirroring production; stub bearers are raw uids, while `integration/auth.test.ts` uses real emulator-minted JWTs against the real middleware). |
| `app.ts` | `buildUnitApp()` — Express app with all 29 route module files wired with unit stubs + `validate` middleware + error handler. `buildIntegrationApp()` — same but with integration stubs. |
| `seed.ts` | Firestore seed helpers: `cleanAll()` (top-level collections plus `vehicle_profiles`/`ride_configs` subcollections), `cleanCollection(name)`, `seedUser()`, `seedRole()`, `seedProfile()`, `seedRideConfig()`, `seedSegment()`, `seedFlag()`, `seedLandmark()`, `seedShop()`, `seedTicket()`, `seedRoute()`. |

### test/unit/

Each file mocks its own repositories with `jest.mock()` and asserts service-layer business rules (status codes, error messages). No Firebase connection required.

| File | What it asserts |
|------|-----------------|
| `validation/schemas.test.ts` | Every endpoint schema: valid sample passes; missing required field fails; lat/lng ranges enforced; enums enforced; unknown fields stripped; `getRoute` stops (≤10, valid coords) + `vehicleType`; dispatch assist flow samples (vehicle, free-form destination); rating samples; provider create kind-conditionals (TOW needs plate+type, SHOP forbids them), report/suspend/restore/location samples. |
| `utils/cache.test.ts` | `createCache` get/set/del/clear/TTL-expiry, `sizeOf` measurements, `parseTtl` fallbacks. |
| `utils/cacheManager.test.ts` | Passthrough when disabled; hit/invalidate/invalidateAll when enabled. |
| `utils/sanitize.test.ts` | Trims strings, strips control chars, recurses into arrays/objects. |
| `service/userService.test.ts` | Self role/status change 400, unknown target 404, register defaults (role `"2"`, status `"1"`), cache invalidation, Auth disable sync, active-vehicle persistence, admin `updateServices` grant/revoke, non-admin 403. |
| `service/roleService.test.ts` | Role list passthrough, user mapping resolution, unseeded-collection fallback. |
| `service/vehicleProfileService.test.ts` | Unknown user/profile 404 paths, create (incl. `CAR`/`VAN`/`TRUCK`) and ride-config writes. |
| `service/flagService.test.ts` | Signed net-score voting (one switchable vote per rider, `voteDirection` in responses): confirm flip to `"2"` at +3, trust-weighted votes, deny reject to `"5"` at −3, confirmed demote to `"1"` at −3, no push on reject/demote, `"3"` short-circuit, TTL selection per type, near-search code filter, radius passthrough, flag covering an own saved-route destination/place → 409 (no create), far-away flag allowed, unflag owner/403/`"3"`-400/gone-404, expiry, push enqueue on consensus flip + admin confirm (skipped below threshold / on reject). |
| `utils/geo.test.ts` | Geohash round-trip, haversine, bounds, radius/segment math, Turf hit-test (centered hit, far miss, boundary + sorting, fully-contained route, malformed coords/zones, single-point/empty/null), cell coverage. |
| `service/landmarkService.test.ts` | 0.7 cosine threshold accept/reject, dimension mismatch, empty-embedding skip. |
| `service/placesService.test.ts` | Directory search merges active providers before landmarks (PENDING/DENIED hidden), prefix scoping, short-query rejection. |
| `service/savedPlaceService.test.ts` | Save create, coord-dedupe label update, per-user list, stranger-unsave rejection. |
| `service/savedRouteService.test.ts` | Save stores geometry, geometry-less rejection, summaries omit geometry, ownership gating on read/rename/delete. |
| `service/routing/getRoute.test.ts` | Bucket mapping, engine request shape (ordered locations, no exclusions on clean routes, no width params), stops-aware cache key (legacy key when empty), cache-hit short-circuit (engine untouched), cached duplicate geometries collapsed to one route, multi-stop single route (no `alternates`), blocked routes return soft-blocked with `hazards` instead of 409, `active_routes` touch on every 200, engine 500/404 propagation, car `vehicleType` solves with `auto` costing under a `WIDE:auto` key. `postRoutes` is module-mocked; wire behavior lives in `utils/valhalla.test.ts`. |
| `service/routing/alternatives.test.ts` | `alternates: 4` on stop-less requests (up to 5 options), top-level `alternates[].trip` parsing, unusable alternates skipped, blocked alternatives get their own detour attempt, failed detours keep the raw route with `hazards`, width-blocked alternatives dropped, blocked primary falls back to a safe alternative then to soft-blocked primary, legacy single-route cache read. |
| `service/routing/detour.test.ts` | Hazard block → detour (`source: "detour"` + `hazards`, detour never cached), chained retries reuse true reported radii, exhausted detour → soft-blocked with `hazards`, newly crossed zones chained into the exclusion set on the next attempt (up to 4 attempts / 8 zones), cascade of 3 fresh zones on a two-point request → steered shortest-clean win (≤5 engine calls, pre-chain single ring on the steered call), multi-stop detour preserves stop order, stop/destination inside a zone → named 409 (`EndpointBlockedError`), over-distance detour → soft-blocked. |
| `service/routing/corridor.test.ts` | Shortest-duration clean anchor wins (≤3 candidate solves), every anchor lands outside all zones, >150 m from both controls, and within 0.15–0.85 axis progress, all-dirty candidates → null, empty cluster → null with no engine call. |
| `service/routing/widthGate.test.ts` | Narrow segment → 409 after 2 attempts, width polygons in the detour request, compatible/unknown/far pass, skipped without width, hazard wins over width. |
| `service/closureService.test.ts` | Empty geometry short-circuit, confirmed-flood hit + 200 m default, obstruction/accident hits + 100 m type defaults, locked-status blocking, per-flag radius override, non-blocking filter (suggested/expired/rejected/far), distance sorting. |
| `utils/valhalla.test.ts` | `postRoutes` defaults to `motor_scooter` and sends `auto` when requested (`400` beyond `VALHALLA_AUTO_MAX_DISTANCE`), sends `alternates: 2` for 3-option stop-less requests and omits it for multi-point requests, skips alternates without a usable shape, drops alternates with geometry identical to the primary, `costingForVehicle`/`isCarVehicle` mapping, `dedupeRoutes` keeps first/preserves order/tolerates unparseable geometry, `postRoute`/`decodePolyline6`/`circleToRing` behavior. |
| `utils/watchTiles.test.ts` | Explicit `WATCH_TILES_URL` + `WATCH_TILES_AUTH_TOKEN` required, no routing-credential fallback, theme/coordinate validation, bearer header on tile requests, 404→null, upstream 502, abort mapping, manifest parsing/validation. |
| `service/providerService.test.ts` | Unknown user 404, shop create (no license needed, `PENDING` review) + one-per-kind 409, tow create (plate shape, duplicate plate 409, `ref.create` race guard), DENIED re-apply allowed (both kinds), operator-only update + stranger 403, location move (lat+lng together), near hides non-active/suspended, review approve/deny + lost-race no-op + non-admin 403, report dedupe 409 + non-active 400, suspend/restore + live-row clear, live-location ping (on-duty only). |
| `service/taskQueueService.test.ts` | Idle when disabled / non-blocking type / missing config (no client constructed), dedup task name + OIDC body when enabled, `ALREADY_EXISTS` → enqueued, other errors fail open, dispatch queue targeting + body. |
| `service/ratingService.test.ts` | Target/score validation, unknown ticket 404, unresolved-ticket 400, rider→assigned SHOP + ticket `helperRating`, rider→destination shop, operator→rider + ticket `riderRating`, stranger 403, resubmit updates instead of duplicating, by-ticket read (rider/operator pass, stranger 403). |
| `service/pushService.test.ts` | Skipped when FCM off / unknown / non-blocking flag (no send), live geometry re-match notifies only crossing routes, dead-token prune, own-push ping (disabled/missing/send+prune). |
| `service/dispatchEta.test.ts` | Estimator secure-plus-drive math (minute rounding, five-blocks, loaded leg, routing failure), ETA refresh endpoint (restamp, stranger 403, disengaged 400). |
| `middleware/auth.test.ts` | Missing/malformed token 401, unknown uid 404, role gating 401/403/pass. |

### test/integration/

Each file is **self-contained** — owns its own `beforeAll`/`afterAll` that cleans Firestore and seeds exactly the data it needs. Tests within a file are sequential (create → read → update). Files run independently with no cross-file state dependencies.

Run against the Firestore + Auth emulators. Requests carry `Authorization: Bearer <uid>` (the stub resolves identity/role from the seeded `users` doc; bodies carry only resource fields — identity comes from the header). Each test file imports `buildIntegrationApp` from `test/utils/app.ts` and seed functions from `test/utils/seed.ts`. `POST /routes` tests mock `fetch` (no Valhalla in CI).

| File | Tests |
|------|-------|
| `auth.test.ts` | Real middleware + emulator-minted ID tokens: missing/forged 401, inactive 403, rider/admin matrix |
| `user.test.ts` | POST register 201 + defaults, POST one, unknown 404, POST all (admin), PUT role/trust/status, self-change 400, admin service grant/revoke, non-admin 403 |
| `role.test.ts` | POST all (seeded mapping), POST user (caller mapping), unknown 404, missing token 401 |
| `status.test.ts` | POST /statuses returns groups sorted by order, missing token 401 |
| `vehicleProfile.test.ts` | POST create 201, POST all, POST rideConfig 201, unknown profile 404 |
| `flag.test.ts` | POST create 201 + code `"1"` (+ `radiusMeters` roundtrip), POST confirm ×3 → code `"2"`, POST deny ×3 → code `"5"` (dropped from near), confirm→deny switch applies the double-weight delta, confirmed flag demoted to `"1"` at −3, POST near excludes codes `"4"`/`"5"`, PUT moderate (admin), POST expire, POST unflag (owner removes, non-owner 403, `"3"` 400, unknown 404) |
| `landmark.test.ts` | POST create 201, POST near with distance, POST match accept/reject |
| `places.test.ts` | POST search merges providers before landmarks, prefix-scoped, short query 400, missing token 401 |
| `savedPlace.test.ts` | POST save 201 + coord-dedupe label update, POST saved lists mine, POST unsave deletes mine / rejects strangers' |
| `savedRoute.test.ts` | POST save stores route, geometry-less 400, legacy via/hazards ignored (stripped, not stored), POST saved lists summaries without geometry and hides others', POST saved/one + PUT rename + POST unsave are owner-only |
| `routing.test.ts` | POST route miss → `routes[0].source: valhalla` + persisted, repeat → `cached: true`, confirmed flood → 200 soft-blocked with `hazards` on the cached route, fresh blockage → `source: detour` + `hazards` (no `via`), flood removed → 200 again, stops routed in order as `locations` (single route), >10 stops → 400, narrower segment + width → 409 width-block, Valhalla down → 500, car `vehicleType` solves with `auto` costing |
| `routingAlternatives.test.ts` | Clean two-point route → 3 options (`alternates: 4` on the wire), hazard-blocked alternative gets its own detour, blocked primary falls back to a safe alternative, fully-blocked set returns soft-blocked with `hazards` |
| `routingDetour.test.ts` | Fresh blockage detoured, long route detoured around mid-line hazards, reporter's own suggested flag detours while other riders get a warning |
| `push.test.ts` | POST register 201 + 5-token cap + dedupe, cross-owner steal, missing token 400, POST unregister true/false, POST deliver 403 without queue header, deliver skipped with FCM off, POST /push/ping disabled report, POST /routes writes the `active_routes` doc |
| `provider.test.ts` | POST create 201 (SHOP and TOW both pending review), duplicate-kind 409, plate normalization, near + kind filter + pending hidden, pending list + review approve/deny + lost-race no-op, availability toggle + accepting-only exclusion, report file 201 + dedupe 409 + bad reason 400, suspend hides from offers/search + restore, live-location ping (on-duty only) + off-duty 403, kind-conditionals 400, non-admin 403, unauthenticated 401 |
| `ratings.test.ts` | TOW→accept→resolve flow, unknown ticket 404, rider→SHOP + operator→rider ratings, out-of-range 400 |
| `validation.test.ts` | Bad lat/lng, bad enum, missing userId, unknown-field stripping |

## How the mock works

`test/setup/unit.ts` calls `jest.mock('../../config/firebase')` before any test module loads. The mock returns a `Proxy`-based chainable stub (`db.collection().where().doc().get()`) so repository methods can be called without a real Firestore connection. Unit tests that need precise error paths additionally `jest.mock` individual repository modules to drive specific success/failure responses.

## How integration tests work

`test/setup/integration.ts` sets the emulator host env vars so `firebase-admin` connects to the local Firestore (8081) and Auth (9099) emulators. The Auth emulator makes `POST /users/register` (`auth.createUser`) and `PUT /users/status` (`auth.updateUser`) exercise the real code paths. Each integration test file uses `buildIntegrationApp()` which creates a real Express app with stubbed auth middleware. The `npm run test:integration` script uses `firebase emulators:exec` to start the Firestore/Auth/Storage emulators and tear them down automatically after Jest completes. Firestore uses port 8081 to avoid collisions with common local port-8080 services.

## Emulator gotchas (learned building this)

- `FIREBASE_AUTH_EMULATOR_HOST` must be a **bare `host:port`** (`localhost:9099`). With an `http://` scheme the Admin SDK resolves hostname `http` and fails with `ENOTFOUND`.
- Firestore rejects **nested arrays** — GeoJSON `coordinates` are stored JSON-stringified in `routing_cache` and parsed back on read.
- Firestore `in` queries are **exact matches**, not prefix matches — near-searches match on the truncated `geoCell` field, not the full-precision `geoHash`.
- `set()`/`update()` reject **`undefined` values** — optional fields are normalized to `null` (repos) or stripped (patch builders) before writing.
- Never leave a manually started emulator running: the `test:integration` script starts its own, and a stale instance on the same ports serves old Auth state (e.g. duplicate-email 500s on register).

## Test reports

Every run writes its result to `functions/test-report/` (gitignored):

- `junit.xml` / `integration-junit.xml` — JUnit XML for CI/automation.
- `latest-result.md` — human-readable summary.

```bash
cat functions/test-report/latest-result.md
```

## Adding a test

- **New endpoint / schema change:** update `test/unit/validation/schemas.test.ts` and add an integration test in the appropriate domain file.
- **New service business rule:** add a `test/unit/service/<service>.test.ts` — mock repositories and assert thrown `statusCode`.
- **New util:** add cases to the matching `test/unit/utils/*.test.ts`.
- **New domain:** create `test/integration/<domain>.test.ts` following the existing pattern — import `buildIntegrationApp` and seed helpers, set up `beforeAll`/`afterAll`, write self-contained tests.
