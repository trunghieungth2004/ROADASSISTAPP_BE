# Caching

The backend uses two caching layers: **per-namespace in-process LRU caches** (`utils/cacheManager`, disabled during tests) for hot reads, and a **persistent Firestore route cache** (`routing_cache` collection) for Valhalla results. Both are keyed deterministically; all caches start empty on cold start, and the LRU layer is not shared across function instances.

## Mechanics

Everything in-process is backed by `utils/cacheManager` + `utils/cache.ts` (lru-cache). Each namespace is a lazily created LRU bounded **both** ways:

| Bound | Default | Purpose |
|-------|---------|---------|
| `maxSize` (bytes) | per namespace, see table below | real memory ceiling |
| `max` (entries) | 5000 shared safety net | prevents unbounded counts of tiny entries |

- Entry size is measured with `sizeOf`: strings/objects via `JSON.stringify` byte length, arrays/maps/sets recursively.
- Eviction is LRU; `updateAgeOnGet` keeps hot entries alive within their TTL window; `allowStale: false`.
- `cacheManager.wrap(fn, {namespace, keyFn})` wraps a read function: on a miss it calls `fn` and stores the result **only if it is not `undefined`**. Thrown errors (including 400/404) are never cached. Most readers pass a custom `keyFn`; the default is `JSON.stringify(args)`.
- Concurrent misses on the same key share a single execution: an in-flight map per namespace holds the pending promise, so a burst of identical reads runs `fn` once. `invalidate(key)` / `invalidateAll()` also drop the in-flight entry, so an invalidated key can never resolve into the cache from a stale flight.
- Wrapped functions expose `.invalidate(key)` / `.invalidateAll()`.
- When `CACHE_ENABLED=false` (both planned test suites will set this), `get`/`set` become no-ops, so `wrap` behaves as a plain passthrough — tests stay deterministic without special handling.

TTLs and byte caps are env-overridable per namespace:

```
CACHE_ENABLED=false
CACHE_TTL_<NAMESPACE>_MS        e.g. CACHE_TTL_FLAG_MS=5000
CACHE_MAX_SIZE_<NAMESPACE>_MB   e.g. CACHE_MAX_SIZE_FLAG_MB=8
```

## Namespaces

| Namespace | Cached data | Lives in | TTL | Cap | Invalidation |
|-----------|-------------|----------|-----|-----|--------------|
| `user` | user doc per `userId` for auth checks (`requireAuth`), `getOneUser`, `getAllUser` (`__all__`) | `middleware/auth.ts`, `service/userService.ts` | 30 s | 3 MB | key-level: register clears `__all__`; role/status updates clear the target key + `__all__`; trust updates clear the target key |
| `vehicleProfile` | profile list per `userId` | `service/vehicleProfileService.ts` | 30 s | 3 MB | key-level (`userId`) on profile create and ride-config add |
| `landmark` | near-search per `lat,lng,radius` (with computed `distance`) | `service/landmarkService.ts` | 120 s | 2 MB | wholesale on landmark create (`matchNearby` reuses the near-search cache) |
| `flag` | near-search per `lat,lng,radius` | `service/flagService.ts` | 10 s | 4 MB | key-level (`flagId`) on confirm/moderate/expire; wholesale on flag create |
| `savedPlace` | saved-place list per `userId` | `service/savedPlaceService.ts` | 30 s | 2 MB | key-level (`userId`) on save, relabel, remove |
| `savedRoute` | saved-route list per `userId`; one route per `userId:routeId` | `service/savedRouteService.ts` | 30 s | 2 MB | key-level on save, rename, delete (both keys) |
| `provider` | operator's own providers per `userId` | `service/providerService.ts` | 30 s | 2 MB | key-level (`userId`) on create; wholesale on update/review/suspend/restore |
| `shop` | provider near-search per rounded `lat,lng,kind,radius,accepting,open,class,limit` + minute bucket | `service/providerService.ts` | 120 s | 2 MB | wholesale on provider create/update/review/suspend/restore and on rating submit; also cleared from `dispatchService` when a tow's `accepting` flips |
| `providersSearch` | provider name-search per rounded `lat,lng,query,class,radius,limit` + minute bucket | `service/providerService.ts` | 30 s | 2 MB | wholesale on provider create/update/review/suspend/restore |
| `dispatch` | caller's tickets per `userId`; nearby pending per `userId,lat,lng,radius,type,limit` | `service/dispatchService.ts` | 10 s | 4 MB | wholesale on create, status change, accept, decline, work-order edit, destination edit |

