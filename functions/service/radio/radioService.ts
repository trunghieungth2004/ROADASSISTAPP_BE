import {createHash} from "crypto";
import * as flagRepository from "../../repository/flagRepository";
import {STATUS_FLAGS} from "../../constants/status";
import {haversineMeters} from "../../utils/geo";
import * as cacheManager from "../../utils/cacheManager";
import {effectiveRadiusMeters} from "../closureService";
import {insideHcmc} from "./hcmcBoundary";
import {
  isGenericRadioLocation,
  outsideRegionCue,
  quarantineReason,
} from "./radioIncidentRules";
import {enqueueHazardPush} from "../taskQueueService";

const NS = "flag";
const TTL_MS: Record<string, number> = {
  ACCIDENT: 60 * 60 * 1000,
  FLOOD: 6 * 60 * 60 * 1000,
  OBSTRUCTION: 3 * 60 * 60 * 1000,
  CONGESTION: 20 * 60 * 1000,
};
const CONGESTION_TTL_MS: Record<string, number> = {
  LOW: 10 * 60 * 1000,
  MEDIUM: 20 * 60 * 1000,
  HIGH: 30 * 60 * 1000,
};
const CONGESTION_RADIUS_METERS: Record<string, number> = {
  LOW: 75,
  MEDIUM: 150,
  HIGH: 250,
};
const DEDUPE_MS: Record<string, number> = {
  ACCIDENT: 45 * 60 * 1000,
  FLOOD: 6 * 60 * 60 * 1000,
  OBSTRUCTION: 90 * 60 * 1000,
  CONGESTION: 20 * 60 * 1000,
};
const DEDUPE_METERS: Record<string, number> = {
  ACCIDENT: 300,
  FLOOD: 500,
  OBSTRUCTION: 300,
  CONGESTION: 300,
};
const REPEAT_MS: Record<string, number> = {
  ACCIDENT: 3 * 60 * 60 * 1000,
  FLOOD: 6 * 60 * 60 * 1000,
  OBSTRUCTION: 3 * 60 * 60 * 1000,
  CONGESTION: 60 * 60 * 1000,
};
const TYPE_PRIORITY: Record<string, number> = {
  CONGESTION: 1,
  OBSTRUCTION: 2,
  ACCIDENT: 3,
  FLOOD: 3,
};
const CORRIDOR_METERS = 1500;
const CLEAR_CONFLICT_MS = 10 * 60 * 1000;
const RATE_MS = 60 * 60 * 1000;
const ACTIVE_STATUSES = new Set<string>([
  STATUS_FLAGS.SUGGESTED,
  STATUS_FLAGS.CONFIRMED,
  STATUS_FLAGS.LOCKED,
]);

type RadioSource = {
  station?: string;
  frequency?: string;
  heardAt?: string;
  segment?: string;
};

type RadioIncident = {
  type: string;
  lat: number;
  lng: number;
  confidence: number;
  cleared?: boolean;
  severity?: string;
  quote?: string;
  matchedLabel?: string | null;
  kind?: string | null;
  locationPrecision?: string | null;
  entityId?: string | null;
  componentId?: string | null;
  trafficRelevant?: boolean;
  resolverVersion?: number;
  matchMethod?: string;
  matchScore?: number;
  matchMargin?: number;
  collisionCount?: number;
  radiusMeters?: number;
};

const minConfidence = (): number => {
  const value = Number(process.env.RADIO_MIN_CONFIDENCE ?? 0.9);
  return Number.isFinite(value) ? value : 0.9;
};

const maxHazardsPerHour = (): number => {
  const value = Number(process.env.RADIO_MAX_PER_HOUR ?? 10);
  return Number.isFinite(value) ? value : 10;
};

const maxCongestionPerHour = (): number => {
  const value = Number(process.env.RADIO_MAX_CONGESTION_PER_HOUR ?? 20);
  return Number.isFinite(value) ? value : 20;
};

const normalise = (value: string): string =>
  value
    .toLowerCase()
    .replace(/đ/g, "d")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();

