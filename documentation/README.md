# Documentation

Start with the architecture and infrastructure overview, then use the section
that matches the task.

## Architecture

- [Architecture](./architecture/ARCHITECTURE.md) — layers, collections, indexes and design decisions
- [Infrastructure](./architecture/INFRASTRUCTURE.md) — GCP services, environment and radio resources

## API

- [API Reference](./api/API.md) — endpoints, payloads and responses
- [Request Schema](./api/SCHEMA.md) — validation rules per endpoint
- [Status Codes](./api/STATUS.md) — numeric statuses and the statuses collection

## Backend

- [Pipelines](./backend/PIPELINES.md) — hazard push, dispatch, payments, routing and radio ingestion
- [Caching](./backend/CACHE.md) — LRU namespaces, Firestore route cache and invalidation

## Routing

- [Routing overview](./routing/README.md) — engine, control plane, monitoring and deployment
- [Routing engine](./routing/ENGINE.md) — Valhalla behavior, limits and costs
- [Control plane](./routing/CONTROL_PLANE.md) — engine/node registry, commands and teardown
- [Routing monitoring](./routing/MONITORING.md) — routetop, health probes and history
- [Routing deployment](./routing/DEPLOY.md) — provisioning and registration

## Maps

- [Watch map tiles](./maps/WATCH_TILES.md) — weekly tile build, Pi sync, shared routing ingress/auth, API proxy and cleanup

## Domains

- [Payments & Pricing](./domains/PAYMENTS.md) — bills, charges, SePay, cash and settlement
- [Trust & Standing](./domains/TRUST.md) — hazard trust, standing, ratings and points
- [Cases & Appeals](./domains/APPEALS.md) — cases queue and appeal intake
- [Disputes](./domains/DISPUTES.md) — filing, hold, resolution and reputation effects

## Operations

- [Deploy](./operations/DEPLOY.md) — provisioning, release and radio cloud resources
- [Testing](./operations/TESTING.md) — Jest, emulator and integration harness
- [12V PWM Fan Control](./operations/FAN.md) — Pi GPIO/BC547 wiring, Docker service and curves

## Radio

- [Radio Setup](./radio/RADIO.md) — sources, capture, ASR, Coral, Pi and TUI
- [ASR Benchmarks](./radio/ASR_BENCHMARKS.md) — Vietnamese model comparison and tier selection
- [Radio Monitoring](./radio/MONITORING.md) — health, coverage, audit and alerts
- [SQLite Gazetteer](./radio/SQLITE_GAZETTEER.md) — SpatiaLite-only schema, two-system architecture, clues, resolver, limitations, deployment and cleanup/teardown
- [YAMNet Music Filter Audit](./radio/YAMNET_AUDIT.md) — speech-safety and skip-rate audit
- [Radio Webhooks](./radio/WEBHOOKS.md) — alert payload, delivery and receivers

## Assets

- [Diagrams](./diagrams/) — architecture and flow assets
