import * as routingCacheRepository from
  "../repository/routingCacheRepository";
import * as activeRouteRepository from
  "../repository/activeRouteRepository";
import * as userRepository from "../repository/userRepository";
import * as routingActivityRepository from
  "../repository/routingActivityRepository";
import * as closureService from "./closureService";
import * as hotspotService from "./hotspotService";
import * as tollService from "./toll/tollService";
import {TollProviderError} from "./toll/errors";
import type {TollGeometry, TollQuote} from "./toll/types";
import {
  postRoutes,
  dedupeRoutes,
  costingForMode,
  circleToRing,
  tilesLastModified,
} from "../utils/valhalla";
import type {LatLng, Ring} from "../utils/valhalla";
import {
  NotFoundError,
  RouteBlockedError,
  WidthBlockedError,
  AvoidBlockedError,
  isConflictError,
} from "./routing/errors";
import type {BaseRoute, RouteList, RouteOption} from "./routing/types";
import {
  routeSafely,
  recordActiveRoute,
  MAX_EXTRA_DISTANCE_METERS,
} from "./routing/detour";
import {probeWidth, toWidthZone, withTightZones} from "./routing/widthGate";
import {logWarn} from "../utils/logger";
import {extractLineCoords} from "../utils/geo";

const MAX_ROUTE_OPTIONS = 5;

const logBlocked = (reason: string, fields: Record<string, unknown>): void => {
  logWarn("routing", reason, fields);
};

const withWidthFallback = async (
  geometry: unknown,
  width: number | undefined,
  warnings: unknown,
): Promise<unknown> => {
  if (width === undefined) return warnings;
  const probe = await probeWidth(geometry, width);
  const merged = withTightZones(width, probe.tight, warnings);
  if (probe.blocks.length === 0) return merged;
  const list = Array.isArray(merged) ? merged : [];
  return [...list, ...probe.blocks.map(toWidthZone)];
};

const widthToBucket = (width?: number): string => {
  if (width === undefined) return "MEDIUM";
  if (width < 0.8) return "NARROW";
  if (width <= 1.0) return "MEDIUM";
  return "WIDE";
};

const pointKey = (lat: number, lng: number): string =>
  `${lat.toFixed(5)},${lng.toFixed(5)}`;

const buildKey = (
  originLat: number,
  originLng: number,
  destLat: number,
  destLng: number,
  stops: LatLng[],
  widthBucket: string,
  costing: string,
  avoid: string[] = [],
  avoidTolls: boolean = false,
): string => {
  const avoidSuffix = avoid.length > 0 ?
    `:avoid=${[...avoid].sort().join(",")}` :
    "";
  const suffix = `${avoidSuffix}${avoidTolls ? ":avoidTolls=1" : ""}`;
  if (stops.length === 0) {
    const origin = pointKey(originLat, originLng);
    const dest = pointKey(destLat, destLng);
    return `${origin}:${dest}:${widthBucket}:${costing}${suffix}`;
  }
  const legs = [
    pointKey(originLat, originLng),
    ...stops.map((s) => pointKey(s.lat, s.lng)),
    pointKey(destLat, destLng),
  ];
  return `${legs.join(";")}:${widthBucket}:${costing}${suffix}`;
};

const parseGeometry = (stored: unknown): unknown => {
  if (typeof stored !== "string") return stored;
  try {
    return JSON.parse(stored);
  } catch {
    return stored;
  }
};

const stepsOf = (stored: unknown): RouteOption["steps"] => {
  if (!Array.isArray(stored)) return undefined;
  const out: NonNullable<RouteOption["steps"]> = [];
  for (const s of stored) {
    const rec = s as {
      at?: unknown;
      kind?: unknown;
      street?: unknown;
      distMeters?: unknown;
      durationSec?: unknown;
    };
    if (
      !Array.isArray(rec.at) ||
      typeof rec.at[0] !== "number" ||
      typeof rec.at[1] !== "number" ||
      typeof rec.kind !== "string" ||
      typeof rec.distMeters !== "number" ||
      typeof rec.durationSec !== "number"
    ) {
      continue;
    }
    const step: NonNullable<RouteOption["steps"]>[number] = {
      at: [rec.at[0], rec.at[1]],
      kind: rec.kind,
      distMeters: rec.distMeters,
      durationSec: rec.durationSec,
    };
    if (typeof rec.street === "string" && rec.street.length > 0) {
      step.street = rec.street;
    }
    out.push(step);
  }
  return out;
};

