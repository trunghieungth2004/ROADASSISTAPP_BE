# API Reference

Base URL: `https://api-pgjgmzblba-as.a.run.app`

All requests use `Content-Type: application/json`. Endpoints marked with **(Auth)** require an `Authorization: Bearer <idToken>` header. Endpoints marked with **(Admin)** require a valid token whose user has role `"1"`.

Request-body field schemas (per-endpoint validation rules) are documented separately in [`SCHEMA.md`](./SCHEMA.md).

> **Authentication:** `requireAuth` verifies the Firebase ID token via `admin.auth().verifyIdToken`, auto-provisions the user doc by the verified uid when missing (403 if inactive), and exposes `req.uid` / `req.userRole` downstream. Missing or invalid tokens get `401`. The request body never carries identity — `userId` appears nowhere in any schema; `targetUserId` names a resource, not the caller.

> **Response envelope (canonical):** Every response — success or error — uses the same JSON shape:
> ```json
> // Success
> { "statusCode": 200, "status": "SUCCESS", "message": "...optional...", "data": "...optional..." }
> // Error
> { "statusCode": 400, "status": "ERROR", "message": "Human-readable message", "errors": ["...optional detail array..."] }
> ```
> - `status` is `"SUCCESS"` or `"ERROR"`. `statusCode` mirrors the HTTP status. `data` is present on read/query/created responses; `message` is present on action responses. `errors` (an array of strings) appears on `400` validation failures.
> - Success status codes: `200` (OK), `201` (created).
> - Error status codes: `400` (validation / business-rule violation), `401` (missing or invalid token), `403` (inactive user / insufficient permissions / non-reporter unflag), `404` (not found), `409` (route impassable for the vehicle width), `500` (unexpected, e.g. Auth create failure, Valhalla outage).

> **Request validation:** Every endpoint except `GET /`, `POST /users/all`, `POST /flags/all`, and `POST /flags/expire` validates its request body at the edge with a shared Joi schema (see `functions/validation/schemas/index.ts`). On failure the endpoint returns `400` with the canonical error envelope and an `errors` array of human-readable messages, e.g. `"targetUserId is required"`, `"tier must be one of [TIER1, TIER2, TIER3]"`. Unexpected fields are stripped. Validation covers presence, format (email/ranges/enums/booleans), and array non-emptiness; deeper business rules (existence, consensus, status legality) are enforced in the service layer.

---

## Table of Contents