Only the `routing` (10 s / 8 MB) default in `cacheManager` is currently reserved — routing persistence lives in Firestore (below). Only reads whose arguments fully determine the result are wrapped. The `shop` and `providersSearch` keys bucket `now` by minute: `openNow`/`closesInMinutes` are time-derived, so an unbucketed clock would serve stale open-state for the whole TTL.

## Invalidation model

The rule is blunt by design: **a write clears either its exact cache key or its whole namespace** (a namespace clear is cheap at these sizes).

Notable behaviors:

- **Flag votes**: `confirmFlag` deletes only that flag's near-key; the updated vote count is returned directly in the response, so voters never read stale counts.
- **Auth cache**: `requireAuth` reads through the `user` namespace, so role/status changes propagate within 30 s at most — and all three user mutations eagerly delete the affected keys, making propagation immediate in practice.

## Persistent route cache (Firestore)

`POST /routes` does not use the in-process LRU. It uses the `routing_cache` collection as a durable cache (`repository/routingCacheRepository.ts`, consumed by `service/routingService.ts`):

- Key: origin/dest rounded to 5 decimals plus width bucket plus costing, e.g. `10.76262,106.66017:10.77584,106.70194:MEDIUM:motor_scooter` (stops-joined form when stops are present). Pre-costing keys (`...:MEDIUM` without the costing suffix) never hit and re-solve once, then persist under the new form. Car and scooter requests for the same OD solve and cache separately by design.
- Hit returns the full payload `{cached: true, routes: [...]}` without touching Valhalla.
- Miss calls Valhalla (`motor_scooter`, or `auto` for car-class `vehicleType`; no width params — the engine is width-agnostic), persists `{originLat/Lng, destLat/Lng, widthBucket, costing, routes, cachedAt, expiresAt}`, and returns `{cached: false, routes: [...]}`. Stop-less misses store up to 3 base routes; pre-alternatives single-route entries are still readable (legacy read). The bucket only scopes the width gate that runs after the solve, so different buckets may share the same base geometry.
- Geometry is stored JSON-stringified: GeoJSON coordinates are nested arrays, which Firestore flattens — the service reparses on read.
- Degenerate entries are ignored on read: a stored route whose geometry has fewer than two coordinates (a same-point trip written before this guard existed) never serves a hit, so the miss path re-solves and overwrites the doc — a poisoned key self-heals instead of replaying a one-point `LineString`.
- TTL: `expiresAt = cachedAt + ROUTING_CACHE_TTL_SECONDS` (default 30 days, env-overridable). `findExisting` treats expired entries as misses; the miss path overwrites the same doc, so growth is bounded by the key space with no sweeper. Docs written before `expiresAt` existed (legacy) are treated as valid; corrupt `expiresAt` values are treated as expired so they self-heal on next read.
- Tile-version invalidation: `sweepData` refreshes `routing_meta/tiles` (`tilesetLastModified`, `checkedAt`, `error`) from Valhalla `/status` `tileset_last_modified` every 30 minutes with a 5 s timeout and auth headers; failures leave the previous timestamp intact. Each cache lookup reads that metadata doc and treats an entry whose `cachedAt` predates the active tile timestamp (5 s clock tolerance) as a miss, overwriting it after re-solving. No Valhalla request is added to the cache-hit path; missing metadata or a status failure fails open to the cached route, and legacy entries without a valid `cachedAt` remain valid.

### Hazard feedback loop

`POST /routes` never serves a route that crosses an active road hazard, on cache hit *or* miss: after resolving the geometry, `service/closureService.findBlocking` checks it against `FLOOD`, `OBSTRUCTION`, and `ACCIDENT` flags in `"2"` (Confirmed) / `"3"` (Locked) status near the route's bounding box (same 9-cell `geoCell` near-search as flags; polyline-vs-circle hit test in `utils/geo`). A hit re-solves through Valhalla with the blocking circles as `exclude_polygons` and returns `source: "detour"`; only an unavoidable block (endpoint inside a zone, still-blocked after the widened retry) returns `409` with the blocking zones instead of the route.

Because the check runs live on every request, **no cache invalidation is needed**: confirming a hazard blocks the next request, and removing it — `POST /flags/unflag` by the reporter, admin moderation, or the per-type TTL sweep (ACCIDENT 1h, FLOOD 6h, OBSTRUCTION 3h) — unblocks the next request automatically. Impact radius defaults per type (`FLOOD` 200 m, `OBSTRUCTION`/`ACCIDENT` 100 m; overridable per flag via `radiusMeters` at creation).