const hasLineCoords = (geometry: unknown): boolean => {
  const coords = (geometry as {coordinates?: unknown} | null)?.coordinates;
  return Array.isArray(coords) && coords.length >= 2;
};

const readCachedRoutes = (entry: {
  routes?: unknown;
  geometry?: unknown;
  distanceMeters?: number;
  durationSeconds?: number;
}): BaseRoute[] => {
  const stored = parseGeometry(entry.routes) as
    | Array<{
        geometry?: unknown;
        distanceMeters?: number;
        durationSeconds?: number;
        steps?: unknown;
      }>
    | null;
  if (Array.isArray(stored)) {
    return stored
      .map((r) => ({
        geometry: parseGeometry(r.geometry),
        distanceMeters: r.distanceMeters,
        durationSeconds: r.durationSeconds,
        steps: stepsOf(r.steps),
      }))
      .filter((r) => hasLineCoords(r.geometry));
  }
  return [];
};

const legacyCachedRoute = (entry: {
  geometry?: unknown;
  distanceMeters?: number;
  durationSeconds?: number;
}): BaseRoute | null => {
  if (entry.geometry === undefined) return null;
  const geometry = parseGeometry(entry.geometry);
  if (!hasLineCoords(geometry)) return null;
  return {
    geometry,
    distanceMeters: entry.distanceMeters,
    durationSeconds: entry.durationSeconds,
  };
};

const buildPrimary = async ({
  base,
  originLat,
  originLng,
  destLat,
  destLng,
  stops,
  width,
  costing,
  key,
  userId,
  source,
  avoidRings,
  avoidZones,
  avoidKeys,
  avoidTolls,
}: {
  base: BaseRoute;
  originLat: number;
  originLng: number;
  destLat: number;
  destLng: number;
  stops: LatLng[];
  width: number | undefined;
  costing: string;
  key: string;
  userId: string;
  source: string;
  avoidRings: Ring[];
  avoidZones: hotspotService.Hotspot[];
  avoidKeys: string[];
  avoidTolls?: boolean;
}): Promise<RouteOption> => {
  const {blocking: zones, warnings} = await closureService.analyzeRoute(
    base.geometry,
    userId,
  );
  if (zones.length === 0 && width === undefined) {
    return {
      distanceMeters: base.distanceMeters,
      durationSeconds: base.durationSeconds,
      geometry: base.geometry,
      source,
      warnings,
      steps: base.steps,
    };
  }
  return await routeSafely({
    originLat,
    originLng,
    destLat,
    destLng,
    stops,
    width,
    costing,
    key,
    userId,
    baseGeometry: base.geometry,
    baseDistance: base.distanceMeters,
    baseDuration: base.durationSeconds,
    baseSource: source,
    baseSteps: base.steps,
    blocking: zones,
    warnings,
    avoidRings,
    avoidZones,
    avoidKeys,
    avoidTolls,
  });
};

const buildAlternative = async ({
  base,
  originLat,
  originLng,
  destLat,
  destLng,
  stops,
  width,
  costing,
  key,
  userId,
  source,
  avoidRings,
  avoidZones,
  avoidKeys,
  avoidTolls,
}: {
  base: BaseRoute;
  originLat: number;
  originLng: number;
  destLat: number;
  destLng: number;
  stops: LatLng[];
  width: number | undefined;
  costing: string;
  key: string;
  userId: string;
  source: string;
  avoidRings: Ring[];
  avoidZones: hotspotService.Hotspot[];
  avoidKeys: string[];
  avoidTolls?: boolean;
}): Promise<RouteOption | null> => {
  const {blocking: zones, warnings} = await closureService.analyzeRoute(
    base.geometry,
    userId,
  );
  if (zones.length === 0) {
    if (width === undefined) {
      return {
        distanceMeters: base.distanceMeters,
        durationSeconds: base.durationSeconds,
        geometry: base.geometry,
        source,
        warnings,
        steps: base.steps,
      };
    }
    const probe = await probeWidth(base.geometry, width);
    if (probe.blocks.length > 0) {
      logBlocked("alt-width-drop", {
        key,
        userId,
        segments: probe.blocks.map((b) => b.segmentId),
      });
      return null;
    }
    return {
      distanceMeters: base.distanceMeters,
      durationSeconds: base.durationSeconds,
      geometry: base.geometry,
      source,
      warnings: withTightZones(width, probe.tight, warnings),
      steps: base.steps,
    };
  }
  try {
    return await routeSafely({
      originLat,
      originLng,
      destLat,
      destLng,
      stops,
      width,
      costing,
      key,
      userId,
      baseGeometry: base.geometry,
      baseDistance: base.distanceMeters,
      baseDuration: base.durationSeconds,
      baseSource: source,
      baseSteps: base.steps,
      blocking: zones,
      warnings,
      avoidRings,
      avoidZones,
      avoidKeys,
      avoidTolls,
    });
  } catch (err) {
    if (err instanceof AvoidBlockedError) {
      return null;
    }
    if (err instanceof RouteBlockedError) {
      logBlocked("alt-detour-failed", {key, userId, zones: err.errors});
      return {
        distanceMeters: base.distanceMeters,
        durationSeconds: base.durationSeconds,
        geometry: base.geometry,
        source,
        hazards: zones,
        warnings: await withWidthFallback(base.geometry, width, warnings),
        steps: base.steps,
      };
    }
    throw err;
  }
};