const sourceNote = (
  source: RadioSource,
  incident: RadioIncident,
): string => {
  const parts = [
    source.station ?? "Radio",
    source.frequency ?? "",
    source.heardAt ?? "",
    incident.quote ?? "",
  ].filter((part) => part !== "");
  return parts.join(" · ").slice(0, 500);
};

const inHcmc = (lat: number, lng: number): boolean =>
  insideHcmc(lat, lng);

const isActive = (flag: flagRepository.FlagRecord): boolean =>
  ACTIVE_STATUSES.has(String(flag.status));

const isUserSuggested = (flag: flagRepository.FlagRecord): boolean =>
  String(flag.status) === STATUS_FLAGS.SUGGESTED &&
  flag.source !== "RADIO";

const promotionFor = (
  flag: flagRepository.FlagRecord,
  type: string,
  severity: string,
): string | undefined => {
  if (!isUserSuggested(flag)) return undefined;
  if (type !== "CONGESTION" || severity === "HIGH") {
    return STATUS_FLAGS.CONFIRMED;
  }
  return undefined;
};

const isHazard = (type: string): boolean =>
  type === "ACCIDENT" || type === "FLOOD" || type === "OBSTRUCTION";

const isRoadHazard = (type: string): boolean =>
  type === "ACCIDENT" || type === "OBSTRUCTION";

const withinMeters = (
  first: {lat: number; lng: number},
  second: {lat: number; lng: number},
  radius: number,
): boolean =>
  haversineMeters(first.lat, first.lng, second.lat, second.lng) <= radius;

const parseTime = (value: unknown): number => {
  if (typeof value !== "string") return 0;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? 0 : parsed;
};

const publishableIncident = (
  type: string,
  incident: RadioIncident,
): boolean => (
  Object.prototype.hasOwnProperty.call(TTL_MS, type) &&
  Number.isFinite(incident.lat) &&
  Number.isFinite(incident.lng) &&
  inHcmc(incident.lat, incident.lng) &&
  incident.confidence >= minConfidence() &&
  quarantineReason(incident) === null &&
  !isGenericRadioLocation(
    incident.matchedLabel,
    incident.kind,
    incident.locationPrecision,
  ) &&
  outsideRegionCue(incident.quote) === null
);

const severityOf = (incident: RadioIncident): string => {
  const value = String(incident.severity ?? "").toUpperCase();
  return Object.prototype.hasOwnProperty.call(CONGESTION_TTL_MS, value) ?
    value :
    "MEDIUM";
};

const ttlFor = (type: string, severity: string): number =>
  type === "CONGESTION" ?
    CONGESTION_TTL_MS[severity] :
    TTL_MS[type];

const radiusFor = (
  type: string,
  severity: string,
  requested?: number,
): number =>
  type === "CONGESTION" ?
    CONGESTION_RADIUS_METERS[severity] :
    effectiveRadiusMeters(type, requested);

const dedupeWindow = (type: string): number => DEDUPE_MS[type] ?? 0;

const dedupeRadius = (type: string): number => DEDUPE_METERS[type] ?? 0;

const lastSeen = (flag: flagRepository.FlagRecord): number =>
  Math.max(
    parseTime(flag.lastSeenAt),
    parseTime(flag.createdAt),
  );

const mentionsOf = (
  flag: flagRepository.FlagRecord,
): Array<Record<string, unknown>> => {
  const detail = flag.sourceDetail;
  if (typeof detail !== "object" || detail === null) return [];
  const mentions = (detail as Record<string, unknown>).mentions;
  if (!Array.isArray(mentions)) return [];
  return mentions.filter(
    (item): item is Record<string, unknown> =>
      typeof item === "object" && item !== null,
  );
};

const flagIdentity = (
  flag: flagRepository.FlagRecord,
): {entityId: string; componentId: string} => {
  const detail = flag.sourceDetail;
  let entityId = "";
  let componentId = "";
  if (typeof detail === "object" && detail !== null) {
    const value = detail as Record<string, unknown>;
    entityId = String(value.entityId ?? "").trim();
    componentId = String(value.componentId ?? "").trim();
  }
  if (!entityId || !componentId) {
    for (const mention of mentionsOf(flag)) {
      if (!entityId) entityId = String(mention.entityId ?? "").trim();
      if (!componentId) componentId = String(mention.componentId ?? "").trim();
    }
  }
  return {entityId, componentId};
};

