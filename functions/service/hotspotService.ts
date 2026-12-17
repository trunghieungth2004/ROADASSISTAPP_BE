import {STATUS_FLAGS} from "../constants/status";
import * as flagRepository from "../repository/flagRepository";
import {lineStringHitsCircles} from "../utils/geo";
import {nearestSegmentAnywhere} from "./radio/segmentIndex";

type HotspotKind = "blackspot" | "bottleneck" | "hotspot";

type Hotspot = {
  key: string;
  segmentId?: string;
  road: string;
  lat: number;
  lng: number;
  radio: number;
  user: number;
  total: number;
  types: Record<string, number>;
  statuses: Record<string, number>;
  confirmedAccidents: number;
  confirmedCongestion: number;
  firstSeen: string;
  lastSeen: string;
  peakHour: number;
  peakShare: number;
  blackspot: boolean;
  bottleneck: boolean;
  kind: HotspotKind;
  radiusMeters: number;
};

type RouteHotspot = Hotspot & {
  distanceMeters: number;
};

type HotspotReport = {
  generated: string;
  window: {
    days: number;
    from: string;
    to: string;
  };
  totals: {
    flags: number;
    counted: number;
    hotspots: number;
    radio: number;
    user: number;
    blackspots: number;
    bottlenecks: number;
  };
  hotspots: Hotspot[];
};

type HotspotOptions = {
  days?: number;
  minCount?: number;
  maxMeters?: number;
};

const HOUR_MS = 60 * 60 * 1000;
const HCMC_OFFSET_MS = 7 * HOUR_MS;
const CELL_PRECISION = 7;
const BLACKSPOT_ACCIDENTS = 2;
const BOTTLENECK_CONGESTION = 3;
const BOTTLENECK_SHARE = 0.5;
const MAX_FLAGS = 5000;
const ROUTE_MATCH_RADIUS_METERS = 60;
const CACHE_MS = Math.max(
  1000,
  Number(process.env.HOTSPOT_CACHE_SECONDS ?? 300) * 1000,
);

const COUNTED_STATUSES = new Set<string>([
  STATUS_FLAGS.CONFIRMED,
  STATUS_FLAGS.LOCKED,
  STATUS_FLAGS.EXPIRED,
]);

const hotspotCache = new Map<
  string,
  {at: number; report: HotspotReport}
>();

const moment = (value: unknown): number | null => {
  if (typeof value !== "string" || value === "") return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
};

const counted = (flag: flagRepository.FlagRecord): boolean => {
  const status = String(flag.status ?? "");
  if (status === STATUS_FLAGS.REJECTED) return false;
  return COUNTED_STATUSES.has(status);
};

const peakWindow = (hours: number[]): {hour: number; share: number} => {
  if (hours.length === 0) return {hour: -1, share: 0};
  const histogram = new Map<number, number>();
  for (const hour of hours) {
    histogram.set(hour, (histogram.get(hour) ?? 0) + 1);
  }
  let bestHour = 0;
  let bestScore = -1;
  for (let hour = 0; hour < 24; hour += 1) {
    const score = (histogram.get(hour) ?? 0) +
      (histogram.get((hour + 1) % 24) ?? 0);
    if (score > bestScore) {
      bestScore = score;
      bestHour = hour;
    }
  }
  return {hour: bestHour, share: bestScore / hours.length};
};

const bump = (map: Record<string, number>, key: string): void => {
  map[key] = (map[key] ?? 0) + 1;
};

const kindOf = (
  accidents: number,
  congestion: number,
  peakShare: number,
): HotspotKind => {
  if (accidents >= BLACKSPOT_ACCIDENTS) return "blackspot";
  if (congestion >= BOTTLENECK_CONGESTION &&
    peakShare >= BOTTLENECK_SHARE) {
    return "bottleneck";
  }
  return "hotspot";
};

const radiusFor = (kind: HotspotKind): number => {
  if (kind === "blackspot") return 100;
  if (kind === "bottleneck") return 120;
  return 90;
};