const resolveAvoid = async (
  avoidHotspots?: string[],
): Promise<{
  avoid: string[];
  avoidZones: hotspotService.Hotspot[];
  avoidRings: Ring[];
}> => {
  const avoid = [...new Set(
    (avoidHotspots ?? []).filter(
      (item): item is string => typeof item === "string" && item !== "",
    ),
  )].slice(0, 10);
  const avoidZones = avoid.length > 0 ?
    await hotspotService.avoidZones(avoid) :
    [];
  if (avoid.length > 0 && avoidZones.length !== avoid.length) {
    throw new AvoidBlockedError(avoid);
  }
  return {
    avoid,
    avoidZones,
    avoidRings: avoidZones.map((zone) =>
      circleToRing(zone.lat, zone.lng, zone.radiusMeters),
    ),
  };
};

const attachTolls = async ({
  routes,
  points,
  mode,
  vehicleType,
  avoidTolls,
  includeTolls,
  key,
  userId,
}: {
  routes: RouteOption[];
  points: LatLng[];
  mode?: string;
  vehicleType?: string;
  avoidTolls?: boolean;
  includeTolls?: boolean;
  key: string;
  userId: string;
}): Promise<RouteOption[]> => {
  if (includeTolls === false) return routes;
  try {
    const quote = await tollService.quoteForRoute({
      points,
      mode,
      vehicleType,
      avoidTolls,
    });
    if (!quote || !routes[0]) return routes;
    return routes.map((route, index) =>
      index === 0 ? {...route, tolls: quote} : route,
    );
  } catch (error) {
    logWarn("routing", "toll-quote-failed", {
      key,
      userId,
      status: (error as {statusCode?: unknown})?.statusCode,
    });
    return routes;
  }
};

const attachRouteHotspots = async (
  routes: RouteOption[],
  avoid: string[],
  avoidZones: hotspotService.Hotspot[],
): Promise<RouteOption[]> => {
  let next = await Promise.all(routes.map(async (route) => ({
    ...route,
    hotspots: await hotspotService
      .routeHotspots(route.geometry, {days: 30, minCount: 2})
      .catch(() => []),
  })));
  if (avoid.length === 0) return next;
  if (avoidZones.length !== avoid.length) {
    throw new AvoidBlockedError(avoid);
  }
  const selected = new Set(avoid);
  next = next.filter((route) =>
    !(route.hotspots ?? []).some((hotspot) => selected.has(hotspot.key)),
  );
  if (next.length === 0) throw new AvoidBlockedError(avoid);
  return next;
};

const refreshTilesMetadata = async (): Promise<void> => {
  const tiles = await tilesLastModified();
  if (tiles === null) {
    logWarn("routing", "tiles-metadata-unavailable", {});
    return;
  }
  try {
    await routingCacheRepository.saveTilesMetadata({
      tilesetLastModified: tiles,
      checkedAt: new Date().toISOString(),
      error: null,
    });
  } catch (error) {
    logWarn("routing", "tiles-metadata-save-failed", {
      error: error instanceof Error ?
        error.message.slice(0, 200) :
        String(error).slice(0, 200),
    });
  }
};