const sameEntity = (
  incident: RadioIncident,
  flag: flagRepository.FlagRecord,
): boolean => {
  const incidentEntity = String(incident.entityId ?? "").trim();
  const incidentComponent = String(incident.componentId ?? "").trim();
  const flagIds = flagIdentity(flag);
  if (
    incidentComponent &&
    flagIds.componentId &&
    incidentComponent === flagIds.componentId
  ) {
    return true;
  }
  if (
    incidentEntity &&
    flagIds.entityId &&
    incidentEntity === flagIds.entityId
  ) {
    return true;
  }
  const incidentStructural = Boolean(incidentEntity || incidentComponent);
  const flagStructural = Boolean(flagIds.entityId || flagIds.componentId);
  if (incidentStructural && flagStructural) return false;
  return true;
};

const closest = (
  incident: RadioIncident,
  flags: flagRepository.FlagRecord[],
): flagRepository.FlagRecord | undefined =>
  [...flags].sort(
    (first, second) =>
      haversineMeters(incident.lat, incident.lng, first.lat, first.lng) -
      haversineMeters(incident.lat, incident.lng, second.lat, second.lng),
  )[0];

const findMatch = async (
  incident: RadioIncident,
  type: string,
): Promise<{
  flag: flagRepository.FlagRecord;
  action: "merge" | "upgrade" | "link";
} | null> => {
  const now = Date.now();
  const radius = Math.max(
    CORRIDOR_METERS,
    dedupeRadius(type),
  );
  const candidates = (await flagRepository.findActiveNear(
    incident.lat,
    incident.lng,
    radius,
  )).filter(isActive);
  if (candidates.length === 0) return null;

  const sameType = candidates.filter(
    (flag) =>
      flag.type === type &&
      lastSeen(flag) >= now - dedupeWindow(type) &&
      sameEntity(incident, flag) &&
      withinMeters(incident, flag, dedupeRadius(type)),
  );
  if (sameType.length > 0) {
    const flag = closest(incident, sameType);
    if (flag) return {flag, action: "merge"};
  }

  const corridor = candidates.filter(
    (flag) =>
      flag.type === type &&
      lastSeen(flag) >= now - dedupeWindow(type) &&
      sameEntity(incident, flag) &&
      withinMeters(incident, flag, CORRIDOR_METERS),
  );
  if (corridor.length > 0) {
    const flag = closest(incident, corridor);
    if (flag) return {flag, action: "merge"};
  }

  if (isRoadHazard(type)) {
    const compatible = candidates.filter(
      (flag) =>
        isRoadHazard(flag.type) &&
        flag.type !== type &&
        lastSeen(flag) >= now - 30 * 60 * 1000 &&
        withinMeters(incident, flag, 250),
    );
    if (compatible.length > 0) {
      const flag = closest(incident, compatible);
      if (flag) {
        const action = TYPE_PRIORITY[type] >= TYPE_PRIORITY[flag.type] ?
          "upgrade" :
          "merge";
        return {flag, action};
      }
    }
  }

  if (type === "CONGESTION") {
    const hazards = candidates.filter(
      (flag) =>
        isHazard(flag.type) &&
        lastSeen(flag) >= now - 15 * 60 * 1000 &&
        withinMeters(incident, flag, 300),
    );
    if (hazards.length > 0) {
      const flag = closest(incident, hazards);
      if (flag) return {flag, action: "link"};
    }
  }

  if (isHazard(type)) {
    const congestion = candidates.filter(
      (flag) =>
        flag.type === "CONGESTION" &&
        lastSeen(flag) >= now - 15 * 60 * 1000 &&
        withinMeters(incident, flag, 300),
    );
    if (congestion.length > 0) {
      const flag = closest(incident, congestion);
      if (flag) return {flag, action: "upgrade"};
    }
  }

  return null;
};

