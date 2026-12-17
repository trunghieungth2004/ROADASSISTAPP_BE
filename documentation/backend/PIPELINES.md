# Pipelines

Event pipelines that connect reports, routing, dispatch and payments to
notifications and engine work.

- [Hazard push](#hazard-push-pipeline)
- [Dispatch push](#dispatch-push-pipeline)
- [SePay payments](#sepay-payment-pipeline)
- [Routing](#routing-pipeline)
- [Radio hazard ingestion](#radio-hazard-pipeline)

## Hazard push pipeline

Push notifications (FCM) for riders whose live route is crossed by a newly reported or newly blocking hazard. Direct-to-token delivery — no topics. Full mechanics below; endpoint shapes live in [API → Push](../api/API.md#push); the mobile implementation contract lives in the app's `documentation/PUSH.md`.

```
flagService: fresh report ("1" Suggested) or flag newly blocks ("2" Confirmed / "3" Locked, blocking type)
        │
        │ enqueueHazardPush(flagId, type, status)   [CLOUD_TASKS_ENABLED]
        ▼
┌───────────────────────────────┐
│  Cloud Tasks (hazard-push)    │  queue: hazard-push (asia-southeast1)
│  task: hazard-<flagId>-       │  deterministic name → retries dedupe
│         <status>              │  OIDC token as TASK_INVOKER_EMAIL
└───────────────┬───────────────┘
                │ POST /push/deliver {flagId}
                │ double gate: X-Push-Secret, then X-CloudTasks-QueueName (else 403),
                │ mounted before the rate limiter
                ▼
┌───────────────────────────────┐
│  pushService.deliverHazardPush│  [FCM_ENABLED]
│  1. flag still pushable?      │  type ∈ BLOCKING_TYPES, status "1"/"2"/"3"
│  2. active routes near flag   │  active_routes geoCells array-contains-any
│  3. geometry still crosses?   │  Turf lineStringHitsCircles re-match
│  4. sendEach ≤500-token       │  notification + data payload per device
│     chunks, prune dead tokens │
└───────────────┬───────────────┘
                ▼
        rider device (FCM notification)
```

### Enqueue triggers

A push fans out at two points in a flag's life, blocking types (`FLOOD`, `OBSTRUCTION`, `ACCIDENT`) only:

| Event | Status pushed | Enqueued from |
|---|---|---|
| Fresh report | `"1"` Suggested | `flagService.createFlag` |
| Consensus confirm (net +3) | `"2"` Confirmed | `castSignedFlagVote` |
| Admin moderate to confirmed/locked | `"2"` / `"3"` | `moderateFlag` |

Task IDs are `hazard-<flagId>-<status>`, so the report push and the later confirm push are distinct jobs — one flag can notify twice. Deny, reject, demote, and unflag enqueue nothing. `service/taskQueueService.ts` loads `@google-cloud/tasks` (pinned **v4.1.0** — v5+ is ESM-only and breaks the CJS build) via dynamic `import()` with a structural client type. Enqueue **fails open**: any error (including missing queue / `NOT_FOUND`) logs and returns `{enqueued: false}` — the flag request always succeeds.

### Delivery

`service/pushService.ts` (`deliverHazardPush`, via `POST /push/deliver`):

1. Reload the flag; skip (`{skipped: true}`) when FCM is off or the flag is no longer pushable (type/status re-checked at send time, so a flag that changed state between enqueue and delivery is skipped, not mis-sent).
2. Impact radius from `radiusFor` (`closureService.BLOCKING_RADIUS_METERS`: `FLOOD` 200 m, `OBSTRUCTION`/`ACCIDENT` 100 m).
3. Find candidate `active_routes` near the flag (`geoCells` `array-contains-any`), parse each stored geometry, and re-match with `lineStringHitsCircles` — only routes that still cross the zone are notified. The reporter is excluded from targets.
4. Resolve tokens from `fcm_tokens` per matched user; `messaging.sendEach` in ≤500-token chunks. Each device gets a notification plus data (shape below).
5. Prune dead tokens (`messaging/registration-token-not-registered`, `messaging/invalid-registration-token`) via `removeTokens`.

Returns `{delivered, skipped}`. Cloud Tasks retries automatically on 5xx — the flag request never waits on delivery.

### Message shape

Notification (tray-visible, app killed or backgrounded):

- title: `Road hazard on your route`
- body: `<TYPE> reported ahead — tap to view` for `"1"`, `<TYPE> confirmed ahead — tap to view` for `"2"`/`"3"`
- Android: high priority, `hazard` channel, default sound

Data (in-app handling, all strings): `flagId`, `type`, `status`, `lat`, `lng`, `radiusMeters`.

Targeting covers route planners and navigators alike — anyone whose `active_routes` geometry still intersects the flag circle.

### Client behavior

Tokens are native FCM registration tokens (never Expo push tokens, so the Admin-SDK path works unchanged), registered on login and removed on logout. Foreground receipts and tray taps share one deduped handler: the route screen refreshes pins plus a silent no-fit route refetch (hazard count derives from route warnings); navigation fetches the full flag (`POST /flags/get`, `404` → dropped), speaks the alert, and shows the alert modal with View/Reroute/Dismiss — `CONFIRMED`/`LOCKED` pushes auto-reroute first. Own reports and already-voted flags update pins without popping the modal.

### Data

| Collection | Shape |
|---|---|
| `fcm_tokens` | doc ID = `userId`; `tokens` (most-recent-first, capped at 5), `updatedAt`. Single-owner by possession: registering a token pulls it from every other uid's array, so an account switch without sign-out can't leave a device buzzing for two accounts |
| `active_routes` | doc ID = deterministic route key (incl. stops); `userId`, `geometry` (JSON string), `geoCells` (precision-5 cells over the route bbox), `expiresAt` (30 min); rewritten on every `POST /routes` 200 (`recordActiveRoute` is try/catch — it can never fail the request; no write on 409). Expired rows are filtered at read and deleted every 15 min by `sweepActiveRoutes` (garbage collection only — never extends the TTL, see "Known limitation" below) |

### Configuration

| Var | Default | Purpose |
|---|---|---|
| `FCM_ENABLED` | off | Master gate for sending |
| `CLOUD_TASKS_ENABLED` | off | Master gate for enqueueing |
| `PUSH_DELIVER_URL` | — | Deployed `/push/deliver` URL (task target, must end with `/push/deliver`) |
| `TASK_INVOKER_EMAIL` | runtime SA | OIDC identity Tasks presents to deliver |
| `TASK_QUEUE_LOCATION` | `asia-southeast1` | Queue region |
| `FUNCTION_NAME` / `FUNCTION_REGION` | `api` / `asia-southeast1` | Setup-script targets |
| `GCLOUD_PROJECT` | — | Project for queue/IAM scripts |

No Tasks/FCM emulators exist — integration tests cover the routes with the gates off, unit tests mock `@google-cloud/tasks` and `messaging.sendEach`.

### Ops

`functions/.env` (gitignored, see `functions/.env.example`) must define `VALHALLA_URL`, `ALLOWED_ORIGINS`, plus all five push vars above. `npm run env:sync-origins` copies `functions/config/allowedOrigins.json` into the `ALLOWED_ORIGINS` line, then `npm run env:check` validates presence, non-emptiness, origin shape, and the deliver-URL shape; both run first in every `firebase deploy` predeploy — a revision can never ship push-dead or CORS-broken. Engine scripts (`setup.sh`, `deploy.sh`) only ever rewrite the `VALHALLA_URL` line (plus the origin sync above).

One-time setup (needs IAM-grant rights on the project; functions already deployed):

```bash
cd functions
GCLOUD_PROJECT=<project> npm run push:setup   # create queue + grant both bindings (single SA by default)
GCLOUD_PROJECT=<project> npm run push:check   # verify-only; exit 1 if anything is missing
```

Grants `roles/cloudtasks.enqueuer` to the runtime SA on the queue and `roles/cloudfunctions.invoker` to the invoker SA on the function. Only bindings are added — the public `allUsers` invoker stays untouched. `queue:init` remains as the queue-only variant.

Typical end-to-end latency is a few seconds (report → task dispatch → FCM → one fetch round-trip); doze mode and poor radio can stretch FCM delivery, so this is near-real-time alerting, not a safety-critical channel.

Device checklist: real Android device with Play Services, notifications allowed, `google-services.json` in place at build time. Fastest server-side test is admin-moderate to `"2"`; the report path needs only a second account whose route crosses the flag.

### Known limitation

Push coverage is bounded by the `active_routes` 30-minute TTL. The TTL refreshes only on `POST /routes` — a trip with no reroute loses hazard push once its route doc expires, with no client-visible signal. The 30-minute data sweep (`sweepData`) does not extend coverage; it deletes expired rows sooner, so if anything it makes the expiry arrive marginally earlier. The 3 km proximity poll in the app's navigation screen still covers near-but-off-route hazards, so the app degrades rather than going blind — but polling is not redundant with push, and push is not whole-trip.

## Dispatch push pipeline

Ticket pushes run on a parallel track with its own queue and deliver URL —
the hazard tooling above never touches them:

```
dispatchService: accept / status move / decline / sweep-cancel (+ expired-shop) / walk-in open
/ tow open (+ destination-shop) / quote send+approve / rider cancel (rider confirm + shop-context
operator + destination-shop on tows) / pending-tow cancel (tower-candidates withdrawn fan-out) /
destination edit (+ destination-shop on retarget, dropped-shop on move-away, ETA restamp) + decline (rider + operator, any non-terminal status) / late tow / destination decline / dispute resolved or dismissed (participants audience)
        │
        │ enqueueDispatchPush(ticketId, suffix)   [CLOUD_TASKS_ENABLED]
        ▼
┌───────────────────────────────┐
│  Cloud Tasks (dispatch-push)  │  queue: dispatch-push (asia-southeast1)
│  task: dispatch-<ticketId>    │  deterministic name → retries dedupe
│         <suffix>              │  OIDC token as TASK_INVOKER_EMAIL
└───────────────┬───────────────┘
                │ POST /dispatch/deliver {ticketId, audience?, shopId?}
                │ guarded by X-Push-Secret (else 403)
                ▼
┌───────────────────────────────┐
│  deliverDispatchPush          │  [FCM_ENABLED]
│  pending SOS → candidates     │  "SOS request near you" + ticket data
│  pending TOW → towers         │  "Tow request near you" (accepting, plated,
│                               │  class-fit, 15 km)
│  pending TOW shop dest → shop │  "Incoming tow" (destination-shop audience,
│                               │  explicit title/body, carried shopId)
│  pending WALK_IN → operator   │  "Walk-in request"
│  audience operator → operator │  explicit title/body (approvals, cancels,
│                               │  arrivals, resolves, late pickups,
│                               │  destination edits/declines)
│                               │  or generic fallback
│  audience rider → rider       │  explicit title/body at any status
│                               │  (destination declines)
│  audience participants →      │  rider + provider (assignedUid or shop
│  both ticket parties          │  operator); dispute resolved/dismissed
│  audience shop → carried shop │  explicit fix-decline notices
│  audience tower-candidates →  │  "Tow request withdrawn" + ticket data
│  towers (recomputed)          │  (pending-TOW cancel only)
│  audience destination-shop →  │  explicit title/body to the carried shopId
│  carried shop operator        │  (or the ticket destination; creation,
│                               │  retargets, move-aways, cancels, expiries)
│  other status → rider         │  per-type title + status body (explicit
│                               │  title/body override for notices — the
│                               │  override always wins, including at
│                               │  MATCHED, so a decline notice is never
│                               │  replaced by the accept copy)
│  dead tokens pruned per chunk │
└───────────────────────────────┘
```

Enqueue triggers: SOS creation (when candidates exist), walk-in creation,
accept, status moves to `2`/`3`/`4`/`6`/`7`/`8`, estimate send (`13`, rider),
estimate approve (`14`, operator), estimate decline (operator), quote send
(`9` first quote / `11` binding final, rider), quote approval, unfixable
close (`15`, rider, urgent), and rider cancel (operator audience, the latter
only with shop context; tows with a shop drop-off additionally notify that
shop), rider-cancel confirmation to the rider (explicit copy, so the sweep
expiry body stays expiry-only), withdrawn fan-out to nearby towers on
pending-TOW cancel, mid-tow tower cancel re-match (`-rematch-rider` urgent +
`-rematch-towers`) and the legacy status-path requeue (`-requeue-towers`),
tow creation and shop retargets to the destination shop
(`destination-shop` audience with the target carried in the task body, since
delivery re-reads the mutated ticket; informational only — the shop still
cannot accept), move-away notices to the previous shop, destination-decline
notices to the rider at any non-terminal status (`rider` audience, so pending
declines no longer ride the candidate fan-out) plus the tower alert when a
tower is engaged, operator pushes on destination edit
(assigned towers only, with the tow ETA restamped from the live fix),
decline, and sweep expiry
(`-status-5`, which keeps the `CANCELLED` expiry body, plus `-expired-shop`
to the walk-in shop). Terminal transitions (resolve, cancel) null the tow
ETA fields, so no countdown outlives its job. Tow ETAs estimate drive plus
hook-up (10 min bikes, 20 min cars), minute-rounded under 15 min and
five-blocked above, stamped at accept from a fresh tower fix, restamped on
retargets and on rider refresh (`POST /dispatch/eta/refresh`, engaged tows
only), and refreshed live by the rider client every few minutes while
matched. Enqueue **fails open** like hazard:
the ticket mutation always succeeds.

### Push catalog (per event, like the status table)

Task names are `dispatch-<ticketId><suffix>` — the suffix must be unique per
event per ticket, since Cloud Tasks dedupes retries *and* distinct events on
the name (a repeated suffix silently swallows the later push):

| Event | Suffix | Audience | Copy | Gate |
|---|---|---|---|---|
| SOS filed | (none) | candidate mobile-shop operators | "SOS request near you" | candidates exist |
| Walk-in filed | (none) | named shop operator | "Walk-in request" | always, unless the shop switched duty off (filing rejected, push skipped) |
| TOW filed | (none) | nearby towers | "Tow request near you" | always; freezes `candidates` + `candidateTs` like SOS |
| TOW filed with shop drop-off | `-destination-shop-<shopId>` | destination shop (carried) | "Incoming tow" | destinationShopId set |
| Tow resolves at an off-duty shop | `-dropoff-arrived` | destination shop (carried) | "Tow drop-off arrived" | destination shop active but off-duty; forced walk-in spawn |
| Destination retargeted to shop | `-destination-shop-<shopId>` | destination shop (carried) | "Incoming tow" | new destinationShopId set |
| Destination moved away from shop | `-dropped-<shopId>` | previous shop (carried) | "Drop-off changed" | previous ≠ new, both set |
| Accept (shop/tower/mobile shop) | `-status-2-rider` | rider (explicit) | per-type matched body; TOW carries the fare and SOS carries a visit estimate (call-out + travel, zero components named as waived/no fee, repair quoted separately) | always on accept, one rider push |
| Status → `3`/`4`/`6`/`7`/`8` via PUT | `-status-X` | rider | per-status body (`8` appends reason) | non-TOW listed statuses only |
| Tower arrived | `-tow-arrived-rider` | rider (urgent) | "Tow arrived at pickup" / "Tow arrived at hangar" | TOW tower marks `2→3`; no generic status push |
| Tower delivered | `-tow-delivered-rider` | rider (urgent) | "Tow delivered" / "Delivered to rider" | TOW tower marks `3→4` after `loadedAt`; no generic status push |
| Rider confirmed receipt | `-tow-received-operator` | operator | "Rider confirmed receipt" | `POST /dispatch/tow/received` |
| Arrived/resolved + engaged shop | `-status-3/4-operator` | operator (urgent) | "Arrival confirmed" / "Ticket resolved" | non-TOW rider actions only |
| Quote approved | `-quote-approved-<timestamp>` | operator (urgent) | "Quote approved" | always on approve |
| Estimate sent | `-status-13` | rider | per-status body (`ESTIMATED`) | always on send |
| Estimate approved | `-status-14-operator` | operator | "Estimate approved" | always on approve |
| Estimate declined | `-estimate-declined-operator` | operator | "Estimate declined" | always on decline |
| Quote sent (first stage) | `-status-9-<version/timestamp>` | rider | "Your shop sent a quote" | shop quote (version suffix) or SOS mobile-fix quote (timestamp suffix) |
| Quote declined | `-quote-declined-operator-<timestamp>` | operator (urgent) | "Quote declined" | rider declines a WALK_IN/MECHANIC quote; ticket returns to `3`; no rider push |
| Mobile fix approved | `-status-7` / `-mobile-fix-approved-operator-<timestamp>` | rider / operator (urgent) | per-status body (`READY`) / "Fix quote approved" | rider approves an SOS fix quote |
| Mobile fix declined | `-mobile-fix-declined-<timestamp>` / `-mobile-fix-declined-shop-<timestamp>` | mobile-shop candidates / declined shop (urgent) | "SOS request near you" / "Fix quote declined" | rider declines an SOS fix quote; shop excluded and chat archived |
| Binding final sent | `-status-11` | rider | per-status body (`FINAL_QUOTED`) | always on final |
| Unfixable close | `-status-15` | rider (urgent) | "Marked unfixable" / "Tow it back to you?" | only when no continuation-specific rider alert follows; WALK_IN/MECHANIC also creates a return-tow offer |
| Unfixable continuation | `-unfix-grace-*` / `-unfix-continued-rider` / `-unfix-no-candidates` | rider | "Requesting another mobile shop" / "No other mobile shops nearby" | immediate when no direct or network TOW is available; otherwise 2-minute grace |
| Mobile tow offer | `-mobile-tow-offer` | rider (urgent) | "Tow offer" / "Tow request" + `action: mobile-tow-offer` | `DIRECT` (same-vehicle TOW) or `NETWORK`; 15-minute expiry task |
| Mobile tow network requested | `-mobile-tow-network-shop` / `-mobile-tow-network-rider` | mobile-shop operator / rider | "Tow requested" / "Finding a tow truck" | rider confirms a `NETWORK` offer; pending TOW broadcast |
| Mobile tow assigned | `-mobile-tow-assigned` | same-vehicle TOW operator | "Tow job assigned" | direct accept succeeds; this is the single operator alert |
| Return tow reopened | `-return-tow-offer-again` | rider | "Return tow cancelled" | rider cancels the return TOW before tower arrival |
| Mobile tow declined/expired | `-mobile-tow-declined-shop` / `-mobile-tow-expired-shop` | mobile shop operator | "Tow offer declined" / "Tow offer expired" | rider declines or task fires |
| SOS continuation | `-sos-continued-rider` / `-mobile-tow-expired-rider` | rider | "Requesting another mobile shop" | automatic attempt 1, explicit attempt 3+ |
| Work saved without quote | — | none | — | silent by design |
| Manual cancel | `-cancelled-rider` | rider | "Request cancelled" | always |
| Tower mid-trip re-match | `-rematch-rider` / `-rematch-towers` | rider (urgent) + tower-candidates | "Finding another tower" (+ km on record) / "Tow request available" | engaged tower at `2`/`3` via `POST /dispatch/tower/cancel`; freezes the leg + partial, requeues to `1` with `towerSearch: "ACTIVE"`, auto-files a dispute. A genuine breakdown says "The tower broke down", appends `towFeeHistory` (loaded distance included when `loadedAt` is set), and skips the dispute/counters. |
| Legacy status-path tower cancel | `-cancelled-rider` / `-requeue-towers` | rider (explicit) + towers (recomputed), leg freeze | "Tow cancelled by tower" (+ km on record) | engaged tower at `2`/`3` via `PUT /dispatch/status`; writes `cancelledBy`, freezes the traveled leg, requeues, operator + destination copies name the tower |
| Tow fare estimate | — | viewer (ephemeral) | `POST /dispatch/fare/estimate` | pending TOW only; deadhead from the given position, loaded from the destination; display-only, never stored |
| Pending-TOW cancel | `-cancelled-towers` | tower-candidates (recomputed) | "Tow request withdrawn" | was pending TOW |
| Cancel + engaged shop | `-status-5-operator` | operator | "Request cancelled" (rider did it) | assigned/addressed |
| Tow cancel + shop drop-off | `-cancelled-destination` | destination shop (carried) | "Tow cancelled" | TOW + destinationShopId |
| Sweep cancel | `-status-5` | rider | `CANCELLED` expiry body | sweep only |
| Walk-in sweep expiry | `-expired-shop` | walk-in shop (carried) | "Walk-in expired" | providerId set |
| Walk-in declined | `-status-8` | rider | decline body + reason | always |
| Late tow | `-late-rider` / `-late-operator` | rider + operator | "Driver delayed" / "Pickup running late" | ETA past + grace, once (`etaNotifiedAt`) |
| Destination declined | `-destination-declined` | rider (explicit) | "Destination declined" | any non-terminal status |
| Destination declined | `-destination-declined-operator` | operator | "Drop-off declined" | assigned tower |
| Destination edited | `-destination-updated` | operator | "Drop-off updated" (+ shop name) | assigned tower |

#### Delivery priority

Every dispatch send carries an explicit `android` block, because a bare
`notification + data` message is delivered at FCM default priority and can
land minutes late under Doze. Two tiers:

| Tier | `priority` | `channelId` | Data flag | Who |
|---|---|---|---|---|
| Urgent | `high` | `dispatch-urgent` | `urgent: "true"` | rider on `2` MATCHED / `3` ARRIVED / `5` CANCELLED; explicit flag on unfixable close, tower re-match, destination decline, drop-off-changed, tow-cancelled |
| Normal | `normal` | `dispatch` | — | tower fan-out ("request near you"), withdrawn, incoming-tow info, routine operator updates (quotes, edits, declines) |

Rider urgency is derived from ticket status in `deliverStatusPush`, so an
accept or a cancel needs no flag at the enqueue site. The three destination
audiences set `urgent: "true"` explicitly because their ticket status is not
itself a rider-urgency signal — a destination declined at PENDING would
otherwise ride the normal tier, which is precisely the case the rider most
needs to act on. The flag travels enqueue → `/dispatch/deliver` → sender.
The drop-off-arrived push to a committed off-duty shop is the one
destination-shop push that bypasses the normal off-duty skip.

The client mirrors the split: `urgent` bypasses the navigation-time banner
suppression (see the app's `PUSH.md`), so a MATCHED arriving mid-turn still
alerts. Towers and routine traffic stay suppressed while navigating.

Every send carries `tag: ticket.id` in the android notification, so a new
status *replaces* the prior tray entry instead of stacking MATCHED →
ARRIVED → RESOLVED into three. Urgent sends additionally carry `ttl:
3600000` (one hour, Admin SDK milliseconds) — a cancel nobody received
expires instead of arriving six hours late to a resolved ticket. Normal-tier
sends carry no TTL cap: the fan-out must reach towers whenever they come
online, and the ticket state it points at is re-read at tap time.

All four senders (`deliverStatusPush`, `deliverShopPush`,
`deliverOperatorPush`, `fanOutToCandidates`) go through one `sendChunked()`
helper — chunking, success counting, and dead-token pruning live in exactly
one place, so the tiers can't drift apart per sender again.

Each delivery emits one structured log line (`ticketId`, `audience`,
`urgent`, `delivered`, `skipped`) — the absence of this line is what made
the last two "no/late push" episodes archaeology. Grep `scope: "push"`
for the delivery history of any ticket.

### Deliver endpoint identity

`/dispatch/deliver` and `/push/deliver` accept **either** the shared
`X-Push-Secret` **or** a Google-signed OIDC bearer token for
`TASK_INVOKER_EMAIL` (the Cloud Tasks invoker — the token is already
attached to every task, we just verify it now). The audience set is both
deliver URLs, because the two paths have different hosts and
single-audience verification would break one of them. The middleware fails
closed on every unset input: no token, no invoker email, no
audience URLs — all 403. There is no shared-secret fallback: the canonical
secret lives in git-crypt as break-glass for reverts, not as a code path.

### Configuration (dispatch)

#### Tow fare (platform rates, record-only)

Tower billing is formula-driven, unlike shop quotes: `fare = round1k(night × class × (base + perKm × max(0, loadedKm − includedKm)))` with platform fallbacks bike 150k/10k/3km, car 500k/25k/10km, night 1.5× (22–06 ICT), class 1×/2.5×; a TOW provider's own base/per-km overrides the car row within bounds. The loaded leg is frozen at accept (tower eats detours); deadhead bills only on cancel partials from `actual` legs, using traveled distance (a tower that never moved bills 0). Accept stamps `{estimate, ceiling}` (ceiling = estimate × 1.1, binding later restamps); resolve writes `final`; cancel writes a deadhead partial; a genuine breakdown adds loaded distance and records `towFeeHistory` with a replacement cap. `POST /dispatch/fare/estimate` previews pending tows from a viewer position (display-only, never stored). Charges collect through the payment rails (`PAYMENTS.md`): `CASH` confirmed by the operator (`PENDING → CONFIRMED`), `SEPAY` held on the IPN (`PENDING → HELD`), with the commission split snapshotted at charge creation from `platform_config/global`. Full rules in `PAYMENTS.md`.

| Var | Default | Purpose |
|---|---|---|
| `DISPATCH_DELIVER_URL` | — | Deployed `/dispatch/deliver` URL (task target, must end with `/dispatch/deliver`) |

`push:setup` / `push:check` provision and verify **both** queues (`hazard-push`,
`dispatch-push`) and the runtime SA's enqueue bindings on each; `queue:init`
creates both queues. `env:check` rejects a `DISPATCH_DELIVER_URL` that does
not end with `/dispatch/deliver`, and predeploy fails the revision rather
than shipping push-dead.

## SePay payment pipeline

Online money moves on its own track — no Cloud Tasks queue; the IPN handler
writes the charge directly and the rider-visible legs ride the dispatch push
pipeline. Sequence per ticket:

```
rider approves the quote (a funded charge gates work start)
        │
        │ POST /payments/create {ticketId, method: "SEPAY"} → PENDING charge
        │   returns a signed checkout {action: "POST", method, fields, qrUrl}
        ▼
rider opens the VietQR checkout (link-out from the app)
        │
        ▼
SePay → POST /payments/ipn (gateway only, mounted before the rate limiters)
        │  Authorization: Apikey {SEPAY_SECRET_KEY} verified first
        │  (403, nothing changes); no qrRef → 400
        │  known ref → idempotent: HELD/CONFIRMED return the stored payment
        │  amount mismatch → 400; otherwise PENDING → HELD with ipnRef
        ▼
charge HELD (reserved, not payable to the operator)
        │
        ├── resolve → operator settlement, admin marks payout
        │   (POST /admin/payouts → payoutRef/payoutAt/payoutBy)
        └── UNFIXABLE → REFUNDED in full (HELD charges only)
```

Cash runs beside it: `POST /payments/create` (`CASH`) → `PENDING`, the
operator or an admin confirms (`POST /payments/confirm-cash`) →
`CONFIRMED`.

Idempotency: each charge gets a `qrRef` (`RA` prefix + ticket fragment at
creation); the IPN resolves it through a fixed key list (camel and snake
casing) and replays return the stored outcome without moving money. Refunds
are `REFUNDED` or `PARTIAL` depending on the amount and stamp the ticket
through `stampTicketPayment`. Charge reads (`POST /payments/one` for
participants, `POST /payments/all` for admins) are poll-safe.

Sandbox vs prod: `SEPAY_ENV` selects the host pair in
`functions/constants/sepay.ts` (`sandbox` is the default), and the
credentials come from env vars — `SEPAY_MERCHANT_ID`, `SEPAY_SECRET_KEY`,
plus the success/error/cancel return URLs — never hardcoded (`.env.example`
lists them). The IPN verifies the `Apikey` header against
`SEPAY_SECRET_KEY`. Rider-visible pushes for payment legs reuse the
dispatch-push queue; the mobile copy lives in the app's `PUSH.md`.

## Routing pipeline

`POST /routes` resolves one request through the cache, Valhalla, the hazard
gate and the width gate, then records the live route for hazard push.

```text
client POST /routes {origin, dest, stops?, widthMeters, vehicleType?}
        │
        ▼
routingService
  1. cache key origin:stops:dest:widthBucket:costing
  2. hit → revalidate flags → return {cached: true, routes}
  3. miss → Valhalla POST /route
       motor_scooter, or auto for CAR/VAN/TRUCK
       stop-less requests ask for alternates: 4
        │
        ▼
hazard gate
  blocking flags + measured zones
  hit → re-solve with exclude_polygons (up to 4 attempts)
  cascade → corridor steering (up to 3 anchored solves)
  still blocked → soft-blocked option with hazards
        │
        ▼
width gate
  incompatible segments inside the width pseudo-radius
        │
        ▼
persist routing_cache (30-day TTL)
record active_routes (30-minute TTL) for hazard push
        │
        ▼
{source: "valhalla" | "cache" | "detour", routes, hazards?}
```

- The cache key includes stops, width bucket and costing; car and scooter
  requests never share an entry. Stop-less responses carry up to 5 options;
  requests with stops return 1.
- Detours are not cached. A blocked option returns raw geometry plus
  `hazards` instead of `409`; `409` is reserved for an origin, stop or
  destination inside a flag zone, width-only blocks and unreachable engine
  paths.
- Every 200 response rewrites `active_routes`, which the hazard push pipeline
  uses to find riders whose route still crosses a newly blocking flag.
- Engine behavior, image settings and limits are in
  [routing engine](../routing/ENGINE.md). Cache keys, TTLs and sweeps are
  in [CACHE.md](./CACHE.md).

## Radio hazard pipeline

Server-side listener for VOH3 FM 95.6 - Giao thông đô thị, the HCMC-only
traffic channel. It transcribes traffic audio with the Zipformer tier, extracts
`FLOOD`, `ACCIDENT`, `OBSTRUCTION` and `CONGESTION` candidates, geocodes
them against a local HCMC gazetteer, and publishes through the backend. Setup, hardware and
model sizing are in [RADIO.md](../radio/RADIO.md).

### Capture and queue

The segmenter writes configurable MP3 segments (60 seconds in the current
deployment). The worker never processes the newest file, because that is the
file ffmpeg may still be writing. It enqueues only closed segments, and
finalizes the last file after `RADIO_SEGMENT_FINALIZE_SECONDS` when the stream
stops producing a newer file.

Jobs are persisted in `/data/queue.db` with `PENDING`, `RUNNING`, `DONE`,
`SKIPPED` (music-only segments in skip mode) and `FAILED` states. A `RUNNING` job is returned to `PENDING` on startup,
failed jobs retry up to three times, and failed audio is moved to
`runtime/failed/`. The worker keeps one completed segment long enough to
build a 5-second overlap window (`RADIO_SEGMENT_OVERLAP_SECONDS`) with the
next segment, then deletes it unless `RADIO_KEEP_AUDIO=true`.

Each processed segment also gets a short rolling copy under
`runtime/recent/<source>/`, retained for `RADIO_RECENT_AUDIO_MINUTES` (30) and
capped by `RADIO_RECENT_AUDIO_MAX_BYTES`. This buffer is separate from
`RADIO_KEEP_AUDIO`; it exists so an empty or suspicious window can be
reprocessed. Transcript records carry `segmentStart`, `segmentEnd`,
`processedAt`, `durationSeconds` and `gapBeforeSeconds`. A
`gapBeforeSeconds` above the effective gap threshold emits a `gap` event.
The threshold is `max(RADIO_GAP_WARN_SECONDS, 1.5 × segment length)`, so
60-second segments use 90 seconds. `RADIO_EMPTY_STREAK_WARN` (3) consecutive
empty or too-short segments emit an `empty_streak` event. Both alerts appear
in `/health` and `radiotop`.

A missing segment really is missing audio: the 5-second overlap only covers
the boundary between adjacent segments and cannot recover a whole segment.
The recent-audio buffer covers at most its configured retention window.

The Zipformer tier decodes the whole closed segment. The PhoWhisper fallback
re-chunks each segment into silence-aligned windows of at most 24 seconds so
every decode stays inside Whisper's 30-second window.

The queue and capture health are exposed by `GET /health` under `queue`;
`capture_last_segment_at` reports the newest segment timestamp. ffmpeg is
configured with reconnect and a 15-second read timeout; if the segment files
stop growing for `2 × segment_seconds + 30`, the capture process is restarted.
Per-source config may provide `fallback_url`/`fallback_urls`; on failure the
segmenter rotates through candidates, re-reads the source config so a rotated
stream URL is picked up, and adds jittered reconnect delay. `sources.json`
health entries expose `capture_exits_last_hour`, `capture_stalls_last_hour`,
`last_capture_exit_at` and the reason, and `/health/sources` include
`metrics` with queue wait, ASR, extraction, publish and processing lag times.
For HLS sources the `-reconnect_at_eof` flag is omitted, because it makes
ffmpeg reconnect at the end of each playlist window instead of refreshing the
live playlist. ffmpeg stderr is appended to `runtime/capture.log`. The worker
also removes stale `/tmp/*.wav` files on startup and cleans overlap/ASR temp
files on error paths.

### Deployment modes

| Mode | Build | Host | Use |
|---|---|---|---|
| `LL` | local Docker build | local machine | First test, Raspberry Pi 5, no cloud runtime |
| `LC` | local Docker build | cloud VM | Same image, cloud host, local build |
| `CC` | Cloud Build | cloud VM | CI-built image, cloud host |

The model size is a separate choice:

| Variable | Values |
|---|---|
| `ASR_BACKEND` | `transformers`, `faster-whisper`, `sherpa` |
| `ASR_MODEL` | PhoWhisper names for `transformers`; `/models/phowhisper-*-ct2` for `faster-whisper`; `/models/zipformer-vi-30m-int8` for the Pi; `/models/zipformer-vi-70k-int8` for local/cloud |
| `ASR_COMPUTE_TYPE` | `int8`, `float16`, `float32` for faster-whisper |
| `ASR_DEVICE` | `cpu`, `cuda` |

The same image serves all modes. Only the build/deploy path and the model
selection change.

### Architecture

```text
VOV91 / VOH3 streams
        │
        ▼
ffmpeg segmenter
  60-second MP3 segments
  reconnect + stall watchdog
        │
        ▼
closed-segment queue
  SQLite job states, retries
  5-second overlap window
        │
        ▼
active-window gate
  RADIO_ACTIVE_WINDOWS
        │
        ▼
Zipformer ASR
  sherpa-onnx int8, 30M on Pi / 68M on local
        │
        ▼
keyword gate
  FLOOD / ACCIDENT / OBSTRUCTION / CONGESTION
        │
        ▼
local rules or POST /radio/extract
  Gemini returns locationText
  backend MapTiler geocodes it
        │
        ▼
dry-run outbox
  or POST /radio/publish
        │
        ▼
backend flag + hazard-push
```

The Listener Layer is represented by `RADIO_ACTIVE_WINDOWS` in the starter.
A jingle fingerprint and an audio classifier are the next optimisation; the
current version transcribes every segment inside the active windows and then
filters on the transcript.

### Gazetteer

The gazetteer is a local dictionary of HCMC places, not a general geocoder.
The checked-in `infra/radio/data/hcmc_gazetteer.json` is generated from the
Vietnam OSM extract (`infra/valhalla/region.osm.pbf`) with `osmium`:

```bash
cd infra/radio
python3 -m venv .venv-gazetteer
.venv-gazetteer/bin/pip install -r scripts/requirements-gazetteer.txt
PYTHON_BIN=.venv-gazetteer/bin/python bash scripts/build_gazetteer.sh
python3 scripts/validate_gazetteer.py --input data/hcmc_gazetteer.json
```

The clipped build has about 33,000 named features:

- roads, including residential and service roads
- bridges, tunnels and motorway junctions
- wards, quarters, villages and neighbourhoods
- named landmarks such as hospitals, schools, markets, parks and stations

Each entry keeps the canonical name, normalized aliases, coordinates, kind,
priority, OSM IDs, up to 300 sampled points, spatial components, and
`ambiguous`/`generic`/`inHcmc`/`manual` metadata plus component count and span. A component is a group of
points no more than 1.5 km apart; disconnected same-name roads are stored
separately instead of being merged into one city-wide point cloud. The
builder clips every way to the HCMC polygon and drops any component with no
point inside it. Prefix variants such as `Nguyễn Văn Linh` and
`Đường Nguyễn Văn Linh` are merged at load time. When two entries share an
alias, the entry whose canonical name equals the alias wins; this prevents a
small alley named after a major road from shadowing the road itself.

`infra/radio/data/hcmc_boundary.json` is the city scope used for clipping and
validation. It is generated by `scripts/build_boundary.py` from the OCHA HDX
COD-AB Vietnam `vnm_admin1.geojson` (`VNM.032`, `TP. Hồ Chí Minh`, valid from
2026-02-18), i.e. the post-2025 merged HCMC including Bình Dương and Bà
Rịa–Vũng Tàu (14 polygons, including Côn Đảo). The artifact records source,
license, version, dates and simplification tolerance. The builder clips OSM
ways to this boundary and drops components with no point inside it, so a
same-name road outside the city cannot pull an incident into scope. Manual
overrides can still pin a known out-of-city reference such as `Dầu Giây`;
those entries are marked `manual` and are not used as local component matches.

An entry is marked `ambiguous` when its components span more than 2 km, or
when its name is generic such as `Đường số 1`, `Hẻm 2`, `Quốc lộ 1` or
`Tỉnh lộ 10`. A generic entry is also marked `generic`. The runtime rejects a
coordinate for an ambiguous entry without an anchor, for a generic entry
without a road, bridge, tunnel or junction anchor, and for a component more
than 5 km from the nearest anchor. This replaces the old fallback to the
largest same-name component, which is what produced the 10–60 km location
drift in VOH3 reports.

Aliases come from `name`, `name:en`, `alt_name`, `old_name`, `official_name`
and `ref`, plus `infra/radio/data/gazetteer_overrides.json` for ASR-specific
forms such as `dau day` for Dầu Giây and `quoc lo mot a` for Quốc lộ 1A.
The same file pins HCMC coordinates for short features that also exist
elsewhere in the metro extract. Long roads such as `Nguyễn Hữu Cảnh`,
`Huỳnh Tấn Phát` and `Cách Mạng Tháng Tám` keep their OSM geometry instead
of being replaced by one manual point. Route aliases such as `quoc lo 1a`
are attached to `Quốc lộ 1`, so the long road keeps all of its components.

Usage in the pipeline:

1. The transcript is normalized: lowercase, `đ` → `d`, diacritics removed,
   punctuation collapsed.
2. `Gazetteer.match` scans normalized aliases and returns candidates with
   coordinates and a match score.
3. Local rules first remove advisory sentences introduced by
   `Quý thính giả`, `Quý vị`, `Người dân` and `Tài xế`, then take the road
   named after `tuyến đường`, `trên đường`, `đại lộ` or `quốc lộ`. For a long
   road they choose the segment point nearest the cross-street or landmark
   anchors in the same sentence, such as `Tây Thạnh` and `An Sương` for
   `Trường Chinh`. This avoids the road-wide centroid and the alternate
   routes in the advisory sentence.
4. Gemini receives the transcript and optional candidates, including their
   component arrays and `ambiguous`/`generic` flags; it returns a specific
   `locationText`, not a coordinate.
5. The backend selects the road component nearest `fromText`, `toText` or
   `landmarkText`, then picks the point in that component closest to the
   anchors. A point more than **5 km** from its nearest anchor is rejected.
   Ward anchors are ignored when a specific landmark, bridge or junction is
   present; a ward alone cannot pull a long road into another district.
6. An ambiguous entry without a strong anchor is rejected. A strong anchor
   is a road, bridge, tunnel, junction or named landmark; wards, districts,
   neighbourhoods and other broad place labels do not count. A generic entry
   needs a road, bridge, tunnel or junction anchor. These rules apply to the
   whole gazetteer, not a hand-maintained label list.
7. For a non-ambiguous multi-component name with no anchors, MapTiler
   disambiguates it. The geocoded point is snapped to the nearest component
   within 1.2 km; if MapTiler is unavailable or no component is that close, the
   location is rejected rather than falling back to the largest component.
8. When no road candidate can be resolved from local geometry, MapTiler is
   the fallback for the location text; the result must still pass the
   HCMC/exclusion and drift checks. A road candidate with anchors never falls
   back to a geocoded centroid.
9. Candidate geometry is clipped to `hcmc_boundary.json`, and the final point
   must fall inside one of its polygons. The broad bounding box is only a
   fast pre-check.
10. No resolved location means `needs_location`; it is not auto-published.

The candidate flags and metadata are optional, so the backend and radio image
can deploy independently. For rollout, replay archived or same-audio dry-run
windows and compare matched labels and coordinates (see
`infra/radio/tools/compare_nodes.py`) before relying on the stricter policy in
production. A rejection is visible as `needs_location`, not a bad coordinate.

`RADIO_GEOCODE_POLICY` controls the backend rollout:

- `legacy`: ignore candidate components and flags; exact pre-hardening
  behavior, including the 12 km anchor limit.
- `components`: use candidate components, keep the old resolution behavior,
  and log `geocode_shadow` entries for ambiguous/generic entries, anchors
  over 5 km, or unanchored long roads. Nothing is rejected by the new policy.
- `enforce`: use components and flags, reject ambiguous/generic entries
  without the required anchor, enforce the 5 km limit, reject ward/generic
  labels, and reject an unanchored long road (`road` geometry span above
  `RADIO_UNANCHORED_ROAD_MAX_METERS`, default 1500 m) instead of publishing
  an arbitrary midpoint. Non-anchored long roads require a named anchor or
  intersection.

Deploy the API in `legacy`, switch to `components` for the observation window,
then `enforce` with the radio image that sends flags. The default is `legacy`
when the variable is unset or invalid; production sets `enforce` in
`functions/.env` after the audit and unit regression checks, and can roll back
to `components` or `legacy` by changing the env and redeploying functions.

The safety boundary is unchanged: a vague phrase such as “gần cầu Sài Gòn”
must resolve to a known bridge, street or junction before a flag can be
created. The OSM component geometry is the primary local source; MapTiler is
the cross-check for non-ambiguous long roads and the fallback when no component
is available. The OSM data is ODbL.

### Weekly gazetteer artifact

The gazetteer is also built weekly in a small Cloud Run Job,
`radio-gazetteer-refresh`, separate from the Valhalla tile refresh. Setup:

```bash
cd infra/radio
GCLOUD_PROJECT=roadassistapp-c2e37 bash setup.sh -gazetteer
bash setup.sh -gazetteer-status
bash setup.sh -gazetteer-build
```

The job runs at `30 0 * * 0` Asia/Ho_Chi_Minh with 2 vCPU and 4 GiB. It
downloads the Geofabrik Vietnam extract, verifies its MD5, clips and splits
the gazetteer, runs `scripts/validate_gazetteer.py`, and uploads:

```text
gs://<project>-radio-gazetteer/gazetteer/
  versions/<timestamp>/
    hcmc_gazetteer.json
    validation.json
    manifest.json
  current/manifest.json
```

`current/manifest.json` is written last. If validation fails or the entry
count drops by more than 5%, the job leaves `current` unchanged. The bucket
is public-read because it contains OSM-derived data; the job writes with the
default compute service account. Radio nodes use plain HTTPS and need no
`gcloud` or service-account key.

Enable the node updater with `RADIO_GAZETTEER_SYNC=on` (and optionally
`RADIO_GAZETTEER_MANIFEST_URL`). The updater seeds a local copy from the
checked-in artifact, checks `current/manifest.json` weekly at Sunday 01:30 and 04:00 Asia/Ho_Chi_Minh,
verifies SHA-256, runs the same boundary validation, atomically swaps
`runtime/gazetteer/current`, restarts the radio container, and rolls back if
`/health` does not return. It keeps the previous four versions. The radio
uses `RADIO_GAZETTEER_PATH=/data/gazetteer/current/hcmc_gazetteer.json` when
sync is enabled; otherwise it keeps using the baked image path.

The updater only runs inside the common source downtime window
`23:00–04:45` Asia/Ho_Chi_Minh unless `--force` is passed. Logs and last
state are in `journalctl -u radio-gazetteer.service` and
`runtime/gazetteer/state.json`.

### Segment index

The gazetteer gives each road a polyline, but an incident needs a point, not
a whole street. `infra/radio/scripts/build_geo.sh` rebuilds the gazetteer,
the segment index and the compact backend index in one pass:

```bash
cd infra/radio
PYTHON_BIN=.venv-gazetteer/bin/python bash scripts/build_geo.sh
```

The individual steps are `build_gazetteer.py`, `build_segments.py` and
`compact_segments.py`; the segment step writes `data/hcmc_segments.json` and
the compact step writes `functions/service/radio/data/segment_index.json`.

The builder treats an OSM node shared by two or more named roads as an
intersection, adds named `motorway_junction` and `junction` nodes, and splits
each road at those nodes into segments. The current build has about 40,300
intersections, 17,800 roads and 79,500 segments.

The full artifact (`data/hcmc_segments.json`) keeps dense segment geometry
for analytics. The compact artifact (`functions/service/radio/data/segment_index.json`)
is the backend lookup table: road keys, intersection coordinates and road
indices, plus segment endpoints, midpoints and lengths. It is about 5 MB.

The backend resolver uses the index before the polyline heuristics:

- anchors come from `fromText`, `toText`, and a road-like `landmarkText`;
- when two anchors snap to distinct intersections on the same road, the
  incident point is the midpoint of that stretch and `locationPrecision`
  is `segment`;
- when only one anchor is named, the point is the exact intersection and
  `locationPrecision` is `intersection`;
- otherwise the existing component and MapTiler logic runs.

The Gemini prompt asks for both `fromText` and `toText` on range phrases
such as `từ A đến B`, `từ A hướng về B` and `giữa A và B`, and for
`landmarkText` when only one crossing is named. It also returns a `checks`
array covering every named candidate. When a checked `CONGESTION` or `HAZARD`
candidate is missing from `incidents`, the backend logs the missing labels and
returns the partial Gemini result with `Thiếu địa điểm: ...` by default.
Set `RADIO_INCOMPLETE_FALLBACK=cloudflare` to restore automatic Cloudflare
fallback for incomplete results; provider 429/5xx/timeout errors still fall
back when `RADIO_EXTRACT_FALLBACK=cloudflare`. A landmark is only used as a
crossing anchor when it is a known road or junction in the segment index. An
incident is rejected when neither its label nor any candidate alias appears in
the transcript, so a label the model invented cannot confirm. Ward and
generic labels are rejected during extraction as well. The local rules and
Pi client send at most one request by default
(`RADIO_EXTRACT_RETRY_ATTEMPTS=1`); only connection errors retry when raised
explicitly, and a read timeout is never retried.

If the model still omits every anchor, the resolver can derive up to two
candidates from the transcript sentence around the quote. A derived anchor
is used only when it is a road-like candidate and it shares a real crossing
with the incident road; three or more matches are treated as ambiguous and
the older component path runs instead.

Each incident now persists `segmentId` and `locationPrecision` alongside
`lat` and `lng`, so later aggregation can work at segment level instead of
road level.

### Hotspot report

`infra/radio/tools/hotspots.py` aggregates incidents and transcript exposure
into a descriptive hotspot report:

```bash
cd infra/radio
python3 tools/hotspots.py --days 7 --limit 25
python3 tools/hotspots.py --days 30 --output runtime/analytics/hotspots.json
```

For each road it reports incident count, type split, confirmed/watch counts,
transcript mentions, the busiest local hour window and its share. Confirmed
rows from one extraction are first grouped into events when they share a batch
and are within 300 m with the same type, so a multi-location report counts
once for the event while its additional labels remain visible under `also`.
The report also carries `reports` separately from event `incidents`. A road is
flagged `BLACKSPOT` when it has at least two accidents and `BOTTLENECK` when
it has at least three congestion incidents with at least half of them in a
two-hour window.

This is a frequency report, not a prediction. It reflects what the two radio
stations covered in the window; a road that was never mentioned is not proven
clear. Use it as a prior and for validation, not as a routing guarantee.

### Extraction and Gemini

Local rules remain the default and work offline:

```text
RADIO_EXTRACTOR=rules
```

The rule engine splits the bulletin into sections at cue phrases such as
`Mở đầu bản tin`, `Chuyển sang` and `Cuối cùng là`, then uses phrase-level
lists for `FLOOD`, `ACCIDENT`, `OBSTRUCTION` and `CONGESTION` and chooses
the nearest
gazetteer candidate around each hazard phrase. Each section is also cut at the
first `Quý thính giả` / `Quý vị` advisory sentence after a hazard, so alternate
routes such as `chuyển hướng sang` are not published as the hazard location.
The lists cover Vietnamese reporting variants such as
`ngập sâu`, `ngập lút bánh`, `triều cường`, `va chạm liên hoàn`, `va quẹt`,
`tông vào đuôi`, `lật xe`, `cây bật gốc`, `sạt lở`, `sập mái che`,
`rào chắn`, `nút thắt cổ chai`, `thu hẹp lòng đường` and
`xe tải gặp sự cố`.

Congestion is a first-class `CONGESTION` incident (`kẹt xe`, `ùn tắc`,
`ùn ứ`, `dồn ứ`, `lưu thông chậm`, `xếp hàng dài`, and similar phrases).
A congestion-only report with a specific location creates a short-lived flag
with `LOW`, `MEDIUM` or `HIGH` severity. A hazard plus congestion publishes
only the hazard; congestion caused by a hazard is linked to it without a
second push.

When a flood report also mentions `xe chết máy` or `xe hỏng`, the vehicle
breakdown is treated as a consequence of the flood and does not create a
second obstruction. An accident with a vehicle breakdown or vehicles lying
`chắn ngang` is likewise kept as the accident, while an independent blockage
such as `cây đổ` or a construction `rào chắn` remains a separate obstruction.
A standalone `xe gặp sự cố`, `xe chết máy` or `xe hỏng` that blocks traffic is
`OBSTRUCTION`, not `ACCIDENT`. `ACCIDENT` requires collision language such as
`va chạm`, `tông`, `lật xe` or `tai nạn`.

Location resolution prefers a specific road, bridge, tunnel or junction over a
ward or neighbourhood. If Gemini puts a ward in `roadText` but the transcript
also contains a road or bridge, the backend re-resolves using `locationText`
and returns the specific feature as `matchedLabel`.
Non-traffic incidents such as `tai nạn lao động` are ignored.

Gemini is used as a semantic gate and for language and location anchors, not
for coordinates. It decides whether the transcript describes a real traffic
incident and returns a specific `locationText` plus `roadText`, `fromText`,
`toText` and `landmarkText`. Broadcasts can mix localities, so the prompt and
backend quote guard skip evidence placed in another province/city (including
explicit `tỉnh`/`thành phố` contexts outside merged HCMC) or at a clear
out-of-region landmark (for example Hà Nội, Cầu Thăng Long, Cầu Thanh Trì,
Cầu Chương Dương, Sân bay Nội Bài) even when a same-name road exists in HCMC;
the check applies to the evidence quote and returned location text, not the
whole transcript. Merged-HCMC old province names (`Bình Dương`,
`Bà Rịa–Vũng Tàu`) and boundary-overlapping roads/bridges are not rejected by
name. The prompt still does not reject places by an HCMC-adjacent exclusion
list; geographic scope is applied after extraction using the merged-HCMC
polygon and gazetteer geometry. The backend grounds those anchors with
MapTiler or the gazetteer. Direct LLM coordinate generation is not used
because ungrounded coordinates are not reliably accurate.

For Gemini extraction:

```text
RADIO_EXTRACTOR=gemini
RADIO_EXTRACT_URL=https://api-pgjgmzblba-as.a.run.app/radio/extract
RADIO_EXTRACT_SECRET=<RADIO_INGEST_SECRET>
```

The radio gate checks candidate geometry against the merged-HCMC polygon
before Gemini; there is no HCMC-adjacent keyword exclusion list. The gazetteer
builder drops OSM ramp/link features (`highway=*_link`), directional or access
names (`Đi …`, `Đến …`, `Hướng …`, `Lối vào/ra …`), and generic service-road
labels (`Đường Quản Lý`, `Đường Trung Tâm`, etc.); it classifies bridges and
tunnels from the feature name or `man_made=bridge` rather than from `bridge=yes`
on any highway, and does not split slash-separated directional names into
separate aliases. The artifact validator rejects those labels before upload.
Roads, bridges and expressways whose geometry overlaps the city boundary — such
as `Cao tốc Long Thành – Dầu Giây`, `Đường cao tốc Bến Lức – Long Thành`,
`Cầu Phú Cường` or `Quốc lộ 51` — are accepted for their in-city geometry,
while points outside the polygon such as `Dầu Giây` are rejected geometrically.
Explicit out-of-region quote cues (Hà Nội landmarks/locality or explicit
other-province administrative context) are rejected by the quote guard before
resolution, while HCMC roads such as `Xa lộ Hà Nội` and `Đường Đồng Nai`
remain valid. If an evidence quote does not support the resolved label, the
incident confidence is capped at 0.85 so it remains watch/candidate instead of
auto-confirming. Generic or broad place matches (for example MapTiler
`kind=place`) are rejected as locations; MapTiler remains a bounded fallback
only. Hot mode lasts
`RADIO_GATE_HOT_MINUTES` (default 5) and only calls
Gemini while a hazard/congestion keyword or strong phrase is present.
Congestion phrases allow up to two filler words between tokens and cover ASR
variants such as `chầm chậm`, `di chuyển chậm`, `lưu thông chậm`,
`phương tiện đông`, `nối đuôi` and `xếp hàng`. The whole-transcript negative
veto applies only when there is no candidate plus traffic condition/strong
hazard, so a real traffic report is not dropped because another section
mentions an ad/health keyword. Hazard, strong and negative phrases remain
exact to avoid matching `va xe đông chậm` as `va cham`. The three gate config
files are identical; gate regression fixtures cover missed broadcasts and ASR
variants.

The local incident API defaults to a grouped view: duplicate rows are hidden,
low-confidence rows remain as candidates, and `view=raw` keeps the full
JSONL audit trail. A row is confirmed only when confidence, type, and merged
HCMC polygon geometry checks all pass.

Radio incidents match all active flags near the reported point, not only
flags previously created by radio. A rider `SUGGESTED` hazard is promoted to
`CONFIRMED` when radio corroborates it; `CONFIRMED` and `LOCKED` flags keep
their status; expired/rejected flags are not reused. The rider reporter,
votes, photos, and note are preserved, while radio adds mentions, station
names, `radioMentionCount`, and `radioLastSeenAt`. A radio clear requests
admin review for user-created flags instead of expiring them immediately.
Cleared flags are expired, not hard-deleted; the expiry sweep sends a
`REMOVED` push. Expired/rejected flags older than `FLAG_ARCHIVE_DAYS`
(default 90) are moved to `flags_archive` by the data sweep.

The radio container sends `source`, `transcript` and optional gazetteer
candidates, including up to 100 sampled way centres and up to 60 spatial
components per candidate. The local rules use the gazetteer
`ambiguous`/`generic` flags to decide whether a candidate needs an anchor;
the Gemini candidate payload carries the points and components that the
backend resolver uses. The backend endpoint:

- owns `GEMINI_API_KEY`, `MAPTILER_KEY` and the optional Cloudflare token;
  none of these keys reach the radio container;
- asks Gemini for schema-constrained JSON with `isTrafficIncident`, `reason`,
  `evidenceQuote` and location anchors;
- can fall back to Cloudflare Workers AI when Gemini returns 429/502. Set
  `RADIO_EXTRACT_FALLBACK=cloudflare` and `CLOUDFLARE_ACCOUNT_ID`,
  `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_MODEL`; the default fallback model is
  `@cf/mistralai/mistral-small-3.1-24b-instruct`. Incomplete checks do not
  auto-fallback unless `RADIO_INCOMPLETE_FALLBACK=cloudflare` is set.
  Fallback incidents are capped at `RADIO_FALLBACK_CONFIDENCE` (default
  `0.85`) while `providerConfidence` keeps the raw model value, so they land
  in candidate/watch review instead of auto-confirming. The total extraction
  deadline is `RADIO_EXTRACT_DEADLINE_MS` (default 25000, below the radio
  client timeout of 30 s), with `RADIO_GEMINI_TIMEOUT_MS` (15000),
  `RADIO_GEMINI_MAX_ATTEMPTS` (2, no timeout retry) and
  `RADIO_CLOUDFLARE_TIMEOUT_MS` (9000). Structured logs record Gemini
  errors (cause/status/body slice), incomplete labels, fallback reason and
  latency without keys. `RADIO_EXTRACT_PROVIDER=cloudflare` forces the
  fallback path; the fallback schema also returns `fromText`, `toText` and
  `landmarkText`, so it uses the same intersection and segment resolver, and
  its prompt includes confidence-calibration guidance;
  `node scripts/cloudflareBenchmark.js --samples=20` replays transcripts
  through the fallback and reports valid JSON and latency;
- rejects non-traffic transcripts such as history, health, ads and music;
  accepts congestion when it has a specific HCMC location and active wording;
- verifies that `evidenceQuote` is a verbatim substring of the transcript;
- chooses the component and point nearest the anchors when the candidate has
  geometry, then uses MapTiler only to disambiguate a long road without
  anchors or when no local component is available;
- validates type, confidence, bounds, feature kind and quote length;
- returns exactly the body accepted by `POST /radio/publish`, plus a
  `decision` object for logging.

MapTiler configuration:

```text
MAPTILER_KEY=<same MapTiler key used by FE/MOBILE>
MAPTILER_GEOCODE_BBOX=106.32,8.62,107.58,11.51
MAPTILER_GEOCODE_PROXIMITY=106.7,10.776
MAPTILER_GEOCODE_LANGUAGE=vi
MAPTILER_GEOCODE_COUNTRY=vn
MAPTILER_GEOCODE_TIMEOUT_MS=10000
```

`POST /radio/geocode` exposes the same geocoder to local rules and
setup checks.

Print the final request without publishing:

```bash
docker compose run --rm radio \
  python -m app.cli extract /data/test.mp3
```

If Gemini is unavailable, the run fails and writes an error result rather
than silently falling back to rules.

Key handling:

- `functions/config/gemini.json` is git-crypt protected.
- `npm run setup:secrets` syncs it into `GEMINI_API_KEY` and `GEMINI_MODEL`.
- `MAPTILER_KEY` is the same public MapTiler key used by FE/MOBILE, kept in
  the backend environment and never sent to the radio container.
- Never commit a plaintext Gemini key or copy the decrypted file into an
  image.
- Keys are never written to logs.
- For `CC`, use Secret Manager or a Cloud Build secret as an alternative.

### ASR runtime

The radio image supports both Transformers and faster-whisper. For live
capture, use faster-whisper with a CTranslate2 int8 model:

```bash
cd infra/radio
bash scripts/convert_model.sh small
bash scripts/convert_model.sh medium
```

Then set:

```text
ASR_BACKEND=faster-whisper
ASR_MODEL=/models/phowhisper-small-ct2
ASR_COMPUTE_TYPE=int8
ASR_BEAM_SIZE=5
ASR_CPU_THREADS=8
ASR_VAD_FILTER=true
ASR_CONDITION_ON_PREVIOUS_TEXT=false
```

Measured on the current 24-thread CPU host with the 38-second test clip:

| Runtime | Model | Time | Notes |
|---|---|---:|---|
| Transformers | PhoWhisper-medium | ~3–5 min | CPU float32, not live |
| faster-whisper int8 | PhoWhisper-medium | ~11 s | Offline cross-check; no gain vs small |
| faster-whisper int8 | PhoWhisper-small | ~9–18 s | PhoWhisper fallback |
| sherpa-onnx int8 | Zipformer-30M | ~1 s | Pi small tier; 9.64× on Pi |
| sherpa-onnx int8 | Zipformer-68M 70k | ~1 s | Local/backlog tier; 65× local |

The Pi uses `ASR_BACKEND=sherpa` with `ASR_MODEL=/models/zipformer-vi-30m-int8`.
The full Vietnamese model comparison is in
[ASR_BENCHMARKS.md](../radio/ASR_BENCHMARKS.md).

The image pins `av<19` because faster-whisper 1.2.1 is incompatible with
PyAV 19. Bump that pin only after faster-whisper releases the
`metadata_errors` compatibility fix.

### Publishing

The starter defaults to `RADIO_DRY_RUN=true` and
`RADIO_PUBLISH_ENABLED=false`. Every decision is written as JSON under
`runtime/outbox/` with one of:

- `dry_run`
- `publish_disabled`
- `api_not_configured`
- `api`
- `api_error`
- `api_rejected`
- `queue_api`
- `queue_api_error`
- `queue_api_rejected`

To publish through the backend:

```bash
RADIO_DRY_RUN=false
RADIO_PUBLISH_ENABLED=true
```

The worker sends only Pi-confirmed publishable records plus valid cleared
records; watch, rejected, generic/ward, out-of-scope, override-rejected and
low-confidence rows stay local and are never placed in `/radio/publish`
payloads. The client publish cap defaults to pass-through
(`RADIO_MAX_PUBLISH_PER_HOUR=0`); the backend remains the hourly authority.
Network, 429 and 5xx failures are persisted in SQLite `publish_queue` with
the source `heardAt` in UTC, retried with exponential backoff up to 12
attempts, and queued incidents from the same source/segment/transcript are
sent in one batched `/radio/publish` call. Other 4xx responses are permanent
failures. Incidents older than `RADIO_PUBLISH_MAX_AGE_SECONDS` (default 1200)
are marked queue status `EXPIRED` (never `DONE`) with a `stale_queue` audit
entry instead of being published as live flags. `GET /health` exposes
`publishQueue` counts plus `publish` counters (`apiCalls`, `published`,
`queueSent`, `queueFailed`, `staleDropped`, `expired`, `lastAttemptAt`,
`lastSuccessAt`, `lastError`). The backend independently rejects generic and
ward labels and evidence quotes with explicit outside-region cues in publish
payloads and records optional `locationPrecision`.

Set `apiUrl` and `apiSecret` in `config/radio.json`. The endpoint is:

```text
POST /radio/publish
X-Radio-Secret: <RADIO_INGEST_SECRET>
```

The backend handling in `functions/service/radio/radioService.ts`:

- validates the four hazard types, HCMC bounds, confidence, and rejects ward/generic labels;
- creates a status `2` flag with `source: "RADIO"`, `sourceDetail`,
  `confidence`, `lastSeenAt` and `mentionCount`;
- deduplicates across sources by type, distance, corridor label and
  type-specific time windows; merges mentions and upgrades
  `CONGESTION` when a hazard arrives;
- accepts `repeat: true` for host reminders; it only touches an existing
  active flag, extends TTL and mention count, and never creates or pushes;
- rate-limits to 10 radio flags per hour;
- enqueues the existing `hazard-push` for confirmed flags;
- expires matching radio flags when `cleared` is true;
- invalidates the flag cache.

The flag shape is:

```json
{
  "type": "FLOOD",
  "status": "2",
  "lat": 10.7997,
  "lng": 106.7218,
  "radiusMeters": 200,
  "reporterUid": "system-radio",
  "reporterTrust": 100,
  "note": "VOH3 FM 95.6 - Giao thông đô thị ...",
  "source": "RADIO",
  "sourceDetail": {
    "station": "VOH3 FM 95.6 - Giao thông đô thị",
    "frequency": "FM 95.6 MHz",
    "heardAt": "2026-11-25T02:00:00+00:00",
    "segment": "segment-20261125-090000.mp3"
  },
  "confidence": 0.94,
  "lastSeenAt": "2026-11-25T02:00:00+00:00",
  "mentionCount": 1
}
```

The mobile and web admin UIs do not yet show `source` or radio candidates;
that is the remaining integration work. Routing already sees the confirmed
flag on the next route request.

### Backend integration later

The publish endpoint and flag source fields are in place. Remaining work:

- A source/radio filter and badge in `FlagsPanel`.
- A radio monitor panel with live status, candidates, pause and expire.
- `radio_incidents` / `radio_runs` collections for queued low-confidence
  candidates and run health.
- A mobile “Radio” badge and “heard at” time.
- A reserved system reporter identity for radio flags.

### Current limitations

- The audio gate is schedule-based; jingle fingerprinting and an audio
  classifier are not implemented yet.
- The gazetteer is OSM-derived and rebuilt weekly. Out-of-boundary components
  are clipped and same-name components are flagged `ambiguous`; generic names
  need a road, bridge, tunnel or junction anchor before a coordinate is
  returned. District/ward context is still not attached to every component,
  so a very local report with only a generic name may produce no point.
- A long road without any named cross-street or landmark still falls back to
  the road component, so the result is approximate. A named anchor now snaps
  to the exact intersection, and two anchors resolve to the segment midpoint.
- The backend publish path and engine control panel are in place; radio
  candidate review, the flag source badge and the live radio monitor are
  still pending.
- Gemini extraction is optional; the default local rules remain conservative
  and may choose one nearby candidate when a report names several places.
- LC/CC deployment scripts, Artifact Registry image builds and the GCE VM
  persistent-disk path are in place; see
  [DEPLOY.md](../operations/DEPLOY.md#radio-cloud-provisioning).
- Radio stream permission and terms still need to be confirmed.
- Model licences: the 30M Zipformer is CC-BY-NC-ND-4.0 for private
  non-commercial use; the 68M Zipformer is Apache-2.0; PhoWhisper is
  BSD-3-Clause; Whisper is MIT; faster-whisper and CTranslate2 are MIT; OSM
  data requires ODbL attribution.

### Next steps

1. Run the LL stack on the Pi with 30–60 minutes of recorded VOH3 FM 95.6
   audio and inspect transcripts.
2. Measure real-time factor and temperature for the Pi 30M Zipformer and the
   local 68M Zipformer. The Pi measured 9.64× and local 65.01×; see
   [ASR_BENCHMARKS.md](../radio/ASR_BENCHMARKS.md).
3. Label 100–200 clips and tune the keyword gate and confidence threshold.
4. Add jingle fingerprinting or a small traffic/non-traffic audio classifier
   to cut ASR load.
5. Validate LC/CC on the cloud VM with the same health, capture and audit checks.
6. Add the backend Gemini extraction proxy and the admin radio monitor.

## Testing

| File | Covers |
|---|---|
| `test/unit/service/taskQueueService.test.ts` | Idle when disabled / non-blocking type / missing config; dedup name + OIDC body; `ALREADY_EXISTS` → enqueued; other errors fail open |
| `test/unit/service/pushService.test.ts` | Skipped when FCM off / unknown / non-pushable flag; suggested flags deliver; reporter excluded; live geometry re-match notifies only crossing routes; dead-token prune |
| `test/integration/push.test.ts` | Register 201 + 5-token cap + dedupe; unregister true/false; deliver 403 without queue header; skipped with FCM off; `POST /routes` writes the `active_routes` doc |
| `test/unit/service/radioService.test.ts` | Radio publish validation, dedupe, clearing and push enqueue |
| `test/unit/service/radioExtractService.test.ts` | Gemini/Cloudflare routing, intersection and segment resolution, forecast and junction-label guards |
| `test/unit/utils/valhalla.test.ts`, `test/unit/service/routing/corridor.test.ts` | Valhalla request shape, alternates, exclusion rings and corridor steering |
