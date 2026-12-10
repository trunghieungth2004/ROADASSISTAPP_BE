import {
  haversineMeters,
  intersectionBetween,
  nearestIntersection,
  roadIndexFor,
  roadKey,
} from "./segmentIndex";

type LocationCandidate = {
  name: string;
  aliases?: string[];
  lat: number;
  lng: number;
  kind?: string;
  points?: number[][];
  components?: number[][][];
};

type ResolvedLocation = {
  lat: number;
  lng: number;
  label: string;
  kind?: string;
  segmentId?: string;
  locationPrecision?: string;
};

type AnchorSnap = (
  road: LocationCandidate,
  anchor: LocationCandidate,
) => {point: number[]; distance: number} | null;

const SNAP_METERS = 300;
const MIN_SEGMENT_METERS = 40;
const MAX_SEGMENT_METERS = 8000;

const snapIntersection = (
  road: LocationCandidate,
  anchor: LocationCandidate,
  snap: AnchorSnap,
): {lat: number; lng: number} | null => {
  const roadIndex = roadIndexFor(road.name);
  if (roadIndex === undefined) return null;
  const anchored = snap(road, anchor);
  if (!anchored || anchored.point.length < 2) return null;
  const [lat, lng] = anchored.point;
  const anchorIndex = roadIndexFor(anchor.name);
  if (anchorIndex !== undefined) {
    const shared = intersectionBetween(
      [roadIndex, anchorIndex],
      {lat, lng},
    );
    if (
      shared &&
      haversineMeters(lat, lng, shared.lat, shared.lng) <= SNAP_METERS
    ) {
      return {lat: shared.lat, lng: shared.lng};
    }
    return null;
  }
  return nearestIntersection([roadIndex], lat, lng, SNAP_METERS);
};

const resolveIntersectionLocation = (
  road: LocationCandidate | undefined,
  anchors: LocationCandidate[],
  snap: AnchorSnap,
): ResolvedLocation | null => {
  if (!road || road.kind === "ward") return null;
  if (roadIndexFor(road.name) === undefined) return null;
  const hits: {lat: number; lng: number}[] = [];
  for (const anchor of anchors) {
    const hit = snapIntersection(road, anchor, snap);
    if (!hit) continue;
    const duplicate = hits.some((existing) =>
      haversineMeters(
        existing.lat,
        existing.lng,
        hit.lat,
        hit.lng,
      ) <= MIN_SEGMENT_METERS
    );
    if (duplicate) continue;
    hits.push(hit);
    if (hits.length >= 2) break;
  }
  if (hits.length >= 2) {
    const [fromHit, toHit] = hits;
    const apart = haversineMeters(
      fromHit.lat,
      fromHit.lng,
      toHit.lat,
      toHit.lng,
    );
    if (apart > MAX_SEGMENT_METERS) {
      return {
        lat: fromHit.lat,
        lng: fromHit.lng,
        label: road.name,
        kind: road.kind,
        locationPrecision: "intersection",
      };
    }
    const lat = (fromHit.lat + toHit.lat) / 2;
    const lng = (fromHit.lng + toHit.lng) / 2;
    return {
      lat,
      lng,
      label: road.name,
      kind: road.kind,
      segmentId:
        `${roadKey(road.name)}:${lat.toFixed(5)}:` +
        `${lng.toFixed(5)}`,
      locationPrecision: "segment",
    };
  }
  if (hits.length === 1) {
    return {
      lat: hits[0].lat,
      lng: hits[0].lng,
      label: road.name,
      kind: road.kind,
      locationPrecision: "intersection",
    };
  }
  return null;
};

export {resolveIntersectionLocation};
export type {AnchorSnap, LocationCandidate, ResolvedLocation};