const findRepeatMatch = async (
  incident: RadioIncident,
  type: string,
): Promise<flagRepository.FlagRecord | null> => {
  const now = Date.now();
  const candidates = (await flagRepository.findActiveNear(
    incident.lat,
    incident.lng,
    Math.max(CORRIDOR_METERS, dedupeRadius(type)),
  )).filter(
    (flag) =>
      flag.type === type &&
      isActive(flag) &&
      lastSeen(flag) >= now - (REPEAT_MS[type] ?? 0) &&
      sameEntity(incident, flag) &&
      (
        withinMeters(incident, flag, dedupeRadius(type)) ||
        withinMeters(incident, flag, CORRIDOR_METERS)
      ),
  );
  return closest(incident, candidates) ?? null;
};

const mentionFor = (
  source: RadioSource,
  incident: RadioIncident,
  type: string,
  severity: string,
): Record<string, unknown> => ({
  station: source.station ?? "unknown",
  frequency: source.frequency ?? null,
  heardAt: source.heardAt ?? new Date().toISOString(),
  segment: source.segment ?? null,
  confidence: incident.confidence,
  type,
  severity: type === "CONGESTION" ? severity : null,
  quote: incident.quote ?? null,
  matchedLabel: incident.matchedLabel ?? null,
  entityId: incident.entityId ?? null,
  componentId: incident.componentId ?? null,
  trafficRelevant: incident.trafficRelevant ?? null,
  resolverVersion: incident.resolverVersion ?? null,
  matchMethod: incident.matchMethod ?? null,
  matchScore: incident.matchScore ?? null,
  matchMargin: incident.matchMargin ?? null,
  collisionCount: incident.collisionCount ?? null,
});

const ingestKey = (
  source: RadioSource,
  incident: RadioIncident,
  type: string,
): string => {
  const parts = [
    source.station ?? "",
    source.segment ?? "",
    source.heardAt ?? "",
    type,
    String(incident.componentId ?? "").trim() ||
      String(incident.entityId ?? "").trim() ||
      normalise(String(incident.matchedLabel ?? incident.quote ?? "")),
    incident.lat.toFixed(5),
    incident.lng.toFixed(5),
  ];
  return createHash("sha1").update(parts.join("|")).digest("hex");
};

const clearRadioMatches = async (
  incident: RadioIncident,
  type: string,
  radiusMeters: number,
  source: RadioSource,
  now: number,
): Promise<{cleared: number; skipped: number}> => {
  const candidates = (await flagRepository.findActiveNear(
    incident.lat,
    incident.lng,
    Math.max(500, radiusMeters),
  )).filter(
    (flag) =>
      flag.type === type &&
      isActive(flag) &&
      withinMeters(incident, flag, Math.max(500, radiusMeters)),
  );
  let cleared = 0;
  let skipped = 0;
  for (const flag of candidates) {
    if (flag.source !== "RADIO") {
      await flagRepository.requestRadioClear(
        flag.id,
        source.station ?? "radio",
        5 * 60 * 1000,
      );
      skipped += 1;
      continue;
    }
    const conflicting = mentionsOf(flag).some((mention) => {
      const station = String(mention.station ?? "");
      const heard = parseTime(mention.heardAt);
      return (
        station !== "" &&
        station !== (source.station ?? "") &&
        heard >= now - CLEAR_CONFLICT_MS
      );
    });
    if (conflicting) {
      await flagRepository.requestRadioClear(
        flag.id,
        source.station ?? "radio",
        5 * 60 * 1000,
      );
      skipped += 1;
      continue;
    }
    await flagRepository.updateStatus(
      flag.id,
      STATUS_FLAGS.EXPIRED,
    );
    cacheManager.del(NS, flag.id);
    cacheManager.del(NS);
    await enqueueHazardPush(flag.id, type, "REMOVED", {
      type,
      lat: flag.lat,
      lng: flag.lng,
      radiusMeters: effectiveRadiusMeters(type, flag.radiusMeters),
      removed: true,
    });
    cleared += 1;
  }
  return {cleared, skipped};
};

