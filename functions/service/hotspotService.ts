import {STATUS_FLAGS} from "../constants/status";
import * as flagRepository from "../repository/flagRepository";
import {nearestSegmentAnywhere} from "./radio/segmentIndex";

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
};

const HOUR_MS = 60 * 60 * 1000;
const HCMC_OFFSET_MS = 7 * HOUR_MS;
const CELL_PRECISION = 7;
const BLACKSPOT_ACCIDENTS = 2;
const BOTTLENECK_CONGESTION = 3;
const BOTTLENECK_SHARE = 0.5;
const MAX_FLAGS = 5000;

const moment = (value: unknown): number | null => {
  if (typeof value !== "string" || value === "") return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
};

const counted = (flag: flagRepository.FlagRecord): boolean => {
  const status = String(flag.status ?? "");
  if (status === STATUS_FLAGS.EXPIRED || status === STATUS_FLAGS.REJECTED) {
    return false;
  }
  if (flag.source === "RADIO") return true;
  return status === STATUS_FLAGS.CONFIRMED ||
    status === STATUS_FLAGS.LOCKED;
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

const buildHotspots = async ({
  days = 30,
  minCount = 1,
  maxMeters = 300,
}: {
  days?: number;
  minCount?: number;
  maxMeters?: number;
} = {}) => {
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
      blackspot: accidents >= BLACKSPOT_ACCIDENTS,
      bottleneck: congestion >= BOTTLENECK_CONGESTION &&
        peak.share >= BOTTLENECK_SHARE,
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

export {buildHotspots};
export type {Hotspot};