### Engine economics: cost-per-request posture

The routing engine (self-hosted Valhalla) runs **scale-to-zero** — no `min-instances`, billed per request (~$0.5–1.5/mo at trial scale, Artifact Registry storage included). The cache is what makes this viable: the engine is only touched on `routing_cache` misses, and OD pairs saturate quickly at low user counts, so cold boots are rare. Two knobs support the posture: `ROUTING_CACHE_TTL_SECONDS` (default 30 d; prod recommendation 90 d to stretch warmth) and the three-attempt Valhalla fetch retry (15 s timeout, 250/500 ms backoff), which absorbs short restarts and connection resets; engine `400` limit errors map to client `400`, no-path to `404`. Detour re-solves also hit the engine but stay uncached by design — negligible at this volume; natively-grown detours replaced the old multi-call via-probing loop, so per-incident engine calls dropped from ~10–20 to ≤3.

### Decision record: why Firestore, not Redis (option A)

Evaluated 2026-09: move the route cache to Redis (Memorystore) vs. keep Firestore and fix the two gaps (no expiry, dropped ETA on hits).

- Memorystore (`asia-southeast1`): Basic 1 GiB ≈ $36/mo, Standard (HA) ≈ $47/mo, **plus** a Serverless VPC Access connector (~$18–45/mo) required for gen2 functions — **≈ $55–90/mo fixed, at zero traffic**. Basic tier is also ephemeral: a node restart wipes the cache.
- Firestore at current scale: route lookups fit the free tier (50k reads / 20k writes per day) → **≈ $0/mo**. Even 10M lookups/mo ≈ $3–6. Break-even with Memorystore needs ~100M+ ops/mo.
- Cheaper Redis variants (Upstash free tier, Redis Enterprise from $5/mo) exist but add an external dependency for no gain at this scale.

Decision: keep Firestore (option A) with TTL + full-response caching in place. Revisit Redis only if p99 route latency at volume becomes the constraint — never for cost.

## Memory budget

Worst case if every in-process namespace maxes out simultaneously: 3 + 3 + 4 + 2 + 8 + 4 + 2 + 2 + 2 + 2 + 2 + 4 = **~38 MiB** against a 512 MiB function allocation. Realistic steady state is far lower (short TTLs, small payloads).

## Testing behavior

The planned suites run with `CACHE_ENABLED=false` (`test/setup/unit.ts`, `test/setup/integration.ts`): `wrap` passes through, `get`/`set` are inert, and `del` still clears whatever exists — so cache assertions never leak between tests.

## Scheduled functions

Three Cloud Scheduler jobs, all `asia-southeast1`, all 256 MiB / 120 s timeout.
None has emulator coverage; all are billed invocations.

| Function | Schedule | Sweeps | Notes |
|----------|----------|--------|-------|
| `sweepDispatch` | every 5 min | acceptance SLA rebroadcasts (`dispatchService.sweepDispatchSla`), 2-minute unfix-grace continuations (`dispatchService.sweepUnfixGrace`), stale walk-ins (`dispatchService.sweepStaleWalkIns`), late tows, overdue mobile-tow offers, expired shop quotes (`dispatchService.sweepExpiredQuotes`), expired delay holds (`dispatchService.sweepExpiredHolds`), unpaid payment reminders (`paymentReminderService.sweepPaymentReminders`), and booking reminders/no-shows (`bookingService.sweepBookings`) | exact booking reminders are also enqueued as Cloud Tasks at `reminder.reminderAt`; the sweep is the fallback if a task is lost. Delay holds clear 15 minutes after their ETA. Each sweep is isolated so one failure does not skip the rest |
| `sweepMaintenance` | every 15 min | warranty rework cleanup (`warrantyService.sweepWarrantyRebooks`), expired chats (`chatService.expireChats`), and stale provider presence (`userService.sweepStalePresence`) | slower lifecycle cleanup |
| `sweepData` | every 30 min | flags past TTL (`flagService.expireFlags`), expired `active_routes` rows (`routingService.sweepActiveRoutes`), expired routing-cache rows, and expired `engine_logs` rows | garbage collection only; no user-facing latency |

Unpaid payment reminders are scheduled 30 minutes after a payable close, then
+6 hours, then +24 hours; paid or zero-amount tickets are cleared on the next
sweep. `POST /routes/sweep` (admin) runs the active-route sweep on demand and
is retained for manual purges.