const applyMatch = async ({
  match,
  incident,
  type,
  severity,
  ttlMs,
  radiusMeters,
  mention,
  key,
}: {
  match: {
    flag: flagRepository.FlagRecord;
    action: "merge" | "upgrade" | "link";
  };
  incident: RadioIncident;
  type: string;
  severity: string;
  ttlMs: number;
  radiusMeters: number;
  mention: Record<string, unknown>;
  key: string;
}): Promise<{published: number; duplicates: number}> => {
  const existingType = match.flag.type;
  const existingSeverity = String(match.flag.severity ?? "MEDIUM");
  if (match.action === "link") {
    await flagRepository.mergeRadioMention(match.flag.id, {
      ttlMs: Math.max(
        ttlFor(existingType, existingSeverity),
        ttlMs,
      ),
      confidence: incident.confidence,
      mention,
      type: existingType,
      severity: existingType === "CONGESTION" ?
        existingSeverity :
        null,
    });
    await flagRepository.saveIngest(key, match.flag.id);
    cacheManager.del(NS, match.flag.id);
    cacheManager.del(NS);
    return {published: 0, duplicates: 1};
  }
  if (match.action === "upgrade") {
    const merged = await flagRepository.mergeRadioMention(
      match.flag.id,
      {
        ttlMs,
        confidence: incident.confidence,
        mention,
        type,
        severity: type === "CONGESTION" ? severity : null,
        radiusMeters,
        status: promotionFor(match.flag, type, severity),
      },
    );
    await flagRepository.saveIngest(key, match.flag.id);
    if (merged === null) return {published: 0, duplicates: 0};
    cacheManager.del(NS, merged.id);
    cacheManager.del(NS);
    await enqueueHazardPush(
      merged.id,
      type,
      STATUS_FLAGS.CONFIRMED,
      {
        type,
        lat: incident.lat,
        lng: incident.lng,
        radiusMeters,
      },
    );
    return {published: 1, duplicates: 0};
  }
  await flagRepository.mergeRadioMention(match.flag.id, {
    ttlMs: Math.max(
      ttlFor(existingType, existingSeverity),
      ttlMs,
    ),
    confidence: incident.confidence,
    mention,
    type: existingType,
    severity: existingType === "CONGESTION" ?
      existingSeverity :
      null,
    status: promotionFor(
      match.flag,
      existingType,
      existingType === "CONGESTION" ? severity : existingSeverity,
    ),
  });
  await flagRepository.saveIngest(key, match.flag.id);
  cacheManager.del(NS, match.flag.id);
  cacheManager.del(NS);
  return {published: 0, duplicates: 1};
};

const applyRepeat = async ({
  incident,
  type,
  severity,
  ttlMs,
  mention,
  key,
}: {
  incident: RadioIncident;
  type: string;
  severity: string;
  ttlMs: number;
  mention: Record<string, unknown>;
  key: string;
}): Promise<boolean> => {
  const existing = await findRepeatMatch(incident, type);
  if (existing === null) return false;
  const existingSeverity = String(existing.severity ?? "MEDIUM");
  await flagRepository.mergeRadioMention(existing.id, {
    ttlMs: Math.max(
      ttlFor(existing.type, existingSeverity),
      ttlMs,
    ),
    confidence: incident.confidence,
    mention,
    type: existing.type,
    severity: existing.type === "CONGESTION" ?
      existingSeverity :
      null,
    status: promotionFor(
      existing,
      existing.type,
      existing.type === "CONGESTION" ? severity : existingSeverity,
    ),
  });
  await flagRepository.saveIngest(key, existing.id);
  cacheManager.del(NS, existing.id);
  cacheManager.del(NS);
  return true;
};