- [Health](#health)
- [Users](#users)
- [Roles](#roles)
- [Status Codes](#status-codes)
- [Vehicle Profiles](#vehicle-profiles)
- [Flags](#flags)
- [Landmarks](#landmarks)
- [Routing](#post-routes-auth-rider-license)
- [Watch map tiles](#watch-map-tiles)
- [Providers](#providers)
- [Places](#places)
- [Dispatch](#dispatch)
- [Ratings](#ratings)
- [Payments](#payments)
- [Disputes](#disputes)
- [Admin](#admin)
- [Error Responses](#error-responses)

---

## Health

### `GET /`

Liveness check. **Public.**

**Response `200`** (plain text):
```
RoadAssist backend is running
```

---

## Users

### `POST /users/register`

Register a new rider. Creates the Firebase Auth user and a `users` doc with role `"2"`, `status: "1"` (Active), `trustScore: 0`. **Public.** The client signs in afterwards to obtain an ID token — the server never mints tokens.

**Request:**
```json
{
  "email": "rider@example.com",
  "password": "secret123",
  "displayName": "Rider One",
  "phone": "+84901234567"
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `email` | string | yes | Valid email address |
| `password` | string | yes | Min 6 characters |
| `displayName` | string | no | May be `""`/`null` |
| `phone` | string | yes | 7–20 chars, `+?[0-9\s\-()]+` |

**Response `201`:**
```json
{
  "statusCode": 201,
  "status": "SUCCESS",
  "message": "User registered successfully",
  "data": { "uid": "abc123" }
}
```

---

### `POST /users/one` **(Auth)**

Get the authenticated caller's own user document. No body required.

**Response `200`:**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": {
    "id": "abc123",
    "email": "rider@example.com",
    "displayName": "Rider One",
    "role": "2",
    "status": "1",
    "trustScore": 10,
    "createdAt": "2026-01-10T08:00:00.000Z"
  }
}
```

---

### `POST /users/all` **(Admin)**

List all users. No body schema.

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [ ...user docs... ] }`

---

### `POST /users/me` **(Auth)**

Login bootstrap: the authenticated caller's profile plus their registered vehicles and the active (routing) vehicle in one call. No body required. Each vehicle carries `type`, `baseWidth`, `baseHeight`, `plate?`, `label?` and its `providerLinks`; `activeVehicle` is `null` until a vehicle is marked active. `subscription` is `null` until a SePay VIP plan is paid; `status` is derived from `expiresAt` on every read (`ACTIVE`/`EXPIRED`), so no scheduled expiry job is needed. `subscriptionPlans` is the server-authoritative plan catalog (amounts and durations) used by the paywall.

**Response `200`:**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": {
    "user": {
      "id": "abc123",
      "role": "2",
      "onboarded": false,
      "services": ["RIDER"],
      "trustScore": 95,
      "standingScore": 95,
      "bookingBlocked": false,
      "restrictedUntil": null,
      "restrictionReason": null,
      "conductFlag": false
    },
    "vehicles": [
      { "id": "v1", "type": "SCOOTER", "baseWidth": 0.7, "baseHeight": 1.1 }
    ],
    "activeVehicle": {
      "id": "v1",
      "type": "SCOOTER",
      "baseWidth": 0.7,
      "baseHeight": 1.1
    },
    "subscription": {
      "planId": "MONTHLY",
      "status": "ACTIVE",
      "startedAt": "2026-11-01T10:00:00.000Z",
      "expiresAt": "2026-12-01T10:00:00.000Z",
      "lastPaymentId": "pay1"
    },
    "subscriptionPlans": [
      { "id": "WEEKLY", "amount": 40000, "days": 7 },
      { "id": "MONTHLY", "amount": 200000, "days": 30 },
      { "id": "YEARLY", "amount": 1500000, "days": 365 }
    ]
  }
}
```

---

### `PUT /users/activeVehicle` **(Auth + `RIDER` license)**

Mark one of your own vehicle profiles as the active routing vehicle. Send `{ "profileId": null }` to clear. Rejected (`404`) for a profile that is not yours.

**Request:**
```json
{ "profileId": "v1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Active vehicle updated", "data": { "updated": 1, "profileId": "v1" } }
```

---

### `PUT /users/onboard` **(Auth)**

Record an onboarding choice without touching the admin `users.role` field. Sets `onboarded: true` and self-serves `RIDER` into `users.services` (`SHOP`/`TOW` return `400`; shops and tow operators are [provider records](#providers), not licenses). The legacy `role` field is still accepted as a fallback.

**Request:**
```json
{ "service": "RIDER" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Onboarding updated", "data": { "updated": 1, "onboarded": true, "services": ["RIDER"] } }
```

---

### `PUT /users/services` **(Auth)**

Grant or revoke service licenses (`grant`/`revoke` reject duplicated entries). Stored licenses dedupe on read, so legacy duplicated rows heal without a migration. Admins may change any user; only admins may change service licenses (`403` otherwise). At least one of `grant`/`revoke` is required; unknown licenses are rejected (`400`). Does not change `onboarded`.

**Request:**
```json
{ "targetUserId": "abc123", "grant": ["RIDER"], "revoke": ["RIDER"] }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Service licenses updated", "data": { "updated": 1, "services": ["RIDER"] } }
```

---

### `PUT /users/role` **(Admin)**

Change a user's role. Cannot change your own role (`400`). Optional `note` is stored in the admin audit entry.

**Request:**
```json
{ "targetUserId": "abc123", "role": "1", "note": "Promoted after review" }
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `targetUserId` | string | yes | User to update |
| `role` | string | yes | `"1"` admin, `"2"` rider |

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "User role updated successfully", "data": { "updated": 1 } }
```

---

### `PUT /users/trust` **(Admin)**

Set a user's trust score (feeds flag vote weighting).

**Request:**
```json
{ "targetUserId": "abc123", "trustScore": 60 }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Trust score updated successfully", "data": { "updated": 1 } }
```

---

### `PUT /users/status` **(Admin)**

Activate (`"1"`) / deactivate (`"0"`) a user. Also syncs Firebase Auth `disabled`. Cannot change your own status (`400`). Optional `note` is stored in the admin audit entry.

**Request:**
```json
{ "targetUserId": "abc123", "status": "0", "note": "Repeated abuse reports" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "User status updated successfully", "data": { "updated": 1 } }
```

---

### `PUT /users/profile` **(Auth + `RIDER` license)**

Rename the caller (`displayName`, 1–120 chars). Syncs Firebase Auth and busts the user cache.

**Request:**
```json
{ "displayName": "New Name" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Profile updated successfully", "data": { "updated": 1 } }
```

---

### `POST /users/ratings` **(Auth)**

Ratings received by a rider (`RIDER` target): every score with its ticket, reply, and timestamps, plus the average and count. Only readers who share a ticket with the user (or admins); the ticket context is required otherwise. Shops use `POST /providers/ratings`.

```json
{ "userId": "rider1", "targetKind": "RIDER", "ticketId": "tick1" }
```

---
---

## Service licenses

Provider capabilities are licensed per user in `users.services` (`RIDER`; single source of truth in `functions/constants/status.ts`). Enforcement is `requireService(...)` middleware (`functions/middleware/auth.ts`) plus service-level checks; admins (`role "1"`) bypass license gates. Missing licenses return `403 { "message": "Service license required" }`.

| License | Grants |
|---|---|
| `RIDER` | All base rider mutations (tickets, flags, landmarks, routes, places, push, vehicles, profile). Granted at register/self-heal; backfilled to every active user |

Shops and tow operators are not licenses — they are [provider records](#providers). `POST /dispatch/near` is auth-only and returns `[]` unless the caller operates an `ACTIVE` `TOW` or `MOBILE_SHOP` provider; `POST /dispatch/one` is visible to the ticket rider, assignee, provider operator, notified candidates, and admins.

Licenses are granted via `PUT /users/onboard` (`{service}` self-serves `RIDER`; legacy `{role}` still accepted) and managed by admins via `PUT /users/services` (grant/revoke).


## Providers

Repair shops (`SHOP`), tow operators (`TOW`), and mobile shops (`MOBILE_SHOP`) are provider records in the top-level `providers` collection — creating the record is the grant, so there is no `SHOP` or `TOW` license. Both kinds start `PENDING` and must be approved before they can accept jobs or appear in listings. At most one live record per kind per operator: `409` when a `PENDING` or `ACTIVE` record of that kind already exists; a `DENIED` record does not block re-applying. `TOW` records use the normalized plate (uppercased, non-alphanumerics stripped) as the document id, so one plate maps to one account; the id is reserved with an atomic create, so a concurrent duplicate plate also gets `409` instead of overwriting. Plates are immutable after creation. `POST /dispatch/accept` for `TOW` providers requires `ACTIVE` status plus a plate on file. Tow-assigned tickets carry the operator's `towPlate` so the rider can check the vehicle before it arrives. Suspended providers (see below) are hidden from every public listing and cannot accept. Shops optionally declare `vehicleClasses` (`SOLO_BIKE`/`CAR`, absent means both); the directory filters hard on the rider's vehicle class, and tow destinations are blocked when the shop does not service the towed class.

### `POST /providers` **(Auth)**

Create a provider record. `TOW` requires `plate` + `vehicleType` and may set `vehicleLabel`, `vehicleWidth`, `vehicleHeight`, `towBaseFee`/`towPerKmFee`; `MOBILE_SHOP` requires `plate` + `vehicleType` + `licenseNumber` and may set the same vehicle details plus `callOutFee`/`travelPerKmFee`. Both are validated against the live `providerPricing` bounds in `platform_config/global` (defaults: tow base 100k–300k, per-km 8k–15k; mobile call-out 0–100k, travel 3k–10k); `SHOP` takes `openHours`, optional `vehicleClasses` (`SOLO_BIKE`/`CAR`, 1–2 unique), and an itemized `services` catalog. Out-of-bounds pricing is `400`. `409` when the caller already operates that kind (unless the existing record is `DENIED`) or when the plate is taken. `400` for a malformed plate. Provider applications stay `PENDING` and do **not** create a vehicle profile; approval creates or links the user's vehicle using the stored plate, label, width and height. Every new application pushes admins to the provider queue with the new `providerId`.

```json
{ "kind": "TOW", "name": "Tow Co", "lat": 10.7626, "lng": 106.6602, "plate": "30A-12345", "vehicleType": "CAR", "vehicleLabel": "Flatbed", "vehicleWidth": 2.0, "vehicleHeight": 1.6, "towBaseFee": 200000, "towPerKmFee": 12000 }
```

### `POST /providers/mine` **(Auth)**

List the caller's own provider records with their statuses and any denial note.

### `POST /providers/pricing` **(Auth)**

Read the live `providerPricing` bounds from `platform_config/global` so provider settings can show the allowed fee ranges before saving. Returns `TOW` (`baseMin`/`baseMax`, `perKmMin`/`perKmMax`) and `MOBILE_SHOP` (`callOutMin`/`callOutMax`, `travelPerKmMin`/`travelPerKmMax`). The same bounds are enforced by `POST /providers` and `PUT /providers`.

```json
{
  "TOW": { "baseMin": 100000, "baseMax": 300000, "perKmMin": 8000, "perKmMax": 15000 },
  "MOBILE_SHOP": { "callOutMin": 0, "callOutMax": 100000, "travelPerKmMin": 3000, "travelPerKmMax": 10000 }
}
```

### `POST /providers/near` **(Auth)**

List `ACTIVE`, non-suspended providers near a point, capped (`limit` 1–20, default 10). Search covers the full radius (exhaustive geocell coverage, not sampled). Each hit carries `distance`, `openNow` (`true`/`false`, or `null` when no hours are set), and `closesInMinutes` (minutes until close when open, else `null`). Results sort open-first (open, then unknown hours, then closed) with nearest-first inside each band. `radiusMeters` is 200–20000 (default 2000); the walk panel uses 500–2000 m. `vehicleClass` (`SOLO_BIKE`/`CAR`) filters hard — shops that declare classes and exclude it are dropped; undeclared shops match every class. `minRating` (0–5) drops shops below the average, `sortBy` (`distance`/`rating`/`price`) re-ranks, and `ticketId` marks rows that shop already declined with `declined: true`. `sortBy=price` estimates the cheapest matching catalog service plus travel beyond a 1 km free walking radius at the platform TOW per-km rate for the rider's vehicle class. It returns `estimatedServicePrice`, `estimatedTravelFee`, `estimatedTotal`, `pricingMode` (`FIXED`/`SERVICE_FEE`/`QUOTE`), `matchedServiceCode`, `matchedServiceName` and `estimatedDistanceKm`; quote-only shops without a service fee rank after priced shops. Top candidates use routed pickup→shop distance with straight-line fallback.

```json
{ "lat": 10.7626, "lng": 106.6602, "radiusMeters": 2000, "kind": "SHOP", "acceptingOnly": true, "openOnly": true, "vehicleClass": "SOLO_BIKE", "limit": 10 }
```

### `POST /providers/search` **(Auth)**

Name search over `ACTIVE`, non-suspended providers. Prefix match on the lowercased name (up to 50 candidates), then geo-filtered against the rider and ranked exact-match first, open-first, nearest-first. Same `vehicleClass` filter as `/providers/near`, plus an optional `kind` (`SHOP`/`TOW`) — the tow drop-off picker passes `SHOP` so tower listings can never appear as destinations (tapping one used to fail at file time with "Destination must be a repair shop"). `radiusMeters` (≥200) is optional — omitted leaves distance unfiltered for long-range callers like tow dispatch; the walk panel caps browsing at 2000 m.

```json
{ "lat": 10.7626, "lng": 106.6602, "query": "Thanh Cong", "kind": "SHOP", "vehicleClass": "SOLO_BIKE", "radiusMeters": 10000, "limit": 10, "minRating": 4, "sortBy": "rating" }
```

`minRating` (0–5) drops shops below the average; `sortBy` is `distance` (default), `rating`, or `price` (same estimate fields and matching rules as `/providers/near`). Rows carry the provider `services` catalog (`{code, name, displayPrice, quoteRequired, channels, vehicleClasses}`; legacy services without `channels` mean both `BOOKING` and `ASSIST`, while MOBILE_SHOP services are always `ASSIST`; missing `vehicleClasses` inherits the provider classes) plus `towBaseFee`/`towPerKmFee` or `callOutFee`/`travelPerKmFee` when set, and `declined: true` when that shop already declined the ticket, so the picker can mark it (greyed but tappable). Passing `ticketId` scopes the declined marking to that ticket; re-picking a declined shop is refused with `400` for the life of the ticket.

### `PUT /providers` **(Auth)**

Update a provider. Only the operator (or an admin) may edit name, label, location (`lat` + `lng` together, which also refreshes the geohash), hours, vehicle classes, the service catalog, provider pricing within the bounds above, or the availability toggle. TOW/MOBILE_SHOP edits also accept `plate`, `vehicleType`, `vehicleLabel`, `vehicleWidth` and `vehicleHeight`; an approved provider's linked vehicle profile is kept in sync (and created on demand if missing). Ownership never moves — `operatorUid` is assigned at creation and is not editable. Setting `accepting: false` also clears the tow live-location row.

```json
{ "providerId": "shop1", "accepting": false }
```

### `POST /providers/stats` **(Auth)**

The caller's provider scorecards: per-provider `completedJobs`, rating, acceptance and suspension state, plus aggregate payout totals and outstanding commission. Empty for users who operate no provider.

**Request:** `{}`

### `POST /analytics/me` **(Auth)**

Date-ranged analytics for the rider and provider scopes in one payload. Pass `days` (1–365) or `startDate`/`endDate` (`YYYY-MM-DD`); omitted dates default to the last 30 days and any range is capped at 365 days. `generatedAt` stamps freshness, and `comparison` returns the immediately preceding window plus `current`, `previous`, and percentage `change` for rider spend/tickets/completed/bookings and provider gross/net/taken/completed/bookings. `rider` returns `tickets` (total/active/completed plus `byType`/`byStatus`), `payments`, `bookings`, `services`, and a daily `series` of tickets/completed/spend/bookings. `provider` returns per-provider scorecards (taken and completed jobs, lifetime jobs, bookings, rating, service usage), aggregate `tickets` (`total`, `taken`, `completed`), `earnings` (including `commissionOwed`), `payouts`, `bookings`, weighted `rating`, `services`, and a daily `series` of jobs/completed/earnings/bookings. `taken` counts jobs assigned to the provider in the period, including former assignments; `completed` counts resolved jobs. `services` includes `total`, `byType`, `byCategory`, a ranked `services` array (`key`, `name`, `category`, `count`, `revenue`), and `topService` (`key`, `name`, `count`, `kind`). `windowDays`, `startDate`, and `endDate` echo the resolved range.

**Request:**
```json
{ "startDate": "2026-10-01", "endDate": "2026-10-31" }
```

### `POST /analytics/me/day` **(Auth)**

Daily drill-down behind the mobile activity chart. Pass `date` (`YYYY-MM-DD`) and optional `mode` (`RIDER`/`PROVIDER`). Returns `totals` plus compact rider/provider `tickets`, `bookings`, and `payments` for that UTC day. Rider scope uses the caller's filed tickets, bookings and payments; provider scope uses all providers operated by the caller. Invalid dates are `400`.

**Request:**
```json
{ "date": "2026-11-18", "mode": "PROVIDER" }
```

### `GET /analytics/hotspots` **(Auth)**

Combined road hotspot report over the `flags` collection, covering radio-published flags (`source=RADIO`) and user reports. Query `days` (1–90, default 30) and `minCount` (1–50, default 1). Flags are grouped by geohash cell (7-character prefix, or rounded coordinates when no geohash exists); the retired segment index is not used. Confirmed, locked and expired flags are counted for historical risk; suggested and rejected flags are skipped. The report is cached in memory for 5 minutes (`HOTSPOT_CACHE_SECONDS`). Returns `totals` (`flags`, `counted`, `hotspots`, `radio`, `user`, `blackspots`, `bottlenecks`) and `hotspots` with `key` (`cell:<geohash>`), `road` (`Unknown cell`), `lat`, `lng`, `radio`, `user`, `total`, `types`, `statuses`, `confirmedAccidents`, `confirmedCongestion`, `firstSeen`, `lastSeen`, `peakHour`, `peakShare`, `blackspot`, `bottleneck`, `kind` (`blackspot`/`bottleneck`/`hotspot`) and `radiusMeters` (100/120/90). A blackspot requires at least two confirmed accidents; a bottleneck requires at least three confirmed congestion flags with at least half in a two-hour window.

**Query:** `?days=30&minCount=3`

### `POST /providers/pending` **(Admin)**

List pending providers with applicant name, email, and open-report count (`openReportCount`).

### `POST /providers/admin/list` **(Admin)**

First-class provider approval queue over every provider, newest application first. Optional `status` (`PENDING`/`ACTIVE`/`DENIED`), `kind` (`SHOP`/`TOW`/`MOBILE_SHOP`), `startDate`/`endDate` (`YYYY-MM-DD`, matched against `requestedAt` with `createdAt` as fallback), and `limit` (1–500). Returns `total`, status `counts` (including `ALL`), `kindCounts`, and `items` with applicant name/email/phone, `openReportCount`, `reviewNote`, and request/decision stamps. The admin panel pairs this list with `POST /providers/reports` in the same section, showing open reports with dismiss and suspend actions; application and report pushes include `providerId` so the panel preselects the row.

**Request:**
```json
{ "status": "PENDING", "kind": "TOW", "startDate": "2026-10-01", "endDate": "2026-10-31" }
```

### `POST /providers/review` **(Admin)**

Approve or deny a provider. Approval creates or links the user's `vehicle_profiles` row for TOW/MOBILE_SHOP from the stored plate, type, label, width and height; denial unlinks any legacy vehicle profile and keeps the provider out of the fleet. A second review of an already-decided record is a no-op (`{decided: false}`).

```json
{ "providerId": "30A12345", "approve": true }
```

### `POST /providers/report` **(Auth)**

Report a provider. Any authenticated user may report — holding a ticket is deliberately not required, because "this shop doesn't exist" is the most common real report. Reasons: `FAKE_BUSINESS`, `WRONG_LOCATION`, `UNSAFE`, `HARASSMENT`, `SPAM`, `INFO_INACCURATE`, `OTHER`. Only `ACTIVE`, non-suspended providers are reportable (`400` otherwise); one open report per reporter per provider (`409` on dupe). Admins receive a push that opens the provider queue with the reported provider preselected.

```json
{ "providerId": "30A12345", "reason": "FAKE_BUSINESS", "note": "Empty lot", "ticketId": "tick1" }
```

### `POST /providers/reports` **(Admin)**

List `OPEN` reports oldest-first with provider name, status, and suspension state.

### `POST /providers/reports/dismiss` **(Admin)**

Dismiss an open report with no action (`{dismissed: false}` when it was already decided).

```json
{ "reportId": "rep1" }
```

### `POST /providers/suspend` **(Admin)**

Suspend a provider: sets the `suspended` flag with reason, actor, and timestamp, and clears its live-location row. Suspended providers vanish from `/providers/near`, `/dispatch/offers`, and `/places/search`, and cannot be selected, accepted, or set as a destination. Optionally resolves a report (`reportId`) in the same call. There is deliberately no auto-suspension on report count — the admin list shows the open-report count and the human decides.

```json
{ "providerId": "30A12345", "reason": "Fake business", "reportId": "rep1" }
```

### `POST /providers/restore` **(Admin)**

Clear a suspension. Idempotent (`{restored: false}` when the provider was never suspended).

```json
{ "providerId": "30A12345" }
```

### `POST /providers/location` **(Auth)**

Ping a tow operator's live position. The body carries no `providerId` — the service resolves the caller's own `TOW` record and requires `ACTIVE` and non-suspended (`403`/`404` otherwise); `accepting` is required except while holding an active job, so tracking survives the accept flip. Backed by the `provider_locations` collection (doc id = provider id, 15-minute freshness window); stale rows are swept hourly. `POST /dispatch/offers` prefers the live position when fresh and falls back to the registered base; `/providers/near` always uses the registered base.

```json
{ "lat": 10.7626, "lng": 106.6602 }
```

### `POST /providers/ratings` **(Auth)**

Rating distribution for a shop: every score with its reply (if any) plus the denormalized average and count.

```json
{ "providerId": "shop1" }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "ratings": [{ "id": "r1", "score": 5, "reply": null, "repliedAt": null, "createdAt": "..." }], "avg": 5, "count": 1 } }`

## Roles

The `roles` collection maps numeric codes to names/descriptions for clients. It is seeded via `npm run db:init` (upsert from `functions/constants/roles.ts`).

### `POST /roles/all` **(Auth)**

List all role mappings.

**Response `200`:**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": [
    { "id": "1", "name": "Admin", "description": "Full access to user management and moderation" },
    { "id": "2", "name": "User", "description": "Standard user access to navigation and assistance" }
  ]
}
```

---

### `POST /roles/user` **(Auth)**

Resolve the authenticated caller's role code plus its mapping. No body required.

**Response `200`:**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": { "id": "abc123", "role": "2", "name": "User", "description": "Standard user access to navigation and assistance" }
}
```

If the `roles` collection has not been seeded, `name`/`description` come back `null` while `role` still returns the code.

---

## Status Codes

Statuses are stored as short codes, like role codes. The `statuses` collection maps codes to names/descriptions per domain (`users`, `flags`, `dispatch`) and is seeded via `npm run db:init` (from `functions/constants/status.ts`).

### `POST /statuses` **(Auth)**

List all status mappings grouped by domain. No body required.

**Response `200`:**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": {
    "users": [
      { "id": "users:1", "domain": "users", "code": "1", "name": "Active", "description": "User can authenticate and use protected endpoints" },
      { "id": "users:0", "domain": "users", "code": "0", "name": "Inactive", "description": "User is blocked from authenticating" }
    ],
    "flags": [
      { "id": "flags:1", "domain": "flags", "code": "1", "name": "Suggested", "description": "Submitted by a rider, awaiting consensus votes" }
    ],
    "dispatch": [
      { "id": "dispatch:1", "domain": "dispatch", "code": "1", "name": "Pending", "description": "Ticket opened, awaiting a mechanic match" }
    ]
  }
}
```

### Code tables

| Domain | Code | Name | Meaning |
|--------|------|------|---------|
| `users` | `"1"` | Active | Can authenticate |
| `users` | `"0"` | Inactive | Blocked (403) |
| `flags` | `"1"` | Suggested | Awaiting consensus |
| `flags` | `"2"` | Confirmed | Reached vote threshold |
| `flags` | `"3"` | Locked | Admin-pinned, ignores votes |
| `flags` | `"4"` | Expired | TTL lapsed |
| `flags` | `"5"` | Rejected | Dismissed by admin |
| `dispatch` | `"1"` | Pending | Awaiting a match |
| `dispatch` | `"2"` | Matched | Mechanic en route |
| `dispatch` | `"3"` | Arrived | Mechanic on scene |
| `dispatch` | `"4"` | Resolved | Completed |
| `dispatch` | `"5"` | Cancelled | Withdrawn |

---

## Vehicle Profiles

### `POST /vehicleProfiles/all` **(Auth)**

List all vehicle profiles for the caller. No body required.

**Response `200`:**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": [
    { "id": "prof1", "type": "SCOOTER", "baseWidth": 0.7, "baseHeight": 1.1, "createdAt": "2026-01-10T08:00:00.000Z" }
  ]
}
```

---

### `POST /vehicleProfiles` **(Auth + `RIDER` license)**

Create a vehicle profile (physical footprint used for passability checks).

**Request:**
```json
{ "type": "SCOOTER", "baseWidth": 0.7, "baseHeight": 1.1 }
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `type` | string | yes | One of `SCOOTER`, `CUB`, `MANUAL`, `CAR`, `VAN`, `TRUCK` (car-class types route with `auto` costing) |
| `baseWidth` | number | yes | Meters |
| `baseHeight` | number | yes | Meters |
| `label` | string | no | Display name, e.g. "Honda Wave" |
| `plate` | string | no | Plate number, uppercased |

**Response `201`:**
```json
{ "statusCode": 201, "status": "SUCCESS", "message": "Vehicle profile created", "data": { "id": "prof1", "...": "..." } }
```

---

### `POST /vehicleProfiles/update` **(Auth + `RIDER` license)**

Update the editable fields of a vehicle profile. The rider must own the profile. `label`/`plate` may be cleared with `""`; type is immutable.

**Request:**
```json
{ "profileId": "prof1", "label": "Honda Wave", "plate": "59-X1 123.45", "baseWidth": 0.7 }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Vehicle updated", "data": { "id": "prof1", "...": "..." } }
```

---

### `POST /vehicleProfiles/history` **(Auth + `RIDER` license)**

Resolved service history for one vehicle, newest first. Returns only `SERVICE` lines from resolved non-TOW tickets, with provider, service date, category, quantity, unit price, amount, `warrantyDays`, `warrantyParts`, `warrantyUntil`, and the rider's claim summary when one exists.

**Request:**
```json
{ "profileId": "prof1", "limit": 50 }
```

**Response `200`:**
```json
{
  "profileId": "prof1",
  "items": [{
    "ticketId": "t1",
    "ticketType": "WALK_IN",
    "serviceDate": "2026-10-01T00:00:00.000Z",
    "providerName": "Fix Shop",
    "total": 150000,
    "lines": [{
      "lineId": "l1",
      "serviceCode": "BRAKE",
      "name": "Brake pads",
      "qty": 1,
      "amount": 150000,
      "warrantyUntil": "2027-01-01T00:00:00.000Z",
      "claim": null
    }]
  }]
}
```

---

### `POST /vehicleProfiles/rideConfig` **(Auth + `RIDER` license)**

Attach a ride configuration (solo/passenger/cargo with estimated footprint) to a profile.

**Request:**
```json
{ "profileId": "prof1", "configType": "CARGO", "estWidth": 0.9, "estHeight": 1.4 }
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `profileId` | string | yes | Profile to attach to |
| `configType` | string | yes | One of `SOLO`, `PASSENGER`, `CARGO` |
| `estWidth` | number | no | Estimated width in meters |
| `estHeight` | number | no | Estimated height in meters |

**Response `201`:**
```json
{ "statusCode": 201, "status": "SUCCESS", "message": "Ride config added", "data": { "id": "cfg1", "...": "..." } }
```

---

## Flags

### `POST /flags` **(Auth + `RIDER` license)**

Submit a road flag. Starts at `"1"` (Suggested) with `voteCount: 0` and a per-type TTL (`ACCIDENT` 1h, `FLOOD` 6h, `OBSTRUCTION` 3h, `CONGESTION` 10/20/30m by severity). The reporter is the authenticated caller.

**Request:**
```json
{ "type": "FLOOD", "lat": 10.7626, "lng": 106.6602, "note": "Knee-deep water" }
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `type` | string | yes | One of `ACCIDENT`, `FLOOD`, `OBSTRUCTION`, `CONGESTION` |
| `severity` | string | no | `LOW`, `MEDIUM`, `HIGH`; used for `CONGESTION` (defaults to `MEDIUM`) |
| `lat` / `lng` | number | yes | Coordinates |
| `note` | string | no | May be `""`/`null` |
| `radiusMeters` | number | no | Impact radius 25–3000 m (routing block zone for `FLOOD`); defaults to 200 when omitted. For `CONGESTION` the severity default is used when omitted |
| `ttlMinutes` | number | no | 15–10080; for `CONGESTION` omit to use the severity default |

**Response `201`:**
```json
{ "statusCode": 201, "status": "SUCCESS", "message": "Flag submitted", "data": { "id": "flag1", "status": "1", "...": "..." } }
```

**Response `409` (flag covers an own destination):** the flag's effective impact circle (requested `radiusMeters`, floored to the per-type routing minimum — `FLOOD` 200 m, `OBSTRUCTION`/`ACCIDENT` 100 m) is checked against the reporter's own saved-route origins/destinations and saved places; on overlap the flag is refused, e.g. `{ "statusCode": 409, "status": "ERROR", "message": "Flag covers your route destination \"Home run\"", "errors": { "kind": "route destination", "label": "Home run" } }.

---

### `POST /flags/confirm` **(Auth + `RIDER` license)**

Cast a consensus up-vote. Weight 1 (+0.5 when the reporter's trust ≥ 50); net score ≥ +3 flips a Suggested flag to `"2"` (Confirmed, reflected in the response). `"3"` (Locked) flags are returned unchanged, as are votes on your own report (`403`). One active vote per rider: confirming after denying (or the reverse) switches the vote, applying twice the weight as the delta. Vote responses carry `voteDirection` (`"up"` / `"down"` / `null`) alongside `alreadyVoted`.

**Request:**
```json
{ "flagId": "flag1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Flag vote recorded", "data": { "id": "flag1", "voteCount": 3, "status": "2", "voteDirection": "up" } }
```

Unknown flag ID returns `404` with `data: null` and message `"Flag not found"`.

---

### `POST /flags/deny` **(Auth + `RIDER` license)**

Cast a consensus down-vote — the mirror of confirm with the same eligibility (never your own report, never a `"3"` Locked flag) and the same trust weighting applied with a negative sign. Net score ≤ −3 rejects a Suggested flag to `"5"` (Rejected, dropped from near/mine results) or demotes a Confirmed flag back to `"1"` (Suggested, re-opened for evaluation). `voteCount` is a running net score and is never reset, so a demoted flag needs a full climb back to +3 — the hysteresis is intentional. No push is enqueued on reject/demote; blocking stops applying on the next request automatically.

**Request:**
```json
{ "flagId": "flag1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Flag denial recorded", "data": { "id": "flag1", "voteCount": -3, "status": "5", "voteDirection": "down" } }
```

Unknown flag ID returns `404` with `data: null` and message `"Flag not found"`.

---

### `POST /flags/unflag` **(Auth + `RIDER` license)**

Retract your own report (hard delete). Only the reporter may unflag; `"3"` (Locked) flags return `400` (admin must moderate them away); unknown, `"4"` (Expired), or `"5"` (Rejected) flags return `404`.

**Request:**
```json
{ "flagId": "flag1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Flag removed", "data": { "unflagged": 1 } }
```

---

### `POST /flags/near` **(Auth)**

List active flags near a point (`"4"` Expired and `"5"` Rejected are excluded). Responses include the requester's own `voteDirection` (`"up"` / `"down"` / `null`) for each flag. Radio-published flags include `source: "RADIO"`, `severity`, `confidence`, `lastSeenAt`, `mentionCount` and a public `sourceDetail` (`station`, `frequency`, `heardAt`, `quote`); they never expose a rider handle or the raw transcript.

**Request:**
```json
{ "lat": 10.7626, "lng": 106.6602, "radiusMeters": 2000 }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [ ...flags... ] }`

---

### `POST /flags/get` **(Auth + `RIDER` license)**

Fetch one flag by ID for push-alert rendering (voters stripped, like near).
`"4"` Expired and `"5"` Rejected return `404` with `data: null` and message
`"Flag not found"`.

**Request:**
```json
{ "flagId": "flag1" }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { ...flag... } }`

---

### `POST /flags/mine` **(Auth)**

List the caller's own flags, newest first. No body schema.

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [ ...flags... ] }`

---

### `POST /flags/all` **(Admin)**

List all flags, newest first (up to 100), including `"4"` Expired and `"5"` Rejected. Backs the admin moderation queue. No body schema.

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [ ...flags... ] }`

---

### `PUT /flags/moderate` **(Admin)**

Force-set a flag status (see Status Codes: `"1"`–`"5"`).

**Request:**
```json
{ "flagId": "flag1", "status": "3" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Flag moderated", "data": { "updated": 1 } }
```

---

### `POST /flags/expire` **(Admin)**

Flip all lapsed `"1"`/`"2"`/`"3"` flags to `"4"` (Expired). No body schema.

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Expired flags processed", "data": { "expired": 4 } }
```

---

## Landmarks

### `POST /landmarks/near` **(Auth)**

List landmarks near a point, each with computed `distance` in meters.

**Request:**
```json
{ "lat": 10.7626, "lng": 106.6602, "radiusMeters": 500 }
```

**Response `200`:**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": [
    { "id": "lm1", "lat": 10.7627, "lng": 106.6603, "displayLabel": "Chợ Bến Thành gate", "distance": 14.2 }
  ]
}
```

---

### `POST /landmarks` **(Auth + `RIDER` license)**

Create a landmark.

**Request:**
```json
{ "lat": 10.7627, "lng": 106.6603, "displayLabel": "Chợ Bến Thành gate" }
```

**Response `201`:**
```json
{ "statusCode": 201, "status": "SUCCESS", "message": "Landmark created", "data": { "id": "lm1", "...": "..." } }
```

---

### `POST /routes` **(Auth + `RIDER` license)**

Route between two points for the caller's vehicle width and type (`vehicleType`, optional: `SCOOTER`, `CUB`, `MANUAL`, `CAR`, `VAN`, `TRUCK`). Returns up to 5 route options (`routes[0]` is the primary). Served from the `routing_cache` collection on key hit (`cached: true`, per-option `source: "cache"`); the key is `origin:dest:bucket:costing` (stops-joined form when stops are present), so car and scooter requests never share cache entries. Otherwise computed by self-hosted Valhalla (`source: "valhalla"`, `motor_scooter` costing, or `auto` for `CAR`/`VAN`/`TRUCK`) and persisted (geometries stored JSON-stringified). `VALHALLA_AUTO_MAX_DISTANCE` optionally caps `auto` requests by straight-line OD distance (`400` beyond it; unset by default). Stop-less requests ask Valhalla for `alternates: 4` in the same single HTTP call; requests with `stops` solve one route (Valhalla `alternates` is stop-less only). The Valhalla fetch times out after 15 s with one retry (cold-boot tolerance for a scale-to-zero engine). Engine differences and limits vs the previous OSRM setup are tabulated in [routing engine](../routing/ENGINE.md).

**Request:**
```json
{
  "originLat": 10.7626,
  "originLng": 106.6602,
  "destLat": 10.7758,
  "destLng": 106.7019,
  "stops": [{ "lat": 10.77, "lng": 106.68 }],
  "width": 0.9,
  "avoidHotspots": ["seg:cong-hoa#0"]
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `originLat` / `originLng` | number | yes | Start point |
| `destLat` / `destLng` | number | yes | Destination |
| `stops` | array of `{lat, lng}` (max 10) | no | Via points, visited in order; part of the cache key |
| `width` | number | no | Vehicle width in meters → bucket `<0.8` NARROW, `≤1.0` MEDIUM, else WIDE |
| `avoidHotspots` | string[] (max 10) | no | Historical hotspot/blackspot keys from `/analytics/hotspots`; the route is solved with a buffer around each selected area. If no route avoids them all, the request returns `409` with `errors.avoidFailed: true`. |
| `avoidTolls` | boolean | no | Car-class only; asks Valhalla to strongly avoid tolls (`use_tolls: 0`, `toll_booth_penalty: 1800`). Avoidance is soft: if no toll-free route exists, the route is returned with `tolls.warning`. |
| `includeTolls` | boolean | no | Defaults to `true`. Adds a `tolls` object to the primary route. Bike/foot get `applicable: false` without calling the toll provider. |

**Response `200` (fresh):**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": {
    "cached": false,
    "routes": [
      {
        "distanceMeters": 2450.5,
        "durationSeconds": 512.3,
        "geometry": { "type": "LineString", "coordinates": [[106.6602, 10.7626], [106.68, 10.77], [106.7019, 10.7758]] },
        "source": "valhalla",
        "hotspots": [
          {
            "key": "seg:cong-hoa#0",
            "kind": "bottleneck",
            "road": "Cộng Hòa",
            "lat": 10.801,
            "lng": 106.646,
            "total": 6,
            "confirmedAccidents": 0,
            "confirmedCongestion": 6,
            "radiusMeters": 120,
            "distanceMeters": 840
          }
        ],
        "tolls": {
          "applicable": true,
          "currency": "VND",
          "total": 113000,
          "estimated": true,
          "source": "vietmap",
          "fetchedAt": "2026-12-15T08:00:00.000Z",
          "stations": [
            {
              "id": "222",
              "name": "Trạm Thu Phí Dầu Giây",
              "address": "Cao Tốc Hồ Chí Minh Long Thành Dầu Giây",
              "type": "exit",
              "price": 113000,
              "lat": 10.918171,
              "lng": 107.164082
            }
          ]
        },
        "steps": [
          {
            "at": [106.68, 10.77],
            "kind": "turn-right",
            "street": "Le Loi",
            "distMeters": 1200,
            "durationSec": 300
          }
        ]
      }
    ]
  }
}
```

Each option carries `steps` — turn-by-turn maneuvers parsed from the Valhalla `legs[].maneuvers[]` response and normalized server-side. `at` is the maneuver position as `[lng, lat]` resolved against the returned geometry; `kind` is one of `start`, `destination`, `continue`, `slight-right`, `slight-left`, `turn-right`, `turn-left`, `sharp-right`, `sharp-left`, `uturn`, `ramp`, `exit`, `merge`, `roundabout`, `ferry`, `other`; `street` is the first Valhalla `street_names` entry and is omitted for unnamed segments; `distMeters` / `durationSec` are the maneuver leg length and time. `steps` is omitted when the final geometry was re-solved by the detour path (maneuvers would misalign with the modified polyline) and on `detour`-sourced options; cached options served from entries written before this field existed also lack it — clients must tolerate a missing `steps` array and fall back to geometry-derived guidance.

Stop-less requests return up to 5 options in `routes` (same per-option shape, Valhalla `alternates: 4`); requests with `stops` return exactly 1. Engine alternates with geometry identical to an already-seen route are dropped before caching, so duplicate options never reach the client.

A trip whose geometry collapses to fewer than two points — origin and destination at the same spot — is refused with `404` `"No route found"`; nothing is returned or cached. The same bar applies on cache reads: a stored entry whose geometry has fewer than two coordinates is treated as a miss and re-solved, so a previously poisoned key self-heals instead of replaying a one-point `LineString`.

Every option — primary first, then each alternative — is re-validated against active hazard flags — `FLOOD`, `OBSTRUCTION`, `ACCIDENT`, and `CONGESTION` in `"2"` Confirmed / `"3"` Locked status, plus the caller's own `"1"` Suggested flags (a reporter is never routed through their own report; other riders see Suggested flags as non-blocking warnings only). If the geometry crosses a flag's impact circle (`radiusMeters`, per-type default: `FLOOD` 200 m, `OBSTRUCTION`/`ACCIDENT` 100 m), the service re-solves through Valhalla with every blocking circle passed as `exclude_polygons`, so the detour grows natively around the closure; when that re-solve threads between other flags and discovers 2+ new zones on a two-point request, up to 3 anchored corridor solves are tried and the shortest clean one wins (anchor stays server-side — `via` is absent and `source` stays `"detour"`); stops are sent as Valhalla `locations` in order, so every stop is preserved. See `200 (detour)` below. A blocked primary falls back to the first safe alternative; blocked alternatives get their own detour attempt. When an option still cannot be cleared, it is returned soft-blocked — raw geometry with `hazards` (same shape as the detour response below) — so a route is always shown when the engine has one.

After a route is solved, each option is matched against the cached 30-day hotspot report. Matching hotspots are returned in `hotspots` with `key`, `kind` (`blackspot`/`bottleneck`/`hotspot`), road, coordinates, report counts, radio/user split, peak window, `radiusMeters` and `distanceMeters` along the route. The client can show a pre-route risk sheet and call `/routes` again with the selected `avoidHotspots` keys. Avoidance is strict for the selected keys: routes that still cross a selected buffer are discarded, and if none remain the endpoint returns `409` `"No route avoids the selected risk areas"` with `errors = {avoidFailed: true, hotspots: [...]}`.

**Response `200` (detour):**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": {
    "cached": false,
    "routes": [
      {
        "distanceMeters": 2600.1,
        "durationSeconds": 560.0,
        "geometry": { "type": "LineString", "coordinates": [[106.6602, 10.7626], [106.69, 10.77], [106.7019, 10.7758]] },
        "source": "detour",
        "hazards": [
          { "flagId": "flag1", "type": "FLOOD", "lat": 10.77, "lng": 106.68, "radiusMeters": 200, "note": null, "distanceMeters": 0 }
        ]
      }
    ]
  }
}
```

Detours are never written to `routing_cache`. If the re-solve still crosses a hazard after the chained retries, the raw route is returned soft-blocked with `hazards` (same `200` shape as above) instead of an error. An origin, stop, or destination sitting inside a flag's impact circle is different — no avoidance exists, so the request is refused:

**Response `409` (endpoint inside a hazard zone):**
```json
{
  "statusCode": 409,
  "status": "ERROR",
  "message": "Destination is inside an active ACCIDENT zone",
  "errors": {
    "control": "destination",
    "zone": { "flagId": "flag1", "type": "ACCIDENT", "lat": 10.84, "lng": 106.8, "radiusMeters": 200, "note": null, "distanceMeters": 0 }
  }
}
```
(`control` is `"origin"`, `"stop <index>"`, or `"destination"` — the client can highlight the offending point.)

**Response `409` (impassable width):**
```json
{
  "statusCode": 409,
  "status": "ERROR",
  "message": "Route is impassable for this vehicle width",
  "errors": [
    { "segmentId": "seg1", "baseWidth": 0.5, "distanceMeters": 0 }
  ]
}
```

Removing the blocking flag (`POST /flags/unflag` by its reporter, or expiry) unblocks the next request automatically — no cache invalidation needed.

### `POST /routes/tolls` **(Auth + `RIDER` license)**

Quote tolls for a selected route alternative or an already-solved route. The server first samples the supplied geometry through VietMap `match-tolls`; if that fails, it falls back to a Route v4 origin/destination quote. Bike/foot return a policy quote with `applicable: false` and never call the provider. Results are cached for `TOLL_CACHE_SECONDS` (default 24 h). Provider disabled or unreachable returns `503`/`502`.

**Request:**
```json
{
  "originLat": 10.776,
  "originLng": 106.700,
  "destLat": 10.970,
  "destLng": 107.180,
  "stops": [],
  "geometry": {
    "type": "LineString",
    "coordinates": [[106.700211, 10.776099], [107.164082, 10.918171], [107.178246, 10.974673]]
  },
  "vehicleType": "CAR",
  "avoidTolls": false
}
```

**Response `200`:**
```json
{
  "statusCode": 200,
  "status": "SUCCESS",
  "data": {
    "tolls": {
      "applicable": true,
      "currency": "VND",
      "total": 113000,
      "estimated": true,
      "source": "vietmap",
      "fetchedAt": "2026-12-15T08:00:00.000Z",
      "stations": [
        {
          "id": "232",
          "name": "Trạm Thu Phí Long Phước",
          "address": "Cao Tốc Hồ Chí Minh Long Thành Dầu Giây",
          "type": "entry",
          "price": 0
        },
        {
          "id": "222",
          "name": "Trạm Thu Phí Dầu Giây",
          "address": "Cao Tốc Hồ Chí Minh Long Thành Dầu Giây",
          "type": "exit",
          "price": 113000
        }
      ]
    }
  }
}
```

`match-tolls` does not return station coordinates; the backend merges what it knows from Route v4 responses only when available. The route-level `tolls` object on the primary route is the primary source for map positions.

### `POST /routes/save` **(Auth + `RIDER` license)**

Save a computed route under a name for later reuse. Same coordinates dedupe to one entry.

**Request:**
```json
{ "name": "Home run", "originLat": 10.7626, "originLng": 106.6602, "destLat": 10.7758, "destLng": 106.7019 }
```

### `POST /routes/saved` **(Auth)**

List the caller's saved routes, newest first. No body schema.

### `POST /routes/saved/one` **(Auth)**

Get one saved route by id.

**Request:**
```json
{ "routeId": "route1" }
```

### `PUT /routes/saved` **(Auth + `RIDER` license)**

Rename a saved route.

**Request:**
```json
{ "routeId": "route1", "name": "New name" }
```

### `POST /routes/unsave` **(Auth + `RIDER` license)**

Delete one of the caller's saved routes (`404` when unknown).

**Request:**
```json
{ "routeId": "route1" }
```

### `POST /routes/sweep` **(Admin)**

Delete expired `active_routes` rows. Also runs every 15 min on a schedule (see CACHE.md "Scheduled functions"). No body schema.

---

## Watch map tiles

Proxy endpoints for the watch map tile pipeline. They call the Pi gateway with explicit `WATCH_TILES_URL` and `WATCH_TILES_AUTH_TOKEN` (no fallback to routing URL or token) and return the Pi tiles directly; the Pi watch token never leaves the API.

### `GET /map/watch-tiles/manifest` **(Auth)**

Returns the current watch tile manifest JSON from the Pi (`version`, `generatedAt`, `format`, `tileSize`, `zoom`, `themes`, `bounds`, `tileCount`, `bytes`, `sha256`, `url`, `baseUrl`, `attribution`). This returns raw manifest JSON, not the canonical success envelope. Responses carry `Cache-Control: public, max-age=300`.

**Response `200`** (JSON manifest), **`502`** when the manifest is unavailable or invalid, **`504`** on upstream timeout.

### `GET /map/watch-tiles/:theme/:z/:x/:y` **(Auth)**

Returns one static WebP tile for the watch map compositor. `theme` is `light` or `dark`; `z` is `0..22`; `x`/`y` must be integers in `0..2^z-1`. Path parameters are validated in the controller (there is no request body). Responses carry `Content-Type: image/webp` and `Cache-Control: public, max-age=86400`; errors use the canonical JSON error envelope.

**Response `200`** (WebP bytes), **`400`** invalid theme/coordinate, **`401`** missing/invalid user token, **`404`** missing tile, **`502`/`504`** upstream failure or timeout.

---

## Behavior reports and standing

Behavior/complaint reports are separate from money disputes. Targets are providers or riders, optionally tied to a ticket.

Ticket-scoped reports require the caller to be the rider or a provider operator on the ticket and the target to be the counterparty; `PENDING` tickets are not reportable. Reasons are status-gated:

- Provider target: `NO_SHOW` only before arrival or after a non-resolved termination, never on `RESOLVED`; `LATE` through `RESOLVED`; `UNSAFE`, `HARASSMENT`, `OTHER` on any non-pending status.
- Rider target: `NO_SHOW` before pickup or after a non-resolved termination; `LATE` through `RESOLVED`; `PAYMENT_REFUSED` only on `RESOLVED`; `CONDUCT`, `UNSAFE`, `OTHER` on any non-pending status.
- `CANCEL_MID` and `DECLINE_DROPOFF` are not report reasons. Mid-tow cancels and destination declines auto-file system disputes instead.

Ticketless reports accept only generic reasons (`FAKE_BUSINESS`, `WRONG_LOCATION`, `UNSAFE`, `HARASSMENT`, `SPAM`, `INFO_INACCURATE`, `OTHER` for providers; `CONDUCT`, `UNSAFE`, `OTHER` for riders).

### `POST /reports` **(Auth)**

**Request:** `{ "targetKind": "PROVIDER" | "RIDER", "targetId": "id", "ticketId": "t1", "reason": "NO_SHOW", "note": "…", "photoUrls": [] }`

Creates an open report (one open report per reporter + target + ticket). Provider reasons: `FAKE_BUSINESS`, `WRONG_LOCATION`, `UNSAFE`, `HARASSMENT`, `SPAM`, `INFO_INACCURATE`, `NO_SHOW`, `LATE`, `OTHER`. Rider reasons: `NO_SHOW`, `LATE`, `CONDUCT`, `PAYMENT_REFUSED`, `UNSAFE`, `OTHER`. Admins are notified by push.

### `POST /reports/mine` **(Auth)**

List the caller's filed reports.

### `POST /admin/reports` **(Admin)**

List reports, optional `targetKind` and `status` filters; returns target/reporter names plus the linked ticket's type, status, amounts, payment status, and `statusHistory` timeline. The `OPEN` filter and duplicate check use the `reports(status ASC, createdAt DESC)` composite index.

### `POST /admin/reports/decide` **(Admin)**

**Request:** `{ "reportId": "r1", "action": "NONE" | "WARN" | "RESTRICT" | "SUSPEND" | "BLOCK", "note": "…" }`

`NONE` dismisses. Provider actions: `WARN`, `RESTRICT`, `SUSPEND`; rider actions: `WARN`, `RESTRICT`, `BLOCK`. A note is required for any non-`NONE` action. Actions adjust `standingScore`, may set a time-bound restriction (rider `bookingBlocked`, provider `accepting:false`), suspend the provider, or block the rider account. Three upheld reports in 90 days flags the target for review. Both parties receive a decision push.

`RESTRICT` lasts 30 days; falling below 50 standing auto-restricts for 7 days. The 15-minute `recoverStanding` sweep clears the rider's `bookingBlocked`/`restrictedUntil` and the provider's restriction, restoring the provider's pre-restriction `accepting` state. Both sides get a “Restriction ended” push.

### `POST /admin/reports/restriction/clear` **(Admin)**

**Request:** `{ "targetKind": "PROVIDER" | "RIDER", "targetId": "id" }` — clears an active restriction without changing the standing score.

### `POST /admin/users/standing` · `POST /admin/users/standing/reset` **(Admin)**

Read the standing score, restriction state, conduct flag and recent `standing_events`; reset returns the score to 100 and clears the conduct flag.

## Push

Hazard push notifications (FCM, direct-to-token — no topics). Clients register device tokens; every `POST /routes` 200 records the live route geometry for 30 min (`active_routes`); fresh reports (`"1"`) and transitions that newly block (consensus flip to `"2"`, admin moderate to `"2"`/`"3"`, blocking types only) enqueue one Cloud Tasks job per status that fans out to riders whose active route still crosses the flag, excluding the reporter. All push paths are env-gated (`FCM_ENABLED`, `CLOUD_TASKS_ENABLED`) and idle when the gates are off. Full pipeline in [`PIPELINES.md`](../backend/PIPELINES.md).

### `POST /push/register` **(Auth)**

**Request:**
```json
{ "token": "fcm-device-token", "platform": "android" }
```

**Response `201`:** `{ "statusCode": 201, "status": "SUCCESS", "data": { "userId": "u1", "tokens": ["fcm-device-token"], "updatedAt": "..." } }` — tokens are most-recent-first, capped at 5 per user. Any authenticated user may register (shop and tow operators receive walk-in and job pushes on the same path). Presenting a token steals it from any other uid's array, so a device is never reachable under two accounts at once.

### `POST /push/unregister` **(Auth)**

**Request:**
```json
{ "token": "fcm-device-token" }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "removed": true } }`.

### `POST /push/ping` **(Auth)**

**Request:** `{}`

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "tokens": 2, "sent": 1, "failed": 0, "firstError": null } }` — sends a test notification to the caller's own tokens only, prunes dead tokens with the same codes as dispatch delivery, and never touches another user's tokens. `firstError` is `"FCM_DISABLED"` with FCM off and `"NO_TOKENS"` when the caller has no registered tokens.

### `POST /admin/push/register` · `POST /admin/push/unregister` **(Auth, admin)**

Admin-only browser push registration for the management FE. These endpoints require role `1` and store tokens in the `push_tokens` collection, separate from the mobile `fcm_tokens` device store, so rider/provider device notifications and admin browser notifications never mix. Records from the former `admin_push_tokens` collection are migrated lazily on first read. Admin pushes are sent for new disputes, warranty claims/disputes, refund requests, payout requests, provider reports, support messages, and similar queue events.

**Register request:** `{ "token": "fcm-web-token" }`
**Unregister request:** `{ "token": "fcm-web-token" }`

Payment and payout pushes use Android channel `payments`, carry `screen: "payments"`, `event` (`PAYMENT_OPENED`, `PAYMENT_RECEIVED`, `PAYMENT_CONFIRMED`, `PAYMENT_REFUNDED`, `PAYOUT_SETTLED`), `paymentId`, `ticketId`, and optional `payoutId`, and respect the caller's notification preferences below.

### `POST /notifications/prefs` · `PUT /notifications/prefs` **(Auth)**

Read (`POST`, empty body) / update (`PUT`) the caller's payment notification preferences. Both toggles default to `true` when unset. `PUT` requires at least one of `paymentUpdates` / `payoutUpdates` and returns the merged values; both gates are applied server-side before an FCM send.

**Request:**
```json
{ "paymentUpdates": true, "payoutUpdates": false }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "paymentUpdates": true, "payoutUpdates": false } }`.

### `POST /push/deliver` (Cloud Tasks only)

Enqueued automatically — guarded by the `X-CloudTasks-QueueName: hazard-push` header (else `403`), not rate-limited.

**Request:**
```json
{ "flagId": "flag1" }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "delivered": 1, "skipped": false } }` — `skipped: true` when FCM is disabled or the flag no longer blocks. Each notified device gets a notification (`"Road hazard on your route"`) plus data (`flagId`, `type`, `status`, `lat`, `lng`, `radiusMeters`); dead tokens are pruned.

### `POST /radio/extract` (radio pipeline only)

Internal Gemini traffic-incident gate and extraction endpoint. Requires
`X-Radio-Secret` matching `RADIO_INGEST_SECRET` (also accepts Cloudflare
Workers AI as the configured extraction provider/fallback). The radio
container sends the transcript and optional SpatiaLite candidates, including
sampled points, component geometry, aliases and `ambiguous`/`generic` flags.
The backend owns `GEMINI_API_KEY`, optional Cloudflare credentials and the
`RADIO_GEO_RESOLVER_URL`/auth settings; none reach the radio container.

Gemini returns a schema-constrained decision and clue fields: `roadText`,
`fromText`, `toText`, `nearText`, `directionText`, `landmarkText`,
`localityText`, `locationText`, `evidenceQuote`, `confidence`, `cleared` and
`checks`. Clues must be grounded in `evidenceQuote` or its immediate sentence;
deterministic Vietnamese cue parsing is the fallback. The backend calls the
Python `radio-geo-resolver` service, which uses the same SQLite + SpatiaLite
database to match aliases, filter admin scope, snap intersections, project
near/range anchors and return accepted points with `locationPrecision` and
`segmentId`. Direction destinations rank components only and never become the
incident point. There is no MapTiler or legacy TypeScript incident-resolution
fallback: resolver rejection or outage fails closed and drops the incident.
MapTiler is used only by the separate `/radio/geocode` utility.

**Request:**
```json
{
  "source": {
    "station": "VOH3 FM 95.6 - Giao thông đô thị",
    "frequency": "FM 95.6 MHz",
    "heardAt": "2026-11-25T02:00:00+00:00",
    "segment": "segment-20261125-090000.mp3"
  },
  "transcript": "Ngập nặng ở Cầu Sài Gòn ...",
  "candidates": [
    {
      "name": "Trường Chinh",
      "aliases": ["truong chinh"],
      "lat": 10.8202,
      "lng": 106.6321,
      "kind": "road",
      "points": [
        [10.7935, 106.6523],
        [10.813, 106.6328],
        [10.8234, 106.6299],
        [10.8422, 106.6158]
      ],
      "components": [
        [
          [10.7935, 106.6523],
          [10.813, 106.6328],
          [10.8234, 106.6299],
          [10.8422, 106.6158]
        ]
      ],
      "ambiguous": true,
      "generic": false,
      "inHcmc": true,
      "manual": false,
      "componentCount": 1,
      "componentSpanMeters": 0
    }
  ]
}
```

`candidates` is optional and is only a hint; `points` and `components` are
sampled for compact transport (up to 100 points and 60 components).
`componentSpanMeters` is accepted from `0` to `500000` meters so valid
merged-TP.HCM candidates spanning the mainland and Côn Đảo are not rejected.
Extract API 4xx validation and rate-limit responses are not reported as
resolver failures in the radio health payload.

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "source": {...}, "transcript": "...", "incidents": [...], "decision": { "isTrafficIncident": true, "reason": "..." }, "provider": "gemini", "resolverEngine": "spatialite" } }` — `data.incidents` can be posted to `POST /radio/publish`; `decision` is for logging and monitoring. Each incident carries the resolved `matchedLabel`, `kind`, `lat`, `lng`, optional `locationPrecision`/`segmentId`, confidence (capped at 0.85 when the quote does not support the label) and optional congestion `severity`. When Gemini returns a `checks` entry for a congested or hazardous candidate but omits it from `incidents`, the backend logs `radio_extract_incomplete` and returns the partial Gemini result with `Thiếu địa điểm: ...` in `decision.reason` by default (`RADIO_INCOMPLETE_FALLBACK=off`). Set `RADIO_INCOMPLETE_FALLBACK=cloudflare` to restore automatic Cloudflare fallback for incomplete results, which returns `provider: "cloudflare"`, `fallbackReason: "incomplete"`, and `fallback: true` on each incident. Provider failures (429/5xx/timeout) use `fallbackReason: "provider_error"` when `RADIO_EXTRACT_FALLBACK=cloudflare`, with structured logs carrying cause, status, body slice, reason and latency. The provider deadline (`RADIO_EXTRACT_DEADLINE_MS`, default 25000) stays below the radio client timeout (`RADIO_EXTRACT_TIMEOUT_SECONDS`, 45 s deployed on the Pi); Gemini uses `RADIO_GEMINI_TIMEOUT_MS` (15000), `RADIO_GEMINI_MAX_ATTEMPTS` (2, with 429/5xx retries using `RADIO_GEMINI_RETRY_BASE_MS`, default 500 ms) and Cloudflare `RADIO_CLOUDFLARE_TIMEOUT_MS` (9000). Repeated 429s open the quota circuit (`RADIO_GEMINI_CIRCUIT_FAILURES` default 3, `RADIO_GEMINI_CIRCUIT_COOLDOWN_MS` 300000, `RADIO_GEMINI_QUOTA_COOLDOWN_MS` 900000) and route to Cloudflare until a half-open probe succeeds; responses include `geminiCircuit`, `geminiAttempts` and `geminiRetries`, and extractor health exposes the circuit. Spatialite resolver calls use `RADIO_GEO_RESOLVER_TIMEOUT_MS` (default 15000) to cover scale-to-zero Cloud Run cold starts observed at 5–10 s. Cloudflare fallback incidents use the same confidence scale as Gemini (`RADIO_FALLBACK_CONFIDENCE` default `1`), keep raw `providerConfidence` and `fallback: true`, and pass the same validation/confirmation gates. Ward, generic, direction-only or ungrounded labels are rejected during extraction and publishing. The radio client records `resolver.engine`, `lastSuccessAt` and `lastError` in health for `radiotop` (`geo:`/`res:` badges and the `I` pipeline dialog).

### `POST /radio/geocode` (radio pipeline only)

Separate internal MapTiler geocoder for setup checks and utilities; it is not
used for incident resolution. Requires `X-Radio-Secret`.

**Request:** `{ "query": "Cầu Đồng Nai", "language": "vi" }`

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "lat": 10.90154, "lng": 106.83967, "label": "Cầu Đồng Nai", "kind": "street", "osmRef": "osm:w32899365", "relevance": 1 } }`. Returns `404` when no result is inside the configured metro bbox.

### `POST /radio/publish` (radio pipeline only)

Internal service-to-service endpoint for the PhoWhisper pipeline. Requires
`X-Radio-Secret` matching `RADIO_INGEST_SECRET`; not a rider endpoint and not
rate-limited by the public limiter.

The backend validates the four hazard types (`ACCIDENT`, `FLOOD`,
`OBSTRUCTION`, `CONGESTION`), the merged-HCMC boundary polygon, confidence,
and rejects ward/generic/direction-only labels (`kind: "ward"`, `Phường…`,
`vòng xoay`, etc.) as defense in depth alongside the radio-side publish
filter. `locationPrecision` is optional and recorded in `sourceDetail`.
It applies deduplication (300 m, same type, 90 minutes) and the configured
hourly radio cap (10 hazards / 20 congestion). It creates a `status: "2"` flag
with `source: "RADIO"`, `sourceDetail`, `confidence`, `lastSeenAt` and
`mentionCount`; congestion also carries `severity` (`LOW`/`MEDIUM`/`HIGH`).
It enqueues the existing hazard push and invalidates the flag cache.
`cleared: true` expires matching active radio flags within 300 m.

**Request:**
```json
{
  "source": {
    "station": "VOH3 FM 95.6 - Giao thông đô thị",
    "frequency": "FM 95.6 MHz",
    "heardAt": "2026-11-25T02:00:00+00:00",
    "segment": "segment-20261125-090000.mp3"
  },
  "transcript": "Ngập nặng ở Cầu Sài Gòn ...",
  "incidents": [
    {
      "type": "FLOOD",
      "lat": 10.7997,
      "lng": 106.7218,
      "confidence": 0.94,
      "cleared": false,
      "quote": "Ngập nặng ở Cầu Sài Gòn",
      "matchedLabel": "Cầu Sài Gòn",
      "kind": "bridge",
      "locationPrecision": "intersection",
      "radiusMeters": 200
    }
  ]
}
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "published": 1, "duplicates": 0, "cleared": 0, "skipped": 0 } }`.

### Engine and node administration

Internal engine registration and node-agent endpoints:

- `POST /internal/routing/routes` — `X-Routing-TUI-Secret: ROUTING_TUI_SECRET`; returns the recent live route feed (newest first, max 30) for the routing TUI.
- `POST /engines/register` — `X-Engine-Secret: ENGINE_REGISTRY_SECRET`; upserts a Cloud Run or hosted engine record.
- `POST /engines/deregister` — `X-Engine-Secret: ENGINE_REGISTRY_SECRET`; removes an engine record during teardown.
- `POST /nodes/register` — registers or updates a node; a new node starts `PENDING`.
- `POST /nodes/deregister` — removes a node and its engines with the node secret.
- `POST /nodes/heartbeat` — node metrics and approval status.
- `POST /nodes/commands/next` — claims one pending command for an approved node.
- `POST /nodes/commands/result` — reports a command result.

Admin endpoints (`role "1"`):

- `POST /admin/engines/overview`
- `POST /admin/engines/nodes/approve`
- `POST /admin/engines/nodes/revoke`
- `POST /admin/engines/command`
- `POST /admin/engines/commands`
- `POST /admin/engines/logs`
- `POST /admin/engines/logs/download`
- `POST /admin/engines/logs/list`
- `POST /admin/engines/routing/refresh`
- `POST /admin/engines/routing/logs`
- `POST /admin/engines/routing/restart`
- `POST /admin/engines/routing/sync`
- `POST /admin/engines/routing/smoke`
- `POST /admin/engines/routing/cache/clear`

Node registration is one-time approved by an admin. `RADIO_LOGS`/`VALHALLA_LOGS` commands return the last N lines; the backend stores the result in `engine_logs` with a 30-day expiry. Pi routing restart and tile sync are queued through the node agent (`VALHALLA_RESTART`, `VALHALLA_SYNC`); refresh starts the `valhalla-tiles-refresh` Cloud Run Job; logs come from the Pi agent; cache clear wipes `routing_cache`.

---

## Places

The directory search reads the `providers` collection (only `ACTIVE`, non-suspended records) plus landmarks — see [Providers](#providers).

### `POST /places/search` **(Auth)**

Prefix-search the directory (providers, then landmarks) by name. Matching is accent-sensitive on lowercased names (`q` 2–80 chars, `limit` 1–10 per collection, default 5). Results include `providerKind` (`SHOP`/`TOW`/`MOBILE_SHOP`) and `bookingEnabled` so clients never present a tow or mobile shop as a generic repair shop. Pass `kind` to restrict providers to one kind.

**Request:**
```json
{ "q": "demo moto", "limit": 5, "kind": "SHOP" }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [ { "kind": "shop", "id": "...", "label": "Demo Moto Repair Ben Thanh", "lat": 10.7725, "lng": 106.698, "type": "SHOP" } ] }`

---

### `POST /places/save` **(Auth + `RIDER` license)**

Save a place for the current user. Same coordinates dedupe to one entry (the label is updated); capped at 50 saved places per user.

**Request:**
```json
{ "label": "Home", "lat": 10.7626, "lng": 106.6602 }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "userId": "...", ... } }`

---

### `POST /places/saved` **(Auth)**

List the current user's saved places, newest first.

**Request:** `{}`

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [ ...saved places... ] }`

---

### `POST /places/unsave` **(Auth + `RIDER` license)**

Delete one of the current user's saved places (`403` when it belongs to someone else, `404` when unknown).

**Request:**
```json
{ "placeId": "..." }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "deleted": 1 } }`

---

## Dispatch

Tickets move through `"1"` Pending → `"2"` Matched → `"3"` Arrived → `"6"` In progress → `"7"` Ready → `"4"` Resolved, with `"5"` Cancelled (rider) and `"8"` Declined (shop, walk-in only) as side exits. Status moves are validated per actor, not just per role: `MATCHED` is set only by `POST /dispatch/accept` (never by the status endpoint), TOW arrival and resolution belong to the assigned tower while SOS and shop-ticket resolution stay with the rider, work states belong to the helper, and terminal tickets (`4`/`5`/`8`) accept no further moves. Nobody is auto-assigned: providers accept at will, and the rider picks from the offer list.

- **Walk:** `POST /providers/near` with `acceptingOnly`/`openOnly` (500–2000 m); open `SHOP` providers only. Hits carry `closesInMinutes` for the closing-time warning.
- **Walk-in:** the rider confirms arrival at a chosen shop (`ticketType: "WALK_IN"` + `providerId`; manually filed walk-ins are bike-only), the shop is pushed and accepts or declines, then records the repair order (`workType`, quoted/final amounts) through the work states. The walk-in spawned automatically when a TOW resolves at a registered destination may be car-class, so a towed car still gets a repair ticket at the drop-off shop. Rating is gated on the shop marking `READY`.
- **Professional:** ticket carries the rider vehicle (`vehicleType`/`vehicleWidth`, so helpers know what they rescue), an optional tow destination (registered `destinationShopId` or free-form `destinationPoint {lat,lng,label}`, snapshotted; shop destinations are blocked when the shop does not service the towed class), and a provider assignment (`assignedShopId`). Tow providers flip `accepting: false` while on a ticket and back on resolve/cancel. Tow offers carry the provider vehicle data used for capability matching.
- **Mobile shop:** `SOS` tickets are offered to nearby accepting mobile shops (fresh location, one active TOW/MOBILE_SHOP job per operator, capability fit for car tickets), persist candidates, fan out via FCM (`dispatch-push` queue, gated by `CLOUD_TASKS_ENABLED`/`FCM_ENABLED`), and surface on the `near` radar. `WALK_IN` tickets never appear on the mobile-shop board.

### `POST /dispatch` **(Auth + `RIDER` license)**

Open a dispatch ticket for the rider vehicle. `SOS`, `TOW`, and `MECHANIC` **require** a `vehicleId` owned by the caller (`400 "Select a vehicle before filing this request"` otherwise). `WALK_IN` is exempt because it is a shop check-in, not a dispatch request; system-spawned walk-ins may omit the vehicle. `TOW` tickets **require** a destination — a registered `destinationShopId` or a free-form `destinationPoint {lat,lng,label}` (`400 "Tow tickets need a destination"` otherwise); `MECHANIC` and manually filed `WALK_IN` tickets are bike-only (`400` for car-class vehicles); the internal walk-in spawned when a TOW resolves at a shop may be car-class. `WALK_IN` records an arrival at a chosen shop (`providerId`) instead of requesting dispatch; the shop is pushed and accepts or declines. Filing to a shop that switched duty off is rejected as unavailable, and duty-off shops receive no shop-audience pushes — the duty switch is enforced inbound, not just on accept. Opening hours are advisory; the shop's `accepting` switch is the operational gate for walk-ins and tow drop-offs. The creation response flags `providerSnapshot.closed` when the shop's own hours say closed (advisory only — creation is never blocked), and walk-ins carry `expiresAt` (45 min); unanswered walk-ins are cancelled by the half-hourly sweep.

**Request:**
```json
{ "ticketType": "TOW", "lat": 10.7626, "lng": 106.6602, "note": "Tow request", "vehicleId": "veh1", "destinationShopId": "shop9", "destinationPoint": {"lat": 10.71, "lng": 106.61, "label": "Home"}, "vehicleType": "CAR", "vehicleWidth": 1.9 }
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `ticketType` | string | yes | One of `MECHANIC`, `TOW`, `SOS`, `WALK_IN` |
| `vehicleId` | string | SOS/TOW/MECHANIC | Vehicle profile owned by the caller; omitted only for `WALK_IN` |
| `note` | string | no | Free text, max 280 chars |
| `providerId` | string | no | Required for `WALK_IN`: the shop the rider arrived at (must be `ACTIVE`, non-suspended, and serve the rider's vehicle class) |
| `destinationShopId` | string | no | Repair shop the tow should drop the vehicle at (wins over `destinationPoint`; blocked when the shop does not service the towed class) |
| `destinationPoint` | object | no | Free-form tow destination `{lat, lng, label?}` |
| `vehicleType` | string | no | Rider vehicle, one of `SCOOTER`, `CUB`, `MANUAL`, `CAR`, `VAN`, `TRUCK` |
| `vehicleWidth` | number | no | Rider vehicle width in meters (0.3–3) |
| `vehicleLabel` | string | no | Free-form vehicle label, max 120 chars (defaults to `vehicleType`) |

**Response `201`:**
```json
{ "statusCode": 201, "status": "SUCCESS", "message": "Dispatch created", "data": { "id": "tick1", "status": "1", "...": "..." } }
```

Filing while holding any non-terminal ticket for the same `vehicleId` is refused with `409` (`errors: {ticketId, status, createdAt, reason: "VEHICLE_BUSY"}` naming the live ticket). A rider may hold only one non-terminal `SOS` across all vehicles, so any second SOS is refused with `409` (`errors: {ticketId, status, createdAt, reason: "SOS_BUSY"}`), even when the vehicle differs. There is no client force bypass; system flows use internal overlap flags. `WALK_IN` without a vehicle keeps the same-type guard. Refiles after terminal states pass freely.

A TOW drop-off shop must be `ACTIVE`, non-suspended, and servicing the towed class. A shop that has switched duty off (`accepting: false`) is rejected as a new or retargeted destination (`400 "Destination shop is not accepting drop-offs"`); a destination already committed before the shop switched off stays valid and is honored at resolve.

---

### `POST /dispatch/quick-fix` **(Auth, shop operator)**

Start a fixed-price repair at the shop counter without the quote/approval
round-trip. Only `WALK_IN`/`MECHANIC` tickets at `2 Matched`, owned by the
caller's shop. Every item must match a catalog service with
`quoteRequired: false` and the exact `displayPrice`; the total is capped at
300,000 VND. The service writes the itemized quote, creates the pending CASH
charge, moves the ticket to `6 In progress`, writes a chat event and pushes the
rider. Larger or inspection-only work must use the normal quote flow.

**Request:**
```json
{ "ticketId": "t1", "items": [{ "name": "Flat tire", "qty": 1, "unitPrice": 50000 }] }
```

### `POST /dispatch/release` **(Auth, shop operator)**

Release an accepted shop/SOS job before work starts (`1`/`2`/`3`/`9`). Pending
charges are cancelled, received charges become refund requests, the ticket is
cancelled with `releasedBy`/`releaseReason`, a chat event is written and the
rider is pushed. No cancel/decline counters are bumped.

**Request:** `{ "ticketId": "t1", "reason": "Parts unavailable" }`

### `POST /warranty/claims` **(Auth, rider)**

File a per-service warranty claim on a resolved ticket. The `lineId` must be a
`SERVICE` line with a future `warrantyUntil`; `reason` is 5–280 chars and up to
five evidence photo paths are accepted. Only one claim is allowed per service
line. The provider is pushed.

**Request:** `{ "ticketId": "t1", "lineId": "line-1", "reason": "Patch failed", "photoUrls": [] }`

### `POST /warranty/mine` **(Auth)**

The caller's warranty claims, newest first. Each claim includes the stored claim fields plus the provider snapshot and name, the original ticket type/status/service date, and the matched service line terms (`qty`, `unitPrice`, `warrantyDays`, `warrantyParts`, category) when available. **Request:** `{ "limit": 50 }`

### `POST /warranty/shop` **(Auth, provider)**

Warranty claims for the providers the caller operates, newest first.
Optional `providerId` narrows to one shop; `limit` 1–200. Claims carry the same enriched provider and warranty-term fields as `/warranty/mine`.

**Request:** `{ "providerId": "shop1", "limit": 50 }`

### `POST /warranty/respond` **(Auth, provider)**

Accept or decline an open claim. Accept creates a linked free `WALK_IN` rework
ticket at the same shop (`warrantyClaimId`, `warrantyOfTicketId`) and returns
the claim as `REBOOKED`. The rework ticket cannot be quoted, invoiced, or paid:
all work lines are forced to zero and no bill is produced. A decline requires
a structured `reasonCode` and a 5–280 character `note`, stores them separately
from later dispute text, and pushes the rider. Reason codes are `NOT_COVERED`,
`WEAR_AND_TEAR`, `EXPIRED`, `WRONG_SERVICE`, `MISUSE`, and `OTHER`.

**Accept:** `{ "claimId": "wc1", "accept": true, "note": "Bring it in" }`

**Decline:** `{ "claimId": "wc1", "accept": false, "reasonCode": "WEAR_AND_TEAR", "note": "Pad wear is not covered" }`

### `POST /warranty/dispute` **(Auth, rider)**

Escalate a declined claim to admin review (`DISPUTED`). A 5–280 character
`note` is required. The rider note is stored as `disputeNote` without
overwriting the provider's original `shopResponse`.

**Request:** `{ "claimId": "wc1", "note": "The same failure came back" }`

### `POST /dispatch/hold` **(Auth, rider or provider)**

Body `{ticketId, reason, note?, etaAt?}`. Reasons: `PARTS`,
`RIDER_UNREACHABLE`, `ACCESS`, `WEATHER`, `TRAFFIC`, `OTHER`. Sets a sub-state
without moving the main status, writes a chat system event, and notifies the
other party with the note and new ETA when supplied. Terminal statuses clear
the hold automatically; a hold with `etaAt` clears after a 15-minute grace.

### `POST /dispatch/hold/clear` **(Auth, rider or provider)**

Body `{ticketId}`. Clears the delay, writes a chat system event, and notifies
the other party.

### `POST /dispatch/share` **(Auth + `RIDER` license)**

Create (or rotate) a public tracking token for a live ticket owned by the
caller. Returns `{ token, expiresAt }` (6-hour TTL). Closed tickets are refused
(`400`). The token can be embedded in the web tracking URL
`/track/<token>`.

**Request:**
```json
{ "ticketId": "t1" }
```

### `POST /dispatch/share/beat` **(Auth, rider)**

Body `{ticketId, lat, lng}`. Records the rider's live position while a ticket is
open. The public tracking link shows this position when it is less than two
minutes old; otherwise it falls back to the filing pin.

### `POST /dispatch/share/revoke` **(Auth + `RIDER` license)**

Clear the current tracking token for a ticket the caller owns. The old link
stops resolving immediately; sharing again mints a new token.

**Request:** `{ "ticketId": "t1" }`

### `POST /dispatch/share/view` **(public)**

Read-only tracker for a shared ticket. Validates the token and expiry, then
returns `{ ticketId, ticketType, status, lat, lng, createdAt, updatedAt,
expiresAt, providerName, etaPickupAt, etaDropoffAt }`. No rider identity,
phone numbers, or payment data are exposed.

**Request:**
```json
{ "token": "9f2c..." }
```

### `POST /dispatch/mine` **(Auth + `RIDER` license)**

List the caller's own tickets, newest first (all statuses).

**Request:** `{}`

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [{ "id": "tick1", "...": "..." }] }`

---

### `POST /dispatch/one` **(Auth)**

Get a ticket by ID. Visible to the ticket rider, the assignee, the assigned provider's operator, the destination shop's operator, notified candidates, and admins (`403` otherwise). An operated provider alone does not grant read access. TOW/SOS tickets linked to an SOS may include a read-only `linkedSummary` with the previous attempt, unfixable reason, and previous shop evidence photos; that summary is only attached for the rider, assignee, assigned provider operator, or admin, not candidates or destination shops.

**Request:**
```json
{ "ticketId": "tick1" }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "id": "tick1", "...": "..." } }`

---

### `PUT /dispatch/status` **(Auth)**

Advance a ticket's status. The enum is validated, and then the transition is validated per actor: `MATCHED` is set only by `POST /dispatch/accept` (the status endpoint refuses it — claiming must be atomic); `QUOTED`, `ESTIMATED`, `EST_APPROVED`, `FINAL_QUOTED`, `UNFIXABLE`, and `RESOLVED_UNFIXABLE` are sent, not set — dedicated endpoints own them; TOW arrival and resolution belong to the assigned tower (`2→3`, `3→4`), while SOS arrival and resolution stay with the rider (`2→3`, `3→4`) and shop-ticket resolution stays with the rider (`7→4`); work states belong to the shop operator on shop tickets (`3→6→7`, plus walk-in `2→6` only when no quote is pending — quoted/final-quoted tickets start via `POST /dispatch/quote/approve`, which moves `9→6` or `11→6` with the rider as actor; `10` In shop is set from `2`/`3`/`9`/`14`); SOS fix quoting belongs to the assigned mobile shop (`3→9`, fix fee required); the rider approves (`9→7`) or declines the quote back to `1`; shop quotes themselves need a shop ticket (SOS uses the separate mobile-fix quote); cancel belongs to the rider from any non-terminal status except `6` (work underway is committed — stalled jobs go through admin support) and SOS `7` (fix complete — the fix fee stands); decline (`8`) belongs to the named shop on a pending walk-in. Terminal tickets (`4`/`5`/`8`/`12`/`15`) accept no further moves. Admins bypass the matrix. Resolving a tow with an unlinked destination validates that the destination shop is still `ACTIVE` and non-suspended (`400 "Destination shop is no longer available — choose another drop-off"` otherwise); an active shop that has switched duty off still resolves and spawns the linked walk-in with an urgent `"Tow drop-off arrived"` push. A TOW resolve is also blocked when the assigned tower's fresh location fix is more than 200 m from the drop-off (`400 "Too far from the drop-off point to mark delivered"`); the drop-off is the destination shop's coordinates when `destinationShopId` is set, otherwise `destinationPoint`/`destinationSnapshot`, and a stale or missing fix skips the guard. A resolved TOW stamps `deliveredAt`/`deliveredBy`; the rider confirms receipt via `POST /dispatch/tow/received`. A linked READY WALK_IN is auto-resolved only when its invoice is approved and any CASH charge is confirmed. Setting `READY` — or approving a mobile fix, which moves `9→7` — stamps `fulfilledByShopId`, which gates shop ratings. Push fans out for `2`/`3`/`4`/`6`/`7`/`8`/`9` with a per-type title.

**Request:**
```json
{ "ticketId": "tick1", "status": "3" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Dispatch updated", "data": { "updated": 1 } }
```

---

### `POST /dispatch/near` **(Auth)**

Radar: pending tickets near a point, nearest-first with `distance`. Used by mobile-shop and tow provider apps. `radiusMeters` 200–10000 (default 5000). SOS tickets are only visible to mobile shops whose vehicle classes match the ticket. `WALK_IN` tickets never appear here — they are addressed to one shop, not broadcast. Return-tow rows (`TOW` with `towKind: "RETURN"`) also carry the rider party (name, phone, rating) because the tower picks up at the rider's chosen point; normal TOW rows keep the pre-accept rider anonymity.

**Request:**
```json
{ "lat": 10.7626, "lng": 106.6602, "radiusMeters": 5000, "ticketType": "SOS" }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [ ...tickets... ] }`

---

### `POST /dispatch/offers` **(Auth + `RIDER` license)**

Offer list: accepting providers near a point (sorted nearest-first, capped). `kind` is `SHOP` or `TOW`. Tow offers carry the provider vehicle data; width-gating labels are removed.

**Request:**
```json
{ "lat": 10.7626, "lng": 106.6602, "radiusMeters": 5000, "kind": "TOW", "limit": 10 }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [ ...providers... ] }`

---

### `POST /dispatch/select` **(Auth + `RIDER` license)**

The rider picks a provider for a pending ticket (stays pending until the provider accepts). The provider must be `ACTIVE`, non-suspended, and its kind must match the ticket (`TOW`→`TOW`, `MECHANIC`/`WALK_IN`→`SHOP`; `SOS` takes no provider). For tow tickets with provider fees on file, selection computes a straight-line `priceEstimate` (`base + perKm × classMultiplier × km`, car-class ×2.5) and stamps `priceCurrency: "VND"`; walk-in accepts stamp the shop's flat `serviceFee` instead.

**Request:**
```json
{ "ticketId": "tick1", "shopId": "shop9" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Provider selected", "data": { "selected": "shop9" } }
```

---

### `POST /dispatch/accept` **(Auth)**

Accept a pending ticket at will. `shopId` is required: the caller accepts for that provider (must be its operator or an admin; provider must be accepting, `ACTIVE`, and non-suspended; for addressed tickets the shop must be the named one). Opening hours are advisory: the `accepting` switch is the operational gate, so a `WALK_IN` can be accepted outside listed hours while the shop is on duty. Kind must match the ticket: `TOW` tickets need a `TOW` provider, `MECHANIC`/`WALK_IN` tickets need a `SHOP` provider, and `SOS` tickets need a `MOBILE_SHOP` provider (`400`/`403` otherwise). `TOW` providers additionally need a plate on file. Sets `MATCHED` and records `assignedShopId` (with `assignedKind` mirroring the provider — `TOW` for towers). The claim also clears `cancelledBy`, dropping the rider's "tower cancelled mid-job" banner once a requeued tow is picked up again. The response `kind` mirrors it too. Concurrent accepts on a taken ticket get `400`. A mobile-shop SOS accept also stamps `mobileCallOutFee`, `mobileCallOutWaived`, `mobileTravelKm`, `mobileTravelRate` and `mobileTravelFee`, then sends the rider one push plus a chat system event. Both describe the visit as an estimate built from the call-out and travel components, omit zero-value components ("call-out waived", "no travel fee"), state that the repair is quoted separately, and the chat event adds the distance × rate and notes that travel is not charged when the vehicle is later marked unfixable.

**Request:**
```json
{ "ticketId": "tick1", "shopId": "shop9" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Ticket accepted", "data": { "matched": true, "kind": "SHOP" } }
```

---

### `POST /dispatch/decline` **(Auth)**

Decline a pending walk-in addressed to the caller's shop (`403` for other providers or strangers, `400` for non-walk-in tickets or already-claimed tickets). The reason travels with the ticket and the rider's push. Sets `DECLINED` atomically and notifies the rider.

**Request:**
```json
{ "ticketId": "tick1", "shopId": "shop9", "reason": "FULL", "note": "Full until Friday" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "declined": true } }
```

---

### `POST /dispatch/work` **(Auth)**

Record work-done details on an open ticket: free-text `workType`, an external `invoiceRef`, and an optional itemized `items` list (`{name, qty, unitPrice, serviceCode?}`; `serviceCode` marks a catalog service line and snapshots its warranty, while a line without it is an extra). When the ticket has an approved quote and the item total matches it, the invoice is auto-approved. A different total before Mark ready stores `invoiceApproval: "PENDING"` and adjusts the pending cash charge; the rider must approve it via `POST /dispatch/invoice/approve` before resolving. SePay/confirmed charges must go through support/refund. Only the assigned (or, for walk-ins, named) shop's operator or an admin, while the ticket is on an editable leg (matched/arrived/in-progress/in-shop/quoted/estimated/estimate-approved, `400` once closed). Shop-only: tower operators get `403`, even on tows they hold. Details only: `quotedAmount`/`finalAmount` are refused (`400`) — the price is set by `POST /dispatch/quote`.

**Request:**
```json
{ "ticketId": "tick1", "workType": "Tire change", "invoiceRef": "INV-1042", "items": [{ "name": "Tire", "qty": 1, "unitPrice": 150000 }] }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "updated": 1 } }
```

---

### `POST /dispatch/invoice/approve` **(Auth)**

Approve a revised itemized invoice after the original quote was approved. Rider only, while `invoiceApproval` is `PENDING` (set when the shop submits a different invoice total before Mark ready). Moves the approval to `APPROVED` and stamps `invoiceApprovedAt`; the rider cannot resolve until this happens. The pending cash charge is adjusted to the new total when the invoice changes; SePay/confirmed charges must go through support/refund.

**Request:**
```json
{ "ticketId": "tick1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "approved": true } }
```

---

### `POST /dispatch/quote` **(Auth)**

Send the itemized quote for a walk-in or mechanic ticket: `quotedAmount` plus optional `items` (`{name, qty, unitPrice, serviceCode?}`; catalog lines carry `serviceCode` so warranty days/parts are snapshotted). When `items` is present the service computes each `amount` and requires the total to match `quotedAmount`. The ticket records `shopQuotedAmount`, `quoteItems`, `quoteVersion`, and `quoteHistory`, and moves to `"9"` (Quoted). Only the assigned (or, for walk-ins, named) shop's operator or an admin; towers get `403`, and tow tickets are refused (`400`). Allowed from `"2"`/`"3"`/`"10"` (plus legacy `"13"`/`"14"`). While still `"9"`, the shop may amend: the previous version is appended to `quoteHistory` and `quoteVersion` increments. Approved quotes cannot be amended. `finalAmount` is refused (`400`). Optional `workType` and fault `faultPhotos` ride along. Cash approval creates a `PENDING` cash charge automatically; SePay must be `HELD`/`CONFIRMED` first. A vehicle that cannot be repaired closes via `POST /dispatch/unfixable`; shop tickets refund in full, while an SOS closes call-out-only.

**Request:**
```json
{ "ticketId": "tick1", "quotedAmount": 150000, "workType": "Chain", "items": [{ "name": "Chain", "qty": 1, "unitPrice": 150000 }] }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "quoted": true } }
```

---

### `POST /dispatch/quote/approve` **(Auth)**

Approve the pending quote, moving the ticket to `"6"` (In progress) with the rider as actor: from `"9"` (binding quote), or the legacy variants (`"11"` final quote, matched/arrived carrying a quote, or `"10"`/`"14"`/`"9"` carrying a final). Only the ticket's rider. **Cash** needs no pre-existing charge: the service creates a `PENDING` cash charge, and the rider confirms it at Mark ready before resolving (`400` "Confirm cash received before resolving" otherwise). **SePay** requires a `HELD` or `CONFIRMED` charge first (`400` "Payment required before starting work"). Stamps `paymentArmed` plus `quoteApprovedAt`. The rider may instead decline the quote with `POST /dispatch/quote/decline`, which clears the quote and returns the ticket to its pre-quote state (`"2"` for a walk-in, `"3"` for a mechanic; a quote sent from `"10"`/`"13"`/`"14"` restores that state) so the shop can re-quote.

**Request:**
```json
{ "ticketId": "tick1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "approved": true } }
```

---

### `POST /dispatch/quote/decline` **(Auth, rider)**

Decline the shop's pending quote. Rider only, while the ticket is `"9"` and is a `WALK_IN` or `MECHANIC`. Clears `shopQuotedAmount`, `quoteItems`, the invoice fields, and the approval stamps, records `quoteDeclinedAt`/`quoteDeclineReason`, cancels pending charges, refunds held/confirmed/partial charges, and restores `preQuoteStatus` so the shop can send a revised quote. A walk-in quoted from Matched returns to `"2"`, a mechanic quoted from Arrived returns to `"3"`, and quotes sent from `"10"`/`"13"`/`"14"` restore those states; tickets without a recorded pre-quote status fall back to `"2"` for walk-ins and `"3"` otherwise. The quote history stays on the ticket; the reason is optional (≤280 chars).

**Request:**
```json
{ "ticketId": "tick1", "reason": "Price too high" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "declined": true } }
```

---

### `POST /dispatch/estimate` **(Auth, shop)**

Optional repair estimate on **tow** tickets: the drop-off shop pre-quotes the repair while the tow is still inbound, and the tow leg keeps its own lifecycle (status untouched). Only the destination shop's operator (or an admin); walk-ins get `400` — they quote once via `POST /dispatch/quote`. Allowed while the ticket is `"1"`, `"2"`, or `"3"`. A live estimate is refused (`400` "Estimate already sent"), an approved one is refused (`400` "Estimate already approved"), and an expired one frees a resend. `estimateAmount` is a non-negative integer VND; optional `estimateNote` (≤500 chars) and `eta` (seconds) ride along. Writes `estimateAmount`, `estimateBy`, `estimatedAt`, and `estimateExpiresAt` (24-hour TTL); the rider hears "Repair estimate ready". The estimate is advisory and non-binding — the repair price is quoted on the walk-in ticket spawned at drop-off. Destination edits and a destination decline clear the estimate; the rider's own decline clears it and reopens drop-off picking.

**Request:**
```json
{ "ticketId": "tick1", "estimateAmount": 150000, "estimateNote": "Chain + sprocket", "eta": 3600 }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "estimated": true } }
```

---

### `POST /dispatch/estimate/approve` **(Auth, rider)**

Rider approves the pending **tow** estimate — advisory only, never moves status: it requires a live, unapproved `estimateAmount` on the ticket and stamps `estimateApprovedAt` (`400` "No estimate awaiting approval" / "Estimate expired" / "Estimate already approved"). The destination shop hears "Estimate approved". Legacy shop estimates (`"13" → "14"`, stamping `estimateApprovedAt`) remain approvable until those tickets close; new estimates are tow-only.

**Request:**
```json
{ "ticketId": "tick1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "approved": true } }
```

---

### `POST /dispatch/estimate/decline` **(Auth, rider)**

Rider declines the **tow** estimate: the estimate block clears without touching status. When the declined shop held the drop-off, the destination clears (`destinationShopId`/`destinationSnapshot`/`destinationPoint`) and `needsNewDestination` is set so the rider repicks; either way the shop lands in `declinedShopIds`. The destination shop hears "Estimate declined" (the push names the shop explicitly, since the destination may already be cleared). Legacy shop estimates still return the ticket to `"1"` (Pending) and append the shop to `declinedShopIds`.

**Request:**
```json
{ "ticketId": "tick1", "shopId": "shop9" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "declined": true } }
```

---

### `POST /dispatch/mobile-shop/fix` **(Auth, mobile shop)**

Submit the repair quote on an assigned SOS mobile-shop visit. Only the mobile shop's operator or an admin, from `"3"` (Arrived) only. `fixAmount` is a non-negative integer stored as `finalAmount`; optional `items` (`{name, qty, unitPrice}`) are normalized to `invoiceItems` and their total must match `fixAmount`. The ticket moves to `"9"` (Quoted) for the rider's decision. The fee is immutable after submission — the shop cannot edit it from `"9"`; a declined quote returns to `"3"` so the same shop can send a revised quote. The quote version and `quoteHistory` are recorded.

**Request:**
```json
{ "ticketId": "tick1", "fixAmount": 250000, "items": [{ "name": "Battery", "qty": 1, "unitPrice": 250000 }] }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "updated": 1 } }
```

---

### `POST /dispatch/mobile-shop/fix/approve` **(Auth, rider)**

Approve the mobile shop's pending fix quote. Rider only, while the SOS is `"9"`. A `CASH` charge is created `PENDING` automatically when no charge exists; a `SEPAY` charge must already be `HELD`/`CONFIRMED` (`400` "Payment required before approving the fix"). Stamps `mobileFixApprovedAt` and moves the ticket to `"6"` (In progress). The shop marks the fix ready at `"7"`; the rider resolves at `"4"` after confirming cash.

**Request:**
```json
{ "ticketId": "tick1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "approved": true } }
```

---

### `POST /dispatch/mobile-shop/fix/decline` **(Auth, rider)**

Decline the mobile shop's pending fix quote. Rider only, while the SOS is `"9"`. The declined quote is appended to `quoteHistory`, `mobileFixDeclinedAt`/`mobileFixDeclineReason` are stamped, the fix amount/items clear, and the ticket returns to `"3"` (Arrived) so the same shop can send a revised quote. Pending charges are cancelled and held/confirmed/partial charges are refunded. Use `POST /dispatch/mobile-shop/change` to drop the shop instead.

**Request:**
```json
{ "ticketId": "tick1", "reason": "Price too high" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "declined": true } }
```

---

### `POST /dispatch/mobile-shop/change` **(Auth, rider)**

Drop the current mobile shop from an SOS at `"3"` (Arrived) or `"9"` (Quoted) and keep searching. Rider only, not while a dispute is under review. The current visit's call-out/travel and fix amount/items are appended to `mobileFeeHistory`; the quote is appended to `quoteHistory`; the shop and operator are added to the ticket exclusions and former assignments; the chat is archived; the assignment and current quote fields clear; pending charges are cancelled and held/confirmed/partial charges are refunded. The ticket returns to `"1"` (Pending), recomputes candidates excluding the dropped shop/operator, and pushes the rider plus nearby mobile shops. Returns `noCandidates: true` when nobody else is nearby. If the rider later cancels, the recorded visit remains payable.

**Request:**
```json
{ "ticketId": "tick1", "reason": "Price too high" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "changed": true, "requeued": true, "noCandidates": false } }
```

---

### `POST /dispatch/unfixable` **(Auth, shop)**

Close the job terminal as unfixable (status `"15"` Unfixable): the shop cannot repair the vehicle on site. Only the shop's operator or an admin, from `"2"` (Matched), `"3"` (Arrived), `"6"` (In progress), or `"10"` (In shop); SOS is allowed only from `"3"`. The action disappears once a quote is sent. Requires a free-text `reason` plus at least one evidence `photoUrls` Storage path under `dispatch/{ticketId}/` (no `http` URLs; `400` otherwise). Stores `unfixable {reason, photoUrls, by, at}`, stops any running waiting clock, and pushes the rider urgently. WALK_IN/MECHANIC tickets also create a pending return-tow offer so the rider can send the vehicle home. Shop tickets cancel pending charges and refund held SePay in full. SOS tickets retain a call-out-only charge (travel and repair are not charged), unless the assigned mobile shop was within 1 km of the pickup at accept (`mobileCallOutWaived: true`, call-out `0`); any received amount above the call-out is refunded. If a direct same-vehicle TOW or a network TOW is available, a 2-minute grace task waits for the shop to offer or release; otherwise a continuation SOS is created immediately. No `final` is recorded and the shop's `completedJobs` does not increment.

**Request:**
```json
{ "ticketId": "tick1", "reason": "Frame bent beyond spec", "photoUrls": ["dispatch/tick1/frame1.jpg"] }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "unfixable": true } }
```

---

### `POST /dispatch/tower/cancel` **(Auth, tower)**

Mid-tow re-match: the engaged tower bows out while the tow is `"2"`/`"3"`. Only the assigned operator/assignee or an admin (`403` otherwise); non-tow or unassigned tickets get `400`. A `reasonCode` (free-form ≤64) is required. Optional fresh `lat`/`lng` (defaults to the ticket pin) freeze the current assignment's tracked `jobTrack` distance into `towLegs`, restamp a partial `towFare.final` (deadhead only, `partial: true`), and record the pickup in `pickupHistory`. The assignment clears, `towerSearch` goes `"ACTIVE"`, ETAs reset, and the tow returns to `"1"` (Pending) with fresh nearby-tower candidates — the radial tow broadcast resumes and the rider hears "Finding another tower".

`reasonCode: "TOWER_CANCEL_BREAKDOWN"` is a genuine breakdown: the payable partial is `perKm × (traveledDeadheadKm + loadedTraveledKm)` with no base, where loaded distance is 0 when the vehicle was not marked loaded. The original ceiling is stored in `towFeeCap`, the partial is appended to `towFeeHistory`, and no `TOWER_CANCEL_MID` dispute or tower cancel counters are filed. The replacement tower starts from the current breakdown point; its estimate is capped so the old partial plus the new fare never exceeds the original ceiling.

**Request:**
```json
{ "ticketId": "tick1", "lat": 10.69, "lng": 106.59, "reasonCode": "TOWER_CANCEL_BREAKDOWN", "note": "Hydraulic failure" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Tower search restarted", "data": { "updated": 1, "requeued": true } }
```

---

### `POST /dispatch/tow/loaded` **(Auth, tower)**

Mark the vehicle loaded at pickup. Only the assigned tower operator/assignee or an admin, while the tow is `"3"` (Arrived). Stamps `loadedAt`; the tower must mark loaded before delivery, and the client starts measuring the loaded leg from that point. A later genuine breakdown bills the tracked loaded distance together with the traveled deadhead, while a normal re-match keeps the prior partial audit-only. Optional `photoUrls` (Storage paths under `dispatch/{ticketId}/`) are stored as `loadedPhotos` and shown to the rider in Notes and pictures.

**Request:**
```json
{ "ticketId": "tick1", "photoUrls": ["dispatch/tick1/loaded-1.jpg"] }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "loaded": true } }
```

---

### `POST /dispatch/tow/received` **(Auth, rider)**

Confirm receipt after the assigned tower marks a TOW delivered. Rider only, while the TOW is `"4"` (Resolved) with `deliveredAt` set. Stamps `receivedAt`, writes a system event, and pushes the operator. Optional `photoUrls` are stored as `receivedPhotos` and shown in Notes and pictures. Repeated calls are idempotent.

**Request:**
```json
{ "ticketId": "tick1", "photoUrls": ["dispatch/tick1/received-1.jpg"] }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "received": true } }
```

---

### `POST /dispatch/waiting` **(Auth, participant)**

Waiting-fee summary for a ticket's current clock: `{active, elapsedSeconds, fee, graceMinutes, capMinutes, withinRadius}`. Only the rider, the ticket's operator/assignee, or an admin. The clock starts when a tow's rider marks arrival (`2→3`) — or when a destination shop declines with a tower engaged — and stops on `"6"`/`"7"`/`"4"`/`"5"` and on unfixable/re-match. `fee` bills each started minute at `waitingRatePer15Min`/15 from `platform_config/global`, after a 10-minute grace, capped at 60 minutes (both config-tunable), and accrues only while the tower's live fix sits within 200 m of the rider pin.

**Request:**
```json
{ "ticketId": "tick1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "active": true, "elapsedSeconds": 900, "fee": 0, "graceMinutes": 10, "capMinutes": 60, "withinRadius": true } }
```

---

### `POST /dispatch/shop/requests` **(Auth)**

Inbound walk-ins addressed to the caller's shop, pending only, newest first. Only the shop's operator or an admin.

**Request:**
```json
{ "shopId": "shop9" }
```

---

### `POST /dispatch/shop/records` **(Auth)**

Recent engagements handled by the caller's shop, newest first (`limit` 1–50, default 20). Only the shop's operator or an admin. Feeds the provider Records surface with the rider's rating per row.

**Request:**
```json
{ "shopId": "shop9", "limit": 20 }
```

---

### `POST /dispatch/feed` **(Auth + `RIDER` license)**

Unified in/out record feed for the Records surface: the caller's own tickets (`direction: "out"`) merged with tickets addressed to them — pending and recent walk-ins at providers they operate (non-`DENIED`) plus tickets assigned to a provider they operate (`direction: "in"`) — newest-first, capped (`limit` 1–50, default 50).

**Request:**
```json
{ "limit": 20 }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [{ "id": "tick1", "direction": "out", "otherParty": {"id": "shop9", "name": "Fix Shop", "kind": "SHOP", "label": "12 Le Loi", "openNow": true, "ratingAvg": 4.5, "ratingCount": 12}, "...": "..." }] }` — `direction` is `out` for the caller's own tickets, `in` for tickets addressed to them; `otherParty` names the counterparty (assigned shop or tower — `kind` mirrors the provider record, `TOW` for towers — or rider display name; `null` when unassigned or unnamed, including pending tows that only have a drop-off shop). Shop and tower parties carry `lat`/`lng` when the provider record holds them. Tickets with a registered destination additionally carry `destinationParty` in the same shape (shop only). Shop parties additionally carry `label`, `openNow`, `ratingAvg`, and `ratingCount` when the provider record holds them (computed fresh at feed time); rider parties carry names; rider parties additionally carry
`ratingAvg`/`ratingCount` when the rider record holds them. Display names only. Outbound rows resolve the shop through `assignedShopId`, then the addressed `providerId`, so pending and declined walk-ins already name their shop; the tow drop-off shop is never the counterparty and arrives only via `destinationParty`. Live tickets (`2`/`3`/`4`/`6`/`7`/`9`) additionally carry the counterparty `phone` — the rider's number on inbound rows, the operator's on shop rows — omitted on pending, cancelled, and declined tickets and whenever no number is registered. A provider row for a previous assignment carries `formerAssignment: true`, `formerAssignmentAt`, `formerAssignmentKind` (`TOW` or `MOBILE_SHOP`), and `formerAssignmentReason` (`TOWER_CANCEL` or `RIDER_DECLINED_FIX`) so the client can distinguish a tower cancellation from a declined mobile-fix quote.

---

### `POST /dispatch/destination` **(Auth + `RIDER` license)**

Change a ticket's drop-off: a registered repair-shop destination (`destinationShopId`, must be an `ACTIVE`, non-suspended `SHOP` that services the towed class) or a free-form point (`destinationPoint {lat, lng, label?}`, which clears the shop). Only the rider, while the ticket is pending/matched/arrived. Walk-in tickets have no editable destination. The chosen destination is snapshotted onto the ticket, and any tow estimate on file (`estimateAmount`/`estimateNote`/`estimateExpiresAt`/`estimateApprovedAt`) is cleared — estimates belong to the shop that quoted them. The new shop hears `"Incoming tow"` and the previous shop (when replaced) hears `"Drop-off changed"`; on matched/arrived tickets with an engaged tower the tower hears `"Drop-off updated"`, its pickup/drop-off ETAs are restamped from the live fix, and the TOW fare is re-quoted for the new route with the leg ceiling rebased to the new quote instead of the old ceiling. When the vehicle is already loaded, the re-quote includes the loaded distance already traveled plus the route from the tower's current position to the new drop-off. A pending retarget is marked and rebased when the next tower accepts; prior genuine-breakdown partials stay payable. Retargeting to a shop that has switched duty off is refused (`400 "Destination shop is not accepting drop-offs"`); an unchanged committed destination remains valid.

**Request:**
```json
{ "ticketId": "tick1", "destinationPoint": { "lat": 10.71, "lng": 106.61, "label": "Home" } }
```

---

### `POST /dispatch/destination/decline` **(Auth)**

Decline a drop-off: only the destination shop's operator (or admin), on a non-terminal ticket carrying that shop as `destinationShopId` — pending included, so the shop can bow out as soon as it is told. A `reasonCode` is required (`SHOP_FULL`, `SHOP_CLOSED`, `SHOP_PARTS_DELAY`, `SHOP_OTHER`). Clears the destination (+ snapshot + the creation-time point shadow, so no ghost drop-off survives) and any tow estimate on file, without touching the ticket status — the ticket sets `needsNewDestination: true` and the engaged tower keeps the job and waits for the rider's new drop-off — freezes the traveled leg (`towLegs`, haversine from the tower's last fix, `actual` only when fresh; no leg is written when no tower is engaged) into the running `towDistanceMeters`, and starts the waiting clock when a tower is engaged. Stores `destinationDecline` so the rider sees why; provider payloads for the next tower omit it. Auto-files a `SHOP_DECLINE_DROPOFF` dispute against the shop and increments its `declineCount`. Notifies the rider (`rider` audience, so the notice reaches the rider at any status) to pick a new drop-off plus the engaged tower when there is one. Re-picking a shop recorded in `declinedShopIds`/`towLegs` is refused with `400` — first picks pass, declined shops stay declined for the life of the ticket.

**Request:**
```json
{ "ticketId": "tick1", "reasonCode": "SHOP_FULL" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "declined": true, "legKm": 2000 } }
```

### `POST /dispatch/eta/refresh` **(Auth + `RIDER` license)**

Restamp a tow's ETAs from the tower's live fix (same computation as accept: drive plus hook-up, minute-rounded under 15 min). Only the rider, only their own tow, only while matched/arrived with an engaged tower — strangers get `403`, anything else `400`. Best-effort: a stale tower fix simply leaves the stored ETAs untouched. The rider client polls this every few minutes while a job is live.

**Request:**
```json
{ "ticketId": "tick1" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "updated": 1 } }
```

### `POST /dispatch/fare/estimate` **(Auth)**

Preview a pending tow's fare from a viewer position (deadhead) plus the ticket destination (loaded), using the platform rate card. Display-only — nothing is stored and no ceiling is committed; the binding quote is stamped at accept. Any authenticated user (towers browsing the board are the usual callers); non-pending or non-tow tickets get `400`.

**Request:**
```json
{ "ticketId": "tick1", "lat": 10.69, "lng": 106.59 }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "data": { "estimate": 200000, "ceiling": 220000, "deadheadKm": 3, "loadedKm": 8, "night": false, "vehicleClass": "SOLO_BIKE" } }
```

---

### `POST /dispatch/deliver` (Cloud Tasks only)

Fan out a ticket: pending `SOS` goes to nearby mobile-shop operators (`"SOS request near you"` + ticket data); pending `TOW` goes to nearby accepting towers (`"Tow request near you"`); a tow naming a shop destination additionally notifies that shop's operator (`"Incoming tow"`, `destination-shop` audience with the target `shopId` carried in the task body, on creation and on shop retargets — informational, the shop still cannot accept); a tow retargeted away notifies the previous shop (`"Drop-off changed"`, same audience, carried `shopId`); cancelling a tow with a shop drop-off notifies that shop (`"Tow cancelled"`); an expired walk-in notifies its shop (`"Walk-in expired"`); pending `WALK_IN` goes to the named shop's operator (`"Walk-in request"`); `audience: "operator"` routes to the ticket's operator instead (quote approvals, rider cancels, arrivals, resolves, late pickups, destination edits/declines) with an explicit `title`/`body`, falling back to a generic ticket update; `audience: "rider"` routes to the rider with an explicit `title`/`body` at any status (destination declines); `audience: "tower-candidates"` recomputes nearby towers and sends `"Tow request withdrawn"` (pending-TOW cancel only); `audience: "destination-shop"` routes to the carried `shopId` (falling back to the ticket's `destinationShopId`) operator with an explicit `title`/`body`; manual rider cancels also push the rider a `"Request cancelled"` confirmation (the `CANCELLED` status body stays expiry-only for sweeps); any other status notifies the rider with a per-type title (`SOS`/`Tow`/`Repair`/`Walk-in update`). Skipped when FCM is disabled, the ticket is gone, or (for status pushes on cancelled tickets) there is no body.

**Request:**
```json
{ "ticketId": "tick1", "audience": "operator", "shopId": "shop9", "title": "Quote approved", "body": "The rider approved your quote — tap to view" }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "delivered": 1, "skipped": false } }`

---

## Support

### `POST /support` **(Auth)**

Body `{category, message, ticketId?}`. Categories: `PAYMENT`, `SAFETY`,
`APP`, `PROVIDER`, `OTHER`. Message 10-1000 characters.

### `POST /support/mine` **(Auth)**

Lists the caller's support requests, newest first.

### `POST /admin/support` **(Admin)**

Body `{status?}`. Lists support requests by status (default `OPEN`).

### `POST /admin/support/respond` **(Admin)**

Body `{supportId, answer, close?}`. Writes the reply and marks the request
`ANSWERED` or `CLOSED`.

## Bookings

### `POST /bookings/config` **(Auth)**

Returns booking defaults and limits.

### `POST /bookings/availability` **(Auth, rider)**

Body `{providerId, date?}`. Returns suggested slots for the day, remaining
capacity, `freeForm` when the shop has no hours, and advisory `outsideHours`
flags. Open hours only guide suggestions; a shop may accept any time.

### `POST /bookings` **(Auth, rider)**

Body `{providerId, scheduledAt, serviceCodes?, note?, vehicleId?,
arrivalMode?, origin?, bufferMinutes?}`. Selected services must carry the
`BOOKING` channel and matching service `vehicleClasses` (legacy services
without channels count as both). Bookings are SHOP-only. Creates a
`REQUESTED` booking.
`arrivalMode` is `SELF` (ride it) or `TOW` (tow it); `TOW` requires an `origin`
pickup point. `bufferMinutes` sets the smart reminder lead. Requests outside
advisory hours are allowed when a note is provided. Confirmation is always a
shop decision.

### `POST /bookings/respond` **(Auth, provider)**

Body `{bookingId, accept, reason?}`. Accepting claims capacity atomically;
declining records the reason and notifies the rider.

### `POST /bookings/cancel` **(Auth)**

Body `{bookingId, reason?}`. The rider or shop cancels a requested or confirmed
booking; confirmed capacity is released.

### `POST /bookings/arrive` **(Auth, rider)**

Body `{bookingId}`. Checks the rider in and opens a `WALK_IN` ticket linked to
the booking. `allowOffDutyShop` is used so a confirmed booking never bounces
because advisory hours say closed.

### `POST /bookings/tow` **(Auth, rider)**

Body `{bookingId}`. Files the go-TOW for a confirmed `TOW` booking near the
appointment time. Pickup is the booking origin, destination is the shop, and
the tow ticket carries `bookingId`. Returns the existing go-TOW if one is
already open.

### `POST /bookings/update` **(Auth, rider)**

Body `{bookingId, arrivalMode?, origin?, bufferMinutes?}`. Re-plans how the bike
reaches the shop and re-arms the reminder. Only open bookings can change.

### `POST /bookings/deposit/request` **(Auth, provider)**

Body `{bookingId}`. Creates a SePay deposit request on the linked work ticket.
The job cannot advance to in-progress until the deposit is confirmed or waived.

### `POST /bookings/deposit/checkout` **(Auth, rider)**

Body `{bookingId}`. Returns the SePay checkout fields for the pending deposit.

### `POST /bookings/deposit` **(Auth, provider)**

Body `{bookingId, collected}`. Marks a booking deposit as collected in cash at
the shop or waived. Cash deposits are a shop ledger credit: the platform does
not charge them online, and the shop receives that cash directly. The final
bill subtracts the credit before creating the remainder payment.

### `POST /bookings/complete` **(Auth, provider)**

Body `{bookingId}`. Marks an arrived or confirmed booking complete.

### `POST /bookings/mine` **(Auth, rider)**

Lists the rider's bookings, newest scheduled first.

### `POST /bookings/shop` **(Auth, provider)**

Body `{providerId}`. Lists bookings for a shop owned by the caller.

## Ratings

Bidirectional 1–5 ratings per ticket (one per rater/target/ticket; resubmits update), each with an optional ≤280-char comment. Targets are `SHOP` or `RIDER` — towers are rated under `SHOP` by design (same provider collection and target-id keying, so the kind is moot; splitting kinds would strand historic ratings across two aggregates). The displayed average and count use the **latest 100 non-excluded ratings** per target; older ratings remain in history and roll out as new ones arrive. Ratings excluded by an appeal or a dispute outcome never count. Averages denormalize to `ratingAvg`/`ratingCount` on users/providers and onto the ticket (`helperRating`/`riderRating`). Provider reads additionally report `completedJobs` (resolved tickets fulfilled by the shop) and `window` (100).

### `POST /ratings` **(Auth)**

Rate after a ticket resolves (`400` otherwise). Riders rate the helper (assigned shop or destination shop); helpers (the shop or tower operator) rate the rider. Rating a destination shop additionally requires the shop to have fulfilled the ticket (`fulfilledByShopId`, stamped on `READY`) — a tow that went home produces no rateable shop. Ratings that move a shop average bust the shop cache so the new mean is visible immediately.

**Request:**
```json
{ "targetId": "shop9", "targetKind": "SHOP", "ticketId": "tick1", "score": 5, "text": "Fast and careful" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Rating submitted", "data": { "avg": 5, "count": 1, "updated": 1 } }
```

---

### `POST /ratings/reply` **(Auth)**

Reply to a rating. Only the rated party: the shop's operator for `SHOP` targets, the user themselves for `RIDER` targets (admins bypass). Last write wins.

**Request:**
```json
{ "ratingId": "rate1", "reply": "Thanks for visiting!" }
```

**Response `200`:**
```json
{ "statusCode": 200, "status": "SUCCESS", "message": "Reply posted", "data": { "replied": true } }
```

---

### `POST /ratings/by-ticket` **(Auth)**

Ratings filed on one ticket (either direction), so the reply box can bind to the real rating id. Visible to the ticket rider, the assigned/named provider's operator, and admins (`403` otherwise). Each row includes `excluded` and the latest `appealStatus`.

**Request:**
```json
{ "ticketId": "tick1" }
```

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": [{ "id": "rate1", "targetId": "shop9", "targetKind": "SHOP", "score": 5, "reply": null, "repliedAt": null, "excluded": false, "appealStatus": null }] }`

---

### `POST /ratings/received` **(Auth)**

Ratings received by the caller as a rider and for every provider they operate. Each rating includes the author, score, comment, ticket, `excluded`, `appealStatus`, `appealResolution`, and `canAppeal` (30-day window, no open appeal, fewer than 2 lifetime appeals).

**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "rider": { "id": "rider1", "name": "Rider", "avg": 4.8, "count": 12, "window": 100, "ratings": [] }, "providers": [{ "id": "shop1", "name": "Shop", "avg": 4.9, "count": 40, "window": 100, "ratings": [] }] } }`

### `POST /appeals` **(Auth)**

File an appeal for one of three subjects. `note` is required; up to 5 photos. One open appeal per subject per filer; lifetime limits apply.

**Request:** `{ "subjectKind": "RATING" | "REPORT" | "DISPUTE", "subjectId": "…", "reason": "…", "note": "…", "photoUrls": [] }`

| Subject | Who can appeal | Window | Reasons | Resolution |
|---|---|---|---|---|
| `RATING` | rated party | 30 days | `RETALIATORY`, `NOT_THE_SERVICE`, `WRONG_TICKET`, `ABUSIVE_CONTENT`, `SPAM`, `OTHER` | `REMOVE` / `KEEP` |
| `REPORT` | sanctioned target of a resolved report with an action | 14 days | `FALSE_REPORT`, `NOT_MY_CONDUCT`, `CONTEXT_MISSING`, `NEW_EVIDENCE`, `PROCEDURAL_ERROR`, `OTHER` | `UPHOLD` / `OVERTURN` |
| `DISPUTE` | either party to a resolved/dismissed money dispute | 7 days | `NEW_EVIDENCE`, `WRONG_OUTCOME`, `AMOUNT_ERROR`, `PROCEDURAL_ERROR`, `OTHER` | `UPHOLD` / `OVERTURN` / `ADJUST` |

An appeal snapshots the original rating/report/dispute at filing time so later changes cannot rewrite the record.

### `POST /appeals/eligible` **(Auth)**

Empty body. Returns `{ ratings, reports, disputes }` for the caller, with `canAppeal`, `appealStatus`, and the subject snapshot. Report snapshots include the admin `actionNote`; dispute snapshots include the `adjustedAmount`.

### `POST /admin/appeals` **(Admin)**

List appeals, optional `subjectKind` and `status` filters. Each row carries the appellant name and the immutable subject snapshot.

### `POST /admin/appeals/decide` **(Admin)**

**Request:** `{ "appealId": "ap1", "resolution": "UPHOLD" | "OVERTURN" | "ADJUST" | "REMOVE" | "KEEP", "note": "…", "adjustedAmount": 120000 }`

- `RATING`: `REMOVE` excludes the rating and recomputes the last-100 average; `KEEP` leaves it.
- `REPORT`: `OVERTURN` reverses the report's standing delta, clears a restriction caused by that report, and restores a suspended provider/blocked rider.
- `DISPUTE`: `OVERTURN` applies the opposite outcome; `ADJUST` applies a new partial amount. A new adjustment/refund is recorded instead of rewriting the original settlement.

### Rating auto-exclusion

When a `SERVICE_QUALITY` dispute resolves `SHOP` (provider wins), the rider's low rating (≤3) of that provider on the same ticket is excluded automatically. When a `RIDER_CONDUCT` dispute resolves `RIDER`, the provider's low rating (≤3) of that rider is excluded. Exclusions are audited with `exclusionSource: "DISPUTE"` and `exclusionRef`; they are not reversible from the rating itself.

---

## Payments

Two rails (full lifecycle in [`PAYMENTS.md`](../domains/PAYMENTS.md)). Charges are created `PENDING`, SePay IPNs move them to `HELD`, the payee confirms cash to `CONFIRMED`, and refunds settle to `REFUNDED`/`PARTIAL`. An unfixable close cancels pending charges (`CANCELLED`). Commission splits and the refund policy come from `platform_config/global`. Rider charges are itemized per bill: a TOW journey is one bill whose tow item (fare + waiting fee) sits beside the repair quote on its linked drop-off walk-in; an SOS that continues into a TOW keeps the SOS call-out and the continuation TOW on the same bill. Each item is paid by its own charge to its own payee.

One active charge per ticket is enforced by `payment_guards/{ticketId}` inside a Firestore transaction. `POST /payments/create` and `POST /payments/confirm-cash` are additionally throttled per `uid + ticketId` (20 attempts/minute by default, `PAYMENT_WRITE_LIMIT_PER_MIN`); `429` carries a stable payment error message. The write limiter is separate from the per-IP limiter mounted in `index.ts`.

### `POST /payments/create` **(Auth, rider)**

Create a charge for the ticket's payable amount. SOS travel lines expose `mobileTravelKm` and `mobileTravelRate` with the fee so the bill can show `km × rate`. A tower's delivery resolve auto-creates a pending CASH charge when none exists, so the tower can confirm cash on the spot (the rider may still switch to SePay from the bill). A TOW bills `towFare.final` (or `towFare.estimate` before settlement) plus `towFare.waitingFee` and any payable `towFeeHistory`; WALK_IN/MECHANIC bill `shopQuotedAmount`, else the legacy `finalAmount`; an SOS bills call-out + travel + fix (`finalAmount`) at `"9"`/`"7"`/`"4"` plus `mobileFeeHistory`, and **call-out only** when unfixable (or nothing when the call-out was waived). A rider-cancelled TOW bills its traveled partial (and genuine-breakdown history); a rider-cancelled SOS bills call-out + travel plus `mobileFeeHistory`. A normal re-match partial stays audit-only. Refused for a cancelled/declined WALK_IN/MECHANIC, when a non-SOS ticket is unfixable, or when the method is disabled in platform config (`400` "Payment method is disabled"). Status `PENDING`, commission split snapshotted, and the payee resolved to the first shop carrying an operator (`assignedShopId` → `providerId` → `destinationShopId`) (`400` "Ticket has no payee yet" when none).

The create is idempotent per ticket. A retry with the **same** method returns the existing `PENDING`/`HELD`/`CONFIRMED`/`PARTIAL` charge with `reused: true` and HTTP `201`. A pending SePay charge can switch to cash: it is cancelled through SePay's Cancel Order API first, and the switch is refused if SePay reports it captured. A pending CASH charge can also switch to SePay: the pending cash charge is cancelled and the SePay charge created. Other method changes while a charge is active return `409` "Ticket already has an active payment". A `HELD`/`CONFIRMED`/`PARTIAL` charge cannot be switched without a refund. For `SEPAY`, a reused `PENDING` charge also gets a freshly signed checkout bridge URL, so reopening an unpaid QR does not create a duplicate payment. New charges get `201` and `reused: false`. `payment_guards/{ticketId}` backs this check transactionally, and is cleared when a charge is fully refunded or cancelled. SEPAY charges also return a signed `checkout` payload (`action`, `method: "POST"`, `fields`, `qrUrl`).

**Request (ticket charge):**
```json
{ "ticketId": "tick1", "method": "SEPAY" }
```

**Request (VIP subscription):**
```json
{ "planId": "MONTHLY", "method": "SEPAY" }
```

Send exactly one of `ticketId` or `planId`. Subscription charges are created against a synthetic `SUB-{uid}-{planId}` guard, use the server-side plan amount, and are only available through SePay. A reused `PENDING` subscription charge returns a freshly signed checkout URL; a `HELD`/`CONFIRMED` one returns `reused: true` without a checkout so the client can refresh `/users/me`. The SePay IPN activates or extends `users/{uid}.subscription` from the plan duration, then clears the payment guard. Subscription charges are excluded from payout settlement and the ticket ledger audit.

**Response `201`:** `{ "statusCode": 201, "status": "SUCCESS", "message": "Payment created", "data": { "id": "pay1", "status": "PENDING", "reused": false, "...": "..." } }`.

### `POST /payments/cancel` **(Auth, rider)**

Cancel the ticket's active `PENDING` charge before payment is captured. Used by the SePay hosted page's "Cancel transaction" action and by the mobile back/cancel flow. A pending SePay charge is cancelled through SePay's Cancel Order API using the charge's `qrRef`; a gateway `404` or an already-cancelled order is treated as success. If SePay reports the order captured, the local charge is left intact and the request is refused. On success the charge becomes `CANCELLED`, the ticket checkout fields are cleared, and `payment_guards/{ticketId}` is removed so a fresh charge can be created. Returns `{ "cancelled": true, "method": "SEPAY" }`; returns `{ "cancelled": false, "method": null }` when there is no active charge.

**Request:**
```json
{ "ticketId": "tick1" }
```

### `POST /payments/ipn` (SePay only)

Public IPN callback for VietQR charges, mounted before the rate limiters. The `Authorization: Apikey {SEPAY_SECRET_KEY}` header is verified (`403` otherwise) and the callback is idempotent per `qrRef`. A missing or non-positive gateway amount is `400`; an amount that does not equal the charge is `400`. Moves `PENDING` → `HELD` with the gateway `ipnRef` and returns the current charge for already-held/confirmed callbacks. `REFUNDED`, `PARTIAL`, and `CANCELLED` charges are rejected (`400` "Payment cannot be held").

### `POST /payments/confirm-cash` **(Auth, payee)**

The payment's payee confirms cash received roadside; admins bypass. Moves the ticket's `PENDING` cash charge to `CONFIRMED` with `confirmedBy`/`confirmedAt` in one conditional transaction, so two devices cannot confirm twice; the loser gets `404` "Pending cash payment not found". Any caller other than the charge's payee or an admin receives `403`. Throttled per `uid + ticketId` alongside create.

**Request:**
```json
{ "ticketId": "tick1" }
```

### `POST /payments/one` **(Auth, participant)**

Charges for a ticket, visible to the rider, the ticket's operator/assignee, and admins (`403` otherwise).

**Request:**
```json
{ "ticketId": "tick1" }
```

### `POST /payments/all` **(Admin)**

Charge ledger, newest first, with optional `status` / `limit`.

**Request:**
```json
{ "status": "HELD", "limit": 50 }
```

### `POST /refunds/request` **(Auth, rider)**

File a refund request for a received payment (`HELD`/`CONFIRMED`/`PARTIAL`).
The payment is **not** marked refunded: it stays as-is until an admin confirms
the bank transfer. The request snapshots the rider's payout account (set via
`PUT /payouts/account`) for the transfer. One open request per payment; the
amount defaults to the remaining refundable balance. Refund policy applies
(`NONE` blocks, `PARTIAL` blocks full refunds).

**Request:**
```json
{ "paymentId": "pay1", "amount": 100000, "reason": "Unfixable" }
```

### `POST /refunds/mine` **(Auth)**

The caller's refund requests, newest first (`REQUESTED`, `APPROVED`, `SENT`,
`CONFIRMED`, `REJECTED`, `FAILED`).

**Request:** `{ "limit": 20 }`

### `POST /payouts/mine` **(Auth)**

The caller's payout history and running totals. `batches` are settled payout batches newest first (default 50, max 100), each carrying `id`, `payeeId`, `payeeName`, `gross`, `commission`, `refunded`, `net`, `itemCount`, `paymentIds`, `ticketIds`, `status: "PAID"`, `payoutRef`, `payoutMethod: "MANUAL"`, `note`, `batchedUid`, `batchedAt`, and `createdAt`. `pending` sums the caller's received-but-unstamped online charges (`gross`, `commission`, `refunded`, `net`, `itemCount`, `paymentIds`, `ticketIds`; cash is excluded) plus `commissionOwed` and `available` (`net - commissionOwed`, floored at 0); `settled` sums `gross`, `commission`, `net`, and `itemCount` across the returned batches. `account` is the stored payout account (`bankCode`, `bankName`, `accountNumber`, `holderName`, `updatedAt`) or `null`, `requests` lists the caller's withdrawal requests newest first, and `pendingRequestCount` appears when a request is awaiting review. Any authenticated user may call it; a non-payee gets empty lists and zero totals.

**Request:**
```json
{ "limit": 50 }
```

### `POST /payouts/statement` **(Auth)**

Monthly provider statement. Defaults to the current month. Returns `from`,
`to`, `totals` (`gross`, `commission`, `refunded`, `net`, `cashCollected`,
`payoutsNet`, `commissionDeducted`, `batches`) and itemized `lines`
(paymentId, ticketId, method, status, amount, commission, payout, refund,
payoutRef, createdAt).

**Request:** `{ "from": "2026-10-01T00:00:00.000Z", "to": "2026-10-31T23:59:59.999Z" }`

### `POST /payouts/banks` **(Auth)**

The supported Vietnamese bank list for the payout-account picker: `[{ "code": "VCB", "name": "Vietcombank", "bin": "970436" }]`.

**Request:** `{}`

### `POST /payouts/account` · `PUT /payouts/account` **(Auth)**

Read or replace the caller's payout account. `PUT` validates the bank against the supported list (`400 "Unknown bank"`), requires a 6–19 digit account number, and normalizes the holder name to uppercase (`400` on invalid input). Response: `{ "bankCode", "bankName", "accountNumber", "holderName", "updatedAt" }`.

**Request:**
```json
{ "bankCode": "VCB", "accountNumber": "0123456789", "holderName": "NGUYEN VAN A" }
```

### `POST /payouts/request` **(Auth)**

File a withdrawal request against the caller's available balance (`pending.net - pending.commissionOwed`). Requires a saved payout account and no other pending request (`400` otherwise). The request snapshots the bank details at filing time. Response is the created request with `id`, `amount`, `status: "PENDING"`, bank snapshot, and `requestedAt`.

**Request:**
```json
{ "amount": 500000, "note": "Week 42" }
```

### `POST /bills/all` **(Auth)**

The caller's rider bills, newest first (default 20, max 50). **One ticket is one bill**: `billId = ticketId`, and linked TOW/repair/return-TOW tickets appear as separate rows. Each row returns `billId`, `ticketId`, `ticketType`, `total`, `paid`, `due`, `status` (`UNPAID`/`PARTIAL`/`PAID`/`VOID`), `viewer` (`RIDER`), `canPay`, and a single-item `items` array. An item carries `kind` (`TOW_FARE`/`REPAIR`), `serviceType` (`TOW`/`REPAIR`/`SOS`), `ticketId`, `amount`, `waitingFee`, `distanceKm`, `baseFee`, `perKmFee`, `includedKm`, `billableKm`, `ceiling`, `night`, `nightMultiplier`, `vehicleClass`, `pickup` (`{lat,lng}`), `destination` (`{lat,lng,shopId?,name?,label?}`), `warrantyUntil`, `breakdown`, service/extra/invoice lines, `rider`, `provider`, `vehicleLabel`, `vehiclePlate`, `ratingTargetId`, item `status`, payee, and the latest payment snapshot when present (`method`, `status`, `commissionRate`, `commissionAmount`, `payoutAmount`, `payoutRef`, `payoutAt`, `payoutStatus`, `canConfirmCash`, `disputeId`, `disputedAt`, `disputeHold`, `disputeResolvedAt`, `createdAt`, `confirmedAt`). Each item also returns a `dispute` summary when one exists (`id`, `status`, `type`, `reasonCode`, `outcome`, `resolution`, `createdAt`, `resolvedAt`) and a `disputes` history array for the ticket. `canPay` is false for riders while the ticket's `disputeHold` is active. For TOW items the fare is `baseFee + max(0, distanceKm − includedKm) × perKmFee`, multiplied by `nightMultiplier` when `night` is true, capped at `ceiling`; `billableKm` is the charged distance and `distanceKm` is the actual route distance, not the 15% route cap. Each `breakdown` row carries `{code, label, amount, detail}`; TOW codes are `BASE`, `DISTANCE`, `NIGHT`, `WAITING`, `PRIOR_TOW`, `CEILING`/`ROUNDING`; SOS uses `CALLOUT`, `TRAVEL`, `REPAIR`, `PRIOR_VISIT`. Row amounts are additive to `amount`, with a negative `CEILING` row when the cap limits the fare. `due` counts the unpaid or pending item; settled, refunded, and void items are excluded. Warranty rework tickets are free and return an empty `VOID` bill.

**Request:**
```json
{ "limit": 20 }
```

### `POST /bills/payee` **(Auth, payee)**

The caller's payee bills, newest first (default 20, max 50), derived from the shops and tow providers they operate plus tickets assigned to them. One row per ticket; the item is included only when the caller is that ticket's payee. Each bill uses the same shape as `/bills/all` with `viewer: "PAYEE"` and `canPay: false`. Unpaid items, pending cash, commission, net payout, and payout state are included. A rider with no provider or assignment gets `[]`.

**Request:**
```json
{ "limit": 20 }
```

### `POST /bills/invoice` **(Auth, participant)**

Body `{ticketId}`. Generates (or returns) the PDF invoice for a **fully paid**
bill. One invoice is stored per ticket, numbered per provider/year
(`INV-YYYY-000123`), with the provider tax code, rider, service lines, total,
deposit credit, and paid amount. Returns `{invoiceId, number, url, expiresAt,
status}` with a Firebase Storage download-token URL
(`/o/<encoded-path>?alt=media&token=…`). The token is stored in the invoice
document as `downloadToken` and in the PDF object's
`firebaseStorageDownloadTokens` metadata; the URL needs no IAM signing and no
public bucket access. `expiresAt` remains a client refresh hint, not a URL
expiry. Reading an existing invoice repairs missing object metadata from the
stored token. This is an internal receipt, not a tax-authority e-invoice.

### `POST /bills/one` **(Auth, participant)**

One bill by `billId` or `ticketId` (they are the same value). Visible to the ticket's rider, its payee, an operator on its provider/destination, and admins (`403` otherwise). Same shape as the list rows, with `viewer` set to `RIDER`, `PAYEE`, `OPERATOR`, or `ADMIN` and `canPay` true only for the rider. Pass `scope: "payee"` to return the payee's payout details; the caller must be that payee (`403` otherwise).

**Request:**
```json
{ "ticketId": "walk1", "scope": "payee" }
```

---

## Disputes

Disputes carry `accusedKind` (`TOWER`/`SHOP`/`RIDER`) and a `reasonCode` validated against the codes in `functions/constants/disputes.ts`. Mid-tow tower cancellations (`TOWER_CANCEL_MID`) and destination declines (`SHOP_DECLINE_DROPOFF`) auto-file system disputes; breakdown cancellations are excluded. The rider is stored as `filedBy` (beneficiary) but `filedByRole: "SYSTEM"` marks the creator, while manual filings use `filedByRole` `RIDER`/`PROVIDER`/`ADMIN`. Structured cancel/decline reasons are preserved (`TOWER_CANCEL_UNREACHABLE`, `SHOP_FULL`, `SHOP_PART_DELAY`, …). A manual rider service/fare dispute at SOS `ARRIVED`/`READY` or WALK_IN/MECHANIC `READY` puts the ticket on `disputeHold`, blocking resolve/payment/provider actions until an admin resolves it. Mobile clients may send a money-only `reason` alias (`OVERCHARGE`, `FIX_NOT_DONE`, `POOR_QUALITY`, `UNFIXABLE_DISAGREE`, `RIDER_REFUSED_PAYMENT`, `OTHER`) instead of `accusedKind`/`type`/`reasonCode`; behavior aliases are rejected with `400 Behavior issues are handled as reports`. Full model in [`DISPUTES.md`](../domains/DISPUTES.md).

### `POST /disputes` **(Auth, participant)**

File a money dispute on own ticket. The caller must be the rider, the ticket's operator/assignee, or an admin (`403` otherwise). Disputes are money-only: `FARE_DISPUTE`, `SERVICE_QUALITY`, `UNFIXABLE_DISAGREEMENT`, `RIDER_PAYMENT`. Conduct issues (no-show, late, cancel, safety, rider conduct) are rejected with `400 Behavior issues are handled as reports` and filed through `/reports` instead. Rider `FARE_DISPUTE` filings require a received payment on the ticket (`HELD`/`CONFIRMED`/`PARTIAL`/`DISPUTED`), otherwise `400 Pay the fare before disputing it`. Filing marks received payments with `disputeId`/`disputedAt`/`disputeHold` (payment status is unchanged); resolving or dismissing clears the hold flag and stamps `disputeResolvedAt`. Anti-abuse guards (system/admin filings exempt): only one open dispute per ticket, at most 3 disputes per ticket lifetime, a 24-hour cooldown after a resolved/dismissed dispute on the same ticket, at most 2 open disputes per filer, and at least one evidence photo for `FARE_DISPUTE`/`SERVICE_QUALITY`. Each filing increments the filer's `disputeCount` and stamps `lastDisputeAt`.

**Request:**
```json
{ "ticketId": "tick1", "accusedKind": "SHOP", "accusedId": "shop1", "type": "SHOP_DECLINE_DROPOFF", "reasonCode": "SHOP_FULL", "note": "Opened then refused the drop-off", "photoUrls": [] }
```

**Response `201`:**
```json
{ "statusCode": 201, "status": "SUCCESS", "message": "Dispute filed", "data": { "id": "dsp1", "...": "..." } }
```

### `POST /disputes/one` **(Auth, participant)**

One dispute by id, visible to the filer, the accused party, and admins.

**Request:**
```json
{ "disputeId": "dsp1" }
```

### `POST /disputes/all` **(Admin)**

Dispute queue, newest first, with optional `status` / `limit`. Each row includes a `context` object joining the linked ticket (type, status, symptom, quote/final/waiting amounts, payment status, photos), rider profile (name, email, rating, trust), provider profile (name, kind, status, rating, suspension, operator uid), a `payments` summary (amount, method, status, refund amount, dispute hold), a `history` array of every dispute on the same ticket (id, status, type, reasonCode, outcome, createdAt, resolvedAt), and the `filer` role (`RIDER`, `PROVIDER`, `ADMIN`) so an admin can review both sides and the money state without leaving the queue.

**Request:**
```json
{ "status": "OPEN", "limit": 50 }
```

### `POST /disputes/dismiss` **(Admin)**

Close a dispute without a ruling. The optional `resolution` note is stored for the audit trail; the ticket's dispute hold is released and any open-dispute marker is cleared. No charges or refunds change.

**Request:** `{ "disputeId": "dsp1", "resolution": "Withdrawn by rider" }`

### `POST /disputes/resolve` **(Admin)**

Resolve a dispute as `RESOLVED` with a free-text `resolution`, an optional `outcome` (`SHOP`, `RIDER`, `PARTIAL`), an optional `adjustedAmount` for partial outcomes, and optional `refundAdjust` / `payoutAdjust` amounts. `RIDER` is a full refund: zeroes the ticket's charge fields, closes SOS `ARRIVED` as `UNFIXABLE`, and refunds any existing payment. `PARTIAL` applies `adjustedAmount` and refunds the difference.

**Request:**
```json
{ "disputeId": "dsp1", "resolution": "UPHELD", "outcome": "RIDER", "refundAdjust": 50000, "payoutAdjust": 0 }
```

---

## Admin

BE-only endpoints with no FE surface yet. `platform_config/global` fields (`commissionRate` per ticket type, tow fees/multipliers, `nightWindow`, `waitingRatePer15Min`, `waitingGraceMin` 10, `waitingCapMin` 60, `detourTolerancePct` 15, `paymentMethodsEnabled`, `refundPolicy`) tune billing and rails without a deploy.

### `POST /admin/config` · `PUT /admin/config` **(Admin, BE-only)**

Read (`POST`) / patch (`PUT`) `platform_config/global`; updates write only provided fields.

**Request:**
```json
{
  "waitingCapMin": 60,
  "paymentMethodsEnabled": ["CASH", "SEPAY"],
  "providerPricing": {
    "TOW": {"baseMin": 100000, "baseMax": 300000, "perKmMin": 8000, "perKmMax": 15000},
    "MOBILE_SHOP": {"callOutMin": 0, "callOutMax": 100000, "travelPerKmMin": 3000, "travelPerKmMax": 10000}
  }
}
```

`providerPricing` is validated as ranges (`min ≤ max`, non-negative) and is read live by provider create/update.

### `POST /admin/payouts` **(Admin, BE-only, legacy)**

Mark one `HELD` / `CONFIRMED` / `PARTIAL` charge as paid out, stamping `payoutRef`, `payoutAt`, and `payoutBy`. Kept for compatibility; the batch flow below is the current operator path.

**Request:**
```json
{ "paymentId": "pay1" }
```

### `POST /admin/payouts/pending` **(Admin, BE-only)**

Settleable online charges grouped by payee (`HELD`/`CONFIRMED`/`PARTIAL`, never `CASH`, no `payoutAt` and no `payoutBatchId`). Each group has `payeeId`, `payeeName`, `account` (bank snapshot or `null`), `gross`, `commission`, `refunded`, `net`, `itemCount`, `paymentIds`, and `ticketIds`, highest net first. Payees with only cash commission owed are included with `itemCount: 0`, `net: 0`, and a positive `commissionOwed`. Pass `payeeId` to narrow to one payee; `limit` defaults/caps at 100.

**Request:**
```json
{ "payeeId": "payee1", "limit": 100 }
```

### `POST /admin/payouts/batch` **(Admin, BE-only)**

Settle one payee's online charges in a single batch. `paymentIds` is optional; when omitted every settleable online charge for the payee is included. Every listed charge must belong to `payeeId`, must not be `CASH`, and must still be settleable (`400` "Payment belongs to another payee" / "Cash payments are not paid out; only the commission is owed" / "Payment is not settleable"). `payoutRef` is optional (server generates `PO…`); `note` and `proofUrl` (uploaded transfer-confirmation image path) are optional. The batch is terminal `status: "PAID"`, snapshots `payeeAccount`, and stores `proofUrl`; each charge is stamped with `payoutRef`, `payoutAt`, `payoutBy`, and `payoutBatchId`. Response: `{ "batch": {...}, "settled": 3 }`.

**Request:**
```json
{ "payeeId": "payee1", "paymentIds": ["pay1", "pay2"], "payoutRef": "PO-2026-001", "note": "Week 42", "proofUrl": "payouts/proof/1730000000000-0.jpg" }
```

### `POST /admin/payouts/batches` **(Admin, BE-only)**

Settled batches newest first, all payees or filtered by `payeeId`; `limit` defaults 50 and caps at 100.

**Request:**
```json
{ "payeeId": "payee1", "limit": 50 }
```

### `POST /admin/payouts/requests` **(Admin)**

Provider withdrawal requests, newest first. `status` filters `PENDING`/`PAID`/`REJECTED`/`CANCELLED`; `limit` defaults/caps at 100. Each row carries the bank snapshot, decision fields, and the transfer `proofUrl` when approved.

**Request:**
```json
{ "status": "PENDING", "limit": 50 }
```

### `POST /admin/payouts/requests/decide` **(Admin)**

Approve or reject a pending withdrawal request. Approval settles every settleable charge for that payee in one batch (deducting outstanding cash commission), stores the upload path from `proofUrl` on the request and batch, stamps the request `PAID` with `payoutBatchId`, and returns `{ request, batch, commissionDeducted }`. Rejection records `decisionNote` and returns `{ request, batch: null, commissionDeducted: 0 }`.

**Request:**
```json
{ "requestId": "req1", "approve": true, "note": "Paid via bank transfer", "proofUrl": "payouts/proof/1730000000000-0.jpg" }
```

### `POST /admin/payouts/commission` **(Admin)**

Mark every outstanding cash-commission entry for a payee as settled after an off-platform transfer. Returns `{ "settled": 150000 }`.

**Request:**
```json
{ "payeeId": "payee1" }
```

### `POST /admin/dashboard` **(Admin)**

Aggregate marketplace snapshot over a date range. Pass `days` (1–365) for a trailing window, or `startDate`/`endDate` (`YYYY-MM-DD`) for an explicit range; omitted dates default to the last 30 days and any range is capped at 365 days. `startDate`/`endDate`/`from`/`to` echo the resolved window, and `generatedAt` stamps freshness. `comparison` returns the immediately preceding window plus `current`, `previous`, and percentage `change` for gross, commission, net, tickets, completed jobs, bookings and completed bookings. The snapshot contains `users` (total/active/admins), `providers` (total/suspended, `byKind` with status counts, rating average/count), `tickets` (total/active/matched/matchRate/avgAcceptMinutes, `byType`, `byStatus`), `bookings` (total/active/completed/cancelled/declined/noShow, `byStatus`, `byService`), `services` (total, `byType`, `byCategory`, ranked `services`, and `topService`), `money` (gross/commission/refunded/net, payouts net and deducted commission, `commissionOwed`, `payeesOwingCommission`, `byMethod`, `byStatus`), and `flags` (total/recent7d/`byStatus`). `series` adds daily revenue/SLA/ticket/booking/user/provider/case buckets, payment/ticket/case/flag breakdowns, and `topProviders`.

**Request:**
```json
{ "startDate": "2026-10-01", "endDate": "2026-10-31" }
```

### `POST /admin/dashboard/day` **(Admin)**

Daily drill-down behind the dashboard date charts. Pass `date` (`YYYY-MM-DD`). Returns `totals` (tickets, completed, bookings, gross, commission) plus compact `tickets`, `bookings`, and `payments` arrays for that UTC day. Ticket rows include type, status, rider/provider names, amount and payment status; bookings include scheduled time, services and deposit; payments include amount, commission, method and status. Invalid dates are `400`.

**Request:**
```json
{ "date": "2026-11-18" }
```

### `POST /admin/tickets` **(Admin)**

List recent dispatch tickets with rider/provider names, ticket/payment status, amount, and `statusHistory`. Optional `status` and `limit` (1–500, default 200).

### `POST /admin/search` **(Admin)**

**Request:** `{ "query": "email, name, plate, ticket, payment or user id" }`

Returns grouped matches for users, providers, tickets, and payments. Used by the admin global search. Tickets and payments link to the bill; entity details are shown inline.

### `POST /admin/providers/stats` **(Admin)**

Per-provider drill-down: provider summary (kind/status/suspended/accepting/rating/services), `completedJobs`, `recentResolved`, and payout totals (`batches`, `gross`, `net`, `commissionOwed`) for the operator.

**Request:**
```json
{ "providerId": "provider1" }
```

### `POST /admin/refunds` **(Admin)**

Refund queue, newest first. With no `status`, returns open requests
(`REQUESTED`/`APPROVED`/`SENT`); pass a status to list that bucket. Rows carry
the payment/ticket ids, amount, reason, rider bank snapshot and transfer ref.

**Request:**
```json
{ "status": "REQUESTED", "limit": 50 }
```

### `POST /admin/refunds/decide` **(Admin)**

Approve or reject a `REQUESTED` refund (`APPROVED`/`REJECTED`).

**Request:**
```json
{ "refundId": "rf1", "approve": true, "note": "Approved" }
```

### `POST /admin/refunds/send` **(Admin)**

Mark an approved refund as sent after the manual bank transfer, recording
`transferRef`.

**Request:**
```json
{ "refundId": "rf1", "transferRef": "FT26069ABC" }
```

### `POST /admin/refunds/confirm` **(Admin)**

The money has arrived: applies the refund to the payment (cumulative
`REFUNDED`/`PARTIAL`), reverses the matching cash-commission ledger share, and
closes the request `CONFIRMED`.

**Request:**
```json
{ "refundId": "rf1", "transferRef": "FT26069ABC" }
```

### `POST /admin/refunds/fail` **(Admin)**

Mark an approved/sent refund failed (bank rejection), freeing the payment for a
new request. Record `reason`.

**Request:**
```json
{ "refundId": "rf1", "reason": "Bank rejected" }
```

### `POST /admin/warranty/claims` **(Admin)**

Warranty queue. `status` filters (`OPEN`/`ACCEPTED`/`REBOOKED`/`COMPLETED`/
`DECLINED`/`DISPUTED`/`RESOLVED`/`REJECTED`); default lists all newest first.

### `POST /admin/warranty/resolve` **(Admin)**

Resolve an open/declined/disputed claim, or a rebooked claim whose linked
rework ticket is missing or terminal. `outcome: SHOP` clears it with the
provider; `RIDER`/`PARTIAL` files a refund request for the line amount (or
`refundAmount`) against the received payment.

**Request:** `{ "claimId": "wc1", "outcome": "PARTIAL", "refundAmount": 50000 }`

### `POST /admin/ops` **(Admin)**

Operational health snapshot: stuck pending payments (older than 30 min,
count + amount), refund queue counts (`requested`/`approved`/`sent`/`failed`,
open amount), expired-but-unswept quotes, pending walk-ins, and total
outstanding commission.

**Request:** `{}`

### `POST /admin/audit` **(Admin)**

Admin audit trail, newest first (default 100, max 200). Rows carry
`adminUid`, `actorName`, `actorEmail`, `action`, `category`, `targetType`,
`targetId`, `targetLabel`, `before`, `after`, `note`, `requestId`, `meta`,
and `createdAt`. `before`/`after` capture changed fields; `note` carries the
admin reason when supplied.

Actions cover case decisions, provider review/suspension/restoration,
refunds, payouts and commission, config, user role/status/trust, standing
reset/restriction clearing, warranty, support, and flag moderation.

**Request:** `{ "limit": 100, "before": "2026-11-01T00:00:00.000Z", "from": "2026-10-01T00:00:00.000Z", "to": "2026-10-31T23:59:59.999Z" }`

`before` is the `createdAt` cursor for the next page; `from`/`to` are
inclusive ISO bounds.

### `POST /admin/payments/audit` **(Admin, BE-only)**

Compare the latest payment per ticket with the ticket's denormalized `paymentStatus`. Returns `scanned`, `tickets`, `missingTickets`, and `drift: [{ticketId, paymentId, expected, actual}]`; `actual: null` means the ticket has no payment status. `limit` defaults/caps at 100 charges.

**Request:**
```json
{ "limit": 100 }
```

### `POST /admin/reports/revenue` **(Admin, BE-only)**

Revenue over paid charges (`HELD`/`CONFIRMED`/`PARTIAL`/`REFUNDED`) in the inclusive `[from, to]` window. Defaults to the last 30 days; date-only `to` includes the whole UTC day. Returns `{from, to, currency: "VND", gross, refunds, commission, net, count, byMethod, byDay}`. `commission` is prorated to the refund-adjusted remainder; `net = gross - refunds - commission`. Send `format: "csv"` for a `text/csv` download with a per-day breakdown and `TOTAL` row.

**Request:**
```json
{ "from": "2026-10-01", "to": "2026-10-31", "format": "json" }
```

### `POST /admin/reports/payees` **(Admin, BE-only)**

Per-payee revenue plus payout totals for the same range. `rows` are sorted by `net` descending and carry `payeeId`, `payeeName`, `gross`, `refunds`, `commission`, `net`, `count`, `paid` (sum of batch `net` in range), and `pending` (unpayout-stamped paid charges). `format: "csv"` returns one row per payee.

**Request:**
```json
{ "from": "2026-10-01", "to": "2026-10-31", "format": "csv" }
```

---

## Error Responses

All endpoints return errors in this format:

```json
{
  "statusCode": 400,
  "status": "ERROR",
  "message": "Human-readable error description"
}
```

Validation failures include an `errors` array:

```json
{
  "statusCode": 400,
  "status": "ERROR",
  "message": "Validation failed",
  "errors": ["\"tier\" must be one of [TIER1, TIER2, TIER3]"]
}
```

| Status Code | Meaning |
|-------------|---------|
| `400` | Validation error / business-rule violation (e.g. self role change, invalid dispatch status, unflag of a locked flag) |
| `401` | Missing or invalid ID token |
| `403` | Inactive user / insufficient permissions (e.g. unflag by a non-reporter) |
| `404` | Resource not found (user, segment, flag, landmark match n/a, ticket, route) |
| `409` | Route blocked by active road hazards (`POST /routes`; blocking zones in `errors`), endpoint inside a hazard zone (`POST /routes`; `errors.control` + `errors.zone`), flag covering an own saved destination/place (`POST /flags`), or impassable for the vehicle width (`POST /routes` with `width`; narrow segments in `errors`) |
| `500` | Internal server error (e.g. Auth create failure, Valhalla outage) |

---

### `POST /dispatch/mobile-shop/tow-offer` **(Auth, mobile shop)**

The assigned mobile shop offers a tow for an unfixable SOS vehicle. If the operator has an `ACTIVE`, non-suspended, accepting TOW with the same `vehicleProfileId` and plate, the offer is `DIRECT` and that tower is assigned on acceptance. Otherwise the offer is `NETWORK`: no tower is assigned, and acceptance creates a pending TOW broadcast to nearby towers. Either mode expires after 15 minutes. Optional `destinationShopId` targets the mobile shop's own repair shop; it must be `ACTIVE`, non-suspended, and accepting drop-offs. The offer stamps `originPoint` and, when a shop was preselected, a `destinationSnapshot` (`id`, `name`, `lat`, `lng`, `label`) so clients can show a pickup/drop-off confirmation. Without a preset shop, the rider chooses the destination at acceptance.

### `POST /dispatch/mobile-shop/tow-offer/respond` **(Auth, rider)**

The rider accepts or declines a mobile-shop tow offer. Clients must show the pickup and drop-off and require explicit confirmation even when `destinationShopId` was preset; destination changes are sent as `destinationShopId` or `destinationPoint`. Accepting a `DIRECT` offer creates a linked TOW ticket addressed to the same-vehicle TOW and accepts it directly. Accepting a `NETWORK` offer creates a linked pending TOW with `sourceTicketId`, no `providerId`, and `addressedTow: false`, then broadcasts it to nearby towers without auto-accepting one. Both copy the rider's note and photos and capture `destinationShopId` or `destinationPoint` when no shop was offered. Declining or expiry marks the offer declined/expired and creates a linked continuation SOS (attempt 1 automatic; attempt 3+ requires `POST /dispatch/sos/continue`).

### `POST /dispatch/sos/continue` **(Auth, rider / assigned mobile shop / admin)**

Create a linked continuation SOS after an unfixable visit. The previous mobile shop is excluded, the rider's note and photos are copied, and any call-out remains payable unless it was waived. Attempt 3 onward is created only after explicit confirmation. The assigned mobile shop uses this as its “release to another shop” action.

### `POST /dispatch/walk-in/return-tow` **(Auth, rider)**

The rider accepts or declines the return-tow offer created when a WALK_IN reaches READY or UNFIXABLE. The offer carries an `originSnapshot` (`id`, `name`, `lat`, `lng`) for the shop pickup, and the rider supersedes it with an explicit drop-off confirmation. Accepting creates a linked TOW with `towKind: "RETURN"` from the shop to the rider's current location, using the supplied `destinationPoint` label when present. A CASH repair charge must be `CONFIRMED` first (`400` otherwise). Tickets that predate the offer are answered lazily: when `returnTowOffer` is missing, the endpoint records the pending offer from the rider's answer instead of refusing. Cancelling the return tow before tower arrival reopens the parent offer.

### `POST /chat/open` **(Auth)**

Open or create the chat room for a `TICKET` or `HAZARD` reference. Ticket rooms include only the rider and assigned provider, never expire, and remain readable after the ticket closes. Optional `version` opens an archived ticket room read-only for a former participant; omitting it uses the ticket's current `chatVersion`. Hazard rooms are open to authenticated users and expire with the hazard.

### `POST /chat/messages` **(Auth)**

List the latest messages in an authorized chat room. Terminal ticket rooms return history read-only. Archived rooms require the room's `version` and remain readable to their participants.

### `POST /admin/chat/messages` **(Auth, admin)**

Read-only TICKET room transcript for dispute and support review. Admins are not participants, so this endpoint skips the participant check that `/chat/messages` applies.

**Request:** `{ "ticketId": "t1" }`
**Response `200`:** `{ "statusCode": 200, "status": "SUCCESS", "data": { "messages": [ ... ] } }`

### `POST /chat/send` **(Auth)**

Send text and/or up to three photo paths to an authorized chat room. Terminal ticket rooms reject writes with “This ticket is closed” but keep history readable; archived rooms reject writes with “This chat is archived”. System events are still written by the server. Hazard rooms close at the hazard TTL.

### `POST /providers/revoke` **(Auth, operator)**

Remove a provider licence. The operator or an admin only. Rejected while the provider has an active job, pending walk-ins, or active drop-offs. Revocation keeps the provider document for audit, sets it to `DENIED`, clears `accepting`, unlinks the vehicle profile, and removes the live location.

### `POST /vehicleProfiles/remove` **(Auth + `RIDER`)**

Remove a vehicle profile from the account. If the vehicle is linked to provider licences, the request is rejected while any linked provider has an active job, pending walk-ins, or active drop-offs; otherwise every linked licence is revoked and the vehicle plus ride configurations are deleted. The active vehicle is cleared when it points at the removed profile.