const findCacheEntry = async (key: string) => {
  const existing = await routingCacheRepository.findExisting(key);
  if (!existing) return null;
  let tilesModified: number | null = null;
  try {
    const metadata = await routingCacheRepository.findTilesMetadata();
    tilesModified = metadata?.tilesetLastModified ?? null;
  } catch {
    tilesModified = null;
  }
  if (routingCacheRepository.isTilesStale(existing, tilesModified)) {
    return null;
  }
  return existing;
};

const getRoute = async ({
  userId,
  originLat,
  originLng,
  destLat,
  destLng,
  stops,
  width,
  vehicleType,
  mode,
  avoidHotspots,
  avoidTolls,
  includeTolls,
}: {
  userId: string;
  originLat: number;
  originLng: number;
  destLat: number;
  destLng: number;
  stops?: LatLng[];
  width?: number;
  vehicleType?: string;
  mode?: string;
  avoidHotspots?: string[];
  avoidTolls?: boolean;
  includeTolls?: boolean;
}): Promise<RouteList> => {
  const user = await userRepository.findById(userId);
  if (!user) throw new NotFoundError("User not found");

  const stopList = stops ?? [];
  const controls: LatLng[] = [
    {lat: originLat, lng: originLng},
    ...stopList,
    {lat: destLat, lng: destLng},
  ];
  const foot = mode === "foot";
  const effectiveWidth = foot ? undefined : width;
  const widthBucket = foot ? "FOOT" : widthToBucket(effectiveWidth);
  const costing = costingForMode(mode, vehicleType);
  const {avoid, avoidZones, avoidRings} = await resolveAvoid(avoidHotspots);
  const key = buildKey(
    originLat,
    originLng,
    destLat,
    destLng,
    stopList,
    widthBucket,
    costing,
    avoid,
    avoidTolls === true,
  );

  const existing = await findCacheEntry(key);
  let bases: BaseRoute[] = [];
  let cached = false;
  let source = "valhalla";
  if (existing) {
    bases = readCachedRoutes(existing);
    if (bases.length === 0) {
      const legacy = legacyCachedRoute(existing);
      if (legacy) bases = [legacy];
    }
    if (bases.length > 0) {
      cached = true;
      source = "cache";
    }
  }
  if (!cached) {
    let raw;
    try {
      raw =
        stopList.length === 0 ?
          await postRoutes(
            controls,
            avoidRings,
            MAX_ROUTE_OPTIONS,
            costing,
            {avoidTolls},
          ) :
          await postRoutes(
            controls,
            avoidRings,
            1,
            costing,
            {avoidTolls},
          );
    } catch (error) {
      if (avoidRings.length > 0) {
        throw new AvoidBlockedError(avoid);
      }
      throw error;
    }
    bases = raw.map((r) => ({
      geometry: r.geometry,
      distanceMeters: r.distanceMeters,
      durationSeconds: r.durationSeconds,
      steps: r.steps,
    }));
    await routingCacheRepository.save(key, {
      originLat,
      originLng,
      destLat,
      destLng,
      stops: stopList,
      widthBucket,
      costing,
      routes: bases,
    });
  }
  bases = dedupeRoutes(bases);

  const options: RouteOption[] = [];
  let firstError: unknown = null;
  const primary = await buildPrimary({
    base: bases[0],
    originLat,
    originLng,
    destLat,
    destLng,
    stops: stopList,
    width: effectiveWidth,
    costing,
    key,
    userId,
    source,
    avoidRings,
    avoidZones,
    avoidKeys: avoid,
    avoidTolls,
  }).catch((err: unknown) => {
    if (!isConflictError(err)) throw err;

    let kind = "endpoint";
    if (err instanceof RouteBlockedError) kind = "hazard";
    else if (err instanceof WidthBlockedError) kind = "width";
    logBlocked("primary-blocked", {key, userId, kind});
    firstError = err;
    return null;
  });
  if (primary) options.push(primary);
  for (const base of bases.slice(1)) {
    const option = await buildAlternative({
      base,
      originLat,
      originLng,
      destLat,
      destLng,
      stops: stopList,
      width: effectiveWidth,
      costing,
      key,
      userId,
      source,
      avoidRings,
      avoidZones,
      avoidKeys: avoid,
      avoidTolls,
    });
    if (option) options.push(option);
  }
  if (options.length === 0) {
    if (firstError instanceof RouteBlockedError && bases.length > 0) {
      logBlocked("primary-fallback", {
        key,
        userId,
        routes: bases.length,
      });
      const raw = bases[0];
      const analysis = await closureService.analyzeRoute(raw.geometry, userId);
      options.push({
        distanceMeters: raw.distanceMeters,
        durationSeconds: raw.durationSeconds,
        geometry: raw.geometry,
        source,
        hazards: analysis.blocking,
        warnings: await withWidthFallback(
          raw.geometry,
          effectiveWidth,
          analysis.warnings,
        ),
        steps: raw.steps,
      });
    } else {
      if (firstError) throw firstError;
      throw new RouteBlockedError([]);
    }
  }
  let routes = dedupeRoutes<RouteOption>(options);
  routes = await attachRouteHotspots(routes, avoid, avoidZones);
  if (routes.length === 0) throw new RouteBlockedError([]);
  routes = await attachTolls({
    routes,
    points: controls,
    mode,
    vehicleType,
    avoidTolls,
    includeTolls,
    key,
    userId,
  });
  await recordActiveRoute(key, userId, routes[0].geometry);
  const topRoute = routes[0];
  if (topRoute) {
    const coords = extractLineCoords(topRoute.geometry);
    let bounds: Record<string, number> | null = null;
    if (coords.length > 0) {
      const lngs = coords.map(([lng]) => lng);
      const lats = coords.map(([, lat]) => lat);
      bounds = {
        south: Math.min(...lats),
        west: Math.min(...lngs),
        north: Math.max(...lats),
        east: Math.max(...lngs),
      };
    }
    await routingActivityRepository.record({
      origin: {lat: originLat, lng: originLng},
      destination: {lat: destLat, lng: destLng},
      stops: stopList,
      width: effectiveWidth ?? null,
      costing,
      cached,
      routeCount: routes.length,
      primary: {
        distanceMeters: topRoute.distanceMeters ?? null,
        durationSeconds: topRoute.durationSeconds ?? null,
        source: topRoute.source,
        hazards: Array.isArray(topRoute.hazards) ? topRoute.hazards.length : 0,
        warnings: Array.isArray(topRoute.warnings) ? topRoute.warnings.length : 0,
        hotspots: Array.isArray(topRoute.hotspots) ? topRoute.hotspots.length : 0,
        steps: Array.isArray(topRoute.steps) ? topRoute.steps.slice(0, 60) : [],
        bounds,
      },
    }).catch(() => undefined);
  }
  return {cached, routes};
};