const publishRadio = async ({
  source,
  transcript,
  incidents,
  repeat = false,
}: {
  source: RadioSource;
  transcript?: string;
  incidents: RadioIncident[];
  repeat?: boolean;
}) => {
  const now = Date.now();
  const since = new Date(now - RATE_MS).toISOString();
  const totalRecent = await flagRepository.countRadioSince(since);
  const congestionRecent = await flagRepository.countRadioSince(
    since,
    "CONGESTION",
  );
  let hazardCount = Math.max(0, totalRecent - congestionRecent);
  let congestionCount = congestionRecent;
  let published = 0;
  let duplicates = 0;
  let cleared = 0;
  let skipped = 0;
  let quarantined = 0;
  let touched = 0;
  const ordered = [...incidents].sort(
    (first, second) =>
      (TYPE_PRIORITY[second.type] ?? 0) -
      (TYPE_PRIORITY[first.type] ?? 0),
  );

  for (const incident of ordered) {
    const type = String(incident.type ?? "").toUpperCase();
    const reason = quarantineReason(incident);
    if (reason !== null) {
      quarantined += 1;
      console.warn(JSON.stringify({
        event: "radio_publish_quarantined",
        reason,
        label: incident.matchedLabel ?? null,
        entityId: incident.entityId ?? null,
        componentId: incident.componentId ?? null,
        kind: incident.kind ?? null,
        locationPrecision: incident.locationPrecision ?? null,
      }));
    }
    if (!publishableIncident(type, incident)) {
      skipped += 1;
      continue;
    }
    const severity = type === "CONGESTION" ? severityOf(incident) : "";
    const ttlMs = ttlFor(type, severity);
    const radiusMeters = radiusFor(
      type,
      severity,
      incident.radiusMeters,
    );

    if (incident.cleared === true) {
      const result = await clearRadioMatches(
        incident,
        type,
        radiusMeters,
        source,
        now,
      );
      cleared += result.cleared;
      skipped += result.skipped;
      continue;
    }

    const key = ingestKey(source, incident, type);
    const seen = await flagRepository.findIngest(key);
    if (seen !== null) {
      duplicates += 1;
      continue;
    }

    const mention = mentionFor(source, incident, type, severity);
    if (repeat) {
      const applied = await applyRepeat({
        incident,
        type,
        severity,
        ttlMs,
        mention,
        key,
      });
      if (applied) {
        touched += 1;
      } else {
        skipped += 1;
      }
      continue;
    }
    const match = await findMatch(incident, type);
    if (match !== null) {
      const result = await applyMatch({
        match,
        incident,
        type,
        severity,
        ttlMs,
        radiusMeters,
        mention,
        key,
      });
      published += result.published;
      duplicates += result.duplicates;
      continue;
    }

    if (type === "CONGESTION") {
      if (congestionCount >= maxCongestionPerHour()) {
        skipped += 1;
        continue;
      }
    } else if (hazardCount >= maxHazardsPerHour()) {
      skipped += 1;
      continue;
    }

    const flag = await flagRepository.create({
      type,
      severity: type === "CONGESTION" ? severity : undefined,
      lat: incident.lat,
      lng: incident.lng,
      reporterUid: process.env.RADIO_SYSTEM_UID ?? "system-radio",
      ttlMs,
      trustScore: 100,
      radiusMeters,
      note: sourceNote(source, incident),
      status: STATUS_FLAGS.CONFIRMED,
      source: "RADIO",
      sourceDetail: {
        station: source.station ?? null,
        frequency: source.frequency ?? null,
        heardAt: source.heardAt ?? null,
        segment: source.segment ?? null,
        transcript: transcript?.slice(0, 2000) ?? null,
        matchedLabel: incident.matchedLabel ?? null,
        kind: incident.kind ?? null,
        locationPrecision: incident.locationPrecision ?? null,
        entityId: incident.entityId ?? null,
        componentId: incident.componentId ?? null,
        trafficRelevant: incident.trafficRelevant ?? null,
        resolverVersion: incident.resolverVersion ?? null,
        matchMethod: incident.matchMethod ?? null,
        matchScore: incident.matchScore ?? null,
        matchMargin: incident.matchMargin ?? null,
        collisionCount: incident.collisionCount ?? null,
        mentions: [mention],
        stations: source.station ? [source.station] : [],
        sourceCount: source.station ? 1 : 0,
        types: [type],
      },
      confidence: incident.confidence,
      lastSeenAt: new Date(now).toISOString(),
      mentionCount: 1,
    });
    await flagRepository.saveIngest(key, flag.id);
    cacheManager.del(NS, flag.id);
    cacheManager.del(NS);
    await enqueueHazardPush(flag.id, type, STATUS_FLAGS.CONFIRMED, {
      type,
      lat: incident.lat,
      lng: incident.lng,
      radiusMeters,
    });
    published += 1;
    if (type === "CONGESTION") {
      congestionCount += 1;
    } else {
      hazardCount += 1;
    }
  }
  return {published, duplicates, cleared, skipped, touched, quarantined};
};

export {publishRadio, type RadioIncident, type RadioSource};