const buildHotspots = async ({
  days = 30,
  minCount = 1,
  maxMeters = 300,
}: HotspotOptions = {}): Promise<HotspotReport> => {
  const now = Date.now();
  const since = new Date(now - days * 24 * HOUR_MS).toISOString();
  const flags = await flagRepository.findSince(since, MAX_FLAGS);
  const groups = new Map<string, {
    key: string;
    segmentId?: string;
    road: string;
    lat: number;
    lng: number;
    radio: number;
    user: number;
    types: Record<string, number>;
    statuses: Record<string, number>;
    hours: number[];
    first: number;
    last: number;
  }>();
  let countedFlags = 0;
  for (const flag of flags) {
    if (!counted(flag)) continue;
    const lat = Number(flag.lat);
    const lng = Number(flag.lng);
    if (!Number.isFinite(lat) || !Number.isFinite(lng)) continue;
    countedFlags += 1;
    const snap = nearestSegmentAnywhere(lat, lng, maxMeters);
    const cell = String(flag.geoHash ?? "").slice(0, CELL_PRECISION) ||
      `${lat.toFixed(4)},${lng.toFixed(4)}`;
    const key = snap ? `seg:${snap.segmentId}` : `cell:${cell}`;
    const created = moment(flag.createdAt) ?? now;
    const seen = moment(flag.lastSeenAt) ?? created;
    const localHour = new Date(created + HCMC_OFFSET_MS).getUTCHours();
    let group = groups.get(key);
    if (!group) {
      group = {
        key,
        segmentId: snap?.segmentId,
        road: snap?.road ?? "Unknown cell",
        lat: snap?.lat ?? lat,
        lng: snap?.lng ?? lng,
        radio: 0,
        user: 0,
        types: {},
        statuses: {},
        hours: [],
        first: created,
        last: seen,
      };
      groups.set(key, group);
    }
    if (flag.source === "RADIO") group.radio += 1;
    else group.user += 1;
    bump(group.types, String(flag.type ?? "?"));
    bump(group.statuses, String(flag.status ?? "?"));
    group.hours.push(localHour);
    group.first = Math.min(group.first, created);
    group.last = Math.max(group.last, seen);
  }

  const hotspots: Hotspot[] = [];
  for (const group of groups.values()) {
    const total = group.radio + group.user;
    if (total < minCount) continue;
    const peak = peakWindow(group.hours);
    const accidents = group.types.ACCIDENT ?? 0;
    const congestion = group.types.CONGESTION ?? 0;
    const kind = kindOf(accidents, congestion, peak.share);
    hotspots.push({
      key: group.key,
      ...(group.segmentId ? {segmentId: group.segmentId} : {}),
      road: group.road,
      lat: group.lat,
      lng: group.lng,
      radio: group.radio,
      user: group.user,
      total,
      types: group.types,
      statuses: group.statuses,
      confirmedAccidents: accidents,
      confirmedCongestion: congestion,
      firstSeen: new Date(group.first).toISOString(),
      lastSeen: new Date(group.last).toISOString(),
      peakHour: peak.hour,
      peakShare: Number(peak.share.toFixed(3)),
      blackspot: kind === "blackspot",
      bottleneck: kind === "bottleneck",
      kind,
      radiusMeters: radiusFor(kind),
    });
  }
  hotspots.sort((left, right) =>
    right.total - left.total ||
    right.confirmedAccidents - left.confirmedAccidents ||
    left.road.localeCompare(right.road),
  );

  return {
    generated: new Date(now).toISOString(),
    window: {
      days,
      from: since,
      to: new Date(now).toISOString(),
    },
    totals: {
      flags: flags.length,
      counted: countedFlags,
      hotspots: hotspots.length,
      radio: hotspots.reduce((sum, item) => sum + item.radio, 0),
      user: hotspots.reduce((sum, item) => sum + item.user, 0),
      blackspots: hotspots.filter((item) => item.blackspot).length,
      bottlenecks: hotspots.filter((item) => item.bottleneck).length,
    },
    hotspots,
  };
};

const cacheKey = (options: HotspotOptions): string =>
  `${options.days ?? 30}:${options.minCount ?? 1}:` +
  `${options.maxMeters ?? 300}`;

const buildHotspotsCached = async (
  options: HotspotOptions = {},
): Promise<HotspotReport> => {
  const key = cacheKey(options);
  const cached = hotspotCache.get(key);
  if (cached && Date.now() - cached.at < CACHE_MS) {
    return cached.report;
  }
  const report = await buildHotspots(options);
  hotspotCache.set(key, {at: Date.now(), report});
  return report;
};

const clearHotspotCache = (): void => {
  hotspotCache.clear();
};

const rankOf = (kind: HotspotKind): number => {
  if (kind === "blackspot") return 3;
  if (kind === "bottleneck") return 2;
  return 1;
};

const routeHotspots = async (
  geometry: unknown,
  options: HotspotOptions = {days: 30, minCount: 2},
): Promise<RouteHotspot[]> => {
  const report = await buildHotspotsCached(options);
  const byKey = new Map(report.hotspots.map((hotspot) => [
    hotspot.key,
    hotspot,
  ]));
  const zones = report.hotspots.map((hotspot) => ({
    key: hotspot.key,
    lat: hotspot.lat,
    lng: hotspot.lng,
    radiusMeters: ROUTE_MATCH_RADIUS_METERS,
  }));
  const hits = lineStringHitsCircles(geometry, zones);
  return hits
    .map((hit) => {
      const hotspot = byKey.get(hit.key);
      return hotspot ? {...hotspot, distanceMeters: hit.distanceMeters} : null;
    })
    .filter((item): item is RouteHotspot => item !== null)
    .sort((left, right) =>
      rankOf(right.kind) - rankOf(left.kind) ||
      left.distanceMeters - right.distanceMeters,
    )
    .slice(0, 8);
};

const avoidZones = async (
  keys: string[],
  options: HotspotOptions = {days: 30, minCount: 2},
): Promise<Hotspot[]> => {
  if (keys.length === 0) return [];
  const report = await buildHotspotsCached(options);
  const wanted = new Set(keys);
  return report.hotspots.filter((hotspot) => wanted.has(hotspot.key));
};

export {
  buildHotspots,
  buildHotspotsCached,
  clearHotspotCache,
  routeHotspots,
  avoidZones,
  Hotspot,
  RouteHotspot,
  HotspotReport,
  HotspotKind,
};