const quoteTolls = async ({
  originLat,
  originLng,
  destLat,
  destLng,
  stops,
  geometry,
  vehicleType,
  mode,
  avoidTolls,
}: {
  originLat: number;
  originLng: number;
  destLat: number;
  destLng: number;
  stops?: LatLng[];
  geometry?: TollGeometry;
  vehicleType?: string;
  mode?: string;
  avoidTolls?: boolean;
}): Promise<TollQuote> => {
  if (!tollService.isTollApplicable(mode, vehicleType)) {
    return tollService.policyQuote(mode, vehicleType);
  }
  if (geometry) {
    const quote = await tollService.quoteForGeometry({
      geometry,
      originLat,
      originLng,
      destLat,
      destLng,
      stops,
      mode,
      vehicleType,
      avoidTolls,
    });
    if (quote) return quote;
  }
  const points: LatLng[] = [
    {lat: originLat, lng: originLng},
    ...(stops ?? []),
    {lat: destLat, lng: destLng},
  ];
  const quote = await tollService.quoteForRoute({
    points,
    mode,
    vehicleType,
    avoidTolls,
  });
  if (!quote) {
    throw new TollProviderError("Toll service unavailable", 503, false);
  }
  return quote;
};

const sweepActiveRoutes = async (): Promise<number> => {
  return activeRouteRepository.deleteExpired();
};

export {
  getRoute,
  quoteTolls,
  sweepActiveRoutes,
  refreshTilesMetadata,
  widthToBucket,
  MAX_EXTRA_DISTANCE_METERS,
  MAX_ROUTE_OPTIONS,
  NotFoundError,
  RouteBlockedError,
  WidthBlockedError,
  RouteList,
  RouteOption,
  BaseRoute,
};
