import {AppError, ValidationError} from "../../utils/errors";

const MAPTILER_BASE = "https://api.maptiler.com/geocoding";
const DEFAULT_BBOX = "106.32,8.62,107.58,11.51";
const DEFAULT_PROXIMITY = "106.7,10.776";
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;
const CACHE_LIMIT = 500;

type GeocodeResult = {
  lat: number;
  lng: number;
  label: string;
  kind?: string;
  osmRef?: string;
  relevance?: number;
  placeName?: string;
};

type CacheEntry = {
  expiresAt: number;
  result: GeocodeResult | null;
};

const cache = new Map<string, CacheEntry>();

const normalise = (value: string): string =>
  value
    .toLowerCase()
    .replace(/đ/g, "d")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();

const bboxValue = (): string =>
  (process.env.MAPTILER_GEOCODE_BBOX ?? DEFAULT_BBOX).trim();

const proximityValue = (): string =>
  (process.env.MAPTILER_GEOCODE_PROXIMITY ?? DEFAULT_PROXIMITY).trim();

const inBounds = (lat: number, lng: number): boolean => {
  const parts = bboxValue().split(",").map((part) => Number(part.trim()));
  if (parts.length !== 4 || parts.some((part) => !Number.isFinite(part))) {
    return false;
  }
  const [west, south, east, north] = parts;
  return lat >= south && lat <= north && lng >= west && lng <= east;
};

const cacheKey = (
  query: string,
  language: string,
  bbox: string,
  proximity: string,
): string =>
  `${normalise(query)}|${language}|${bbox}|${proximity}`;

const cacheGet = (key: string): CacheEntry | null => {
  const entry = cache.get(key);
  if (!entry) return null;
  if (entry.expiresAt <= Date.now()) {
    cache.delete(key);
    return null;
  }
  return entry;
};

const cacheSet = (key: string, result: GeocodeResult | null): void => {
  if (cache.size >= CACHE_LIMIT) {
    const oldest = cache.keys().next().value;
    if (oldest !== undefined) cache.delete(oldest);
  }
  cache.set(key, {
    expiresAt: Date.now() + CACHE_TTL_MS,
    result,
  });
};

const featureScore = (
  query: string,
  feature: Record<string, unknown>,
  result: GeocodeResult,
): number => {
  const wanted = normalise(query);
  const label = normalise(result.label);
  let score = Number(result.relevance ?? 0) * 10;
  if (label === wanted) score += 20;
  else if (label.startsWith(wanted) || wanted.startsWith(label)) score += 10;
  else if (label.includes(wanted)) score += 5;
  const kind = String(result.kind ?? "");
  if (kind === "street" || kind === "road" || kind === "bridge") score += 4;
  const tags = (feature.properties as Record<string, unknown> | undefined)
    ?.["osm:tags"];
  if (typeof tags === "object" && tags !== null) {
    const tagMap = tags as Record<string, unknown>;
    if (tagMap.bridge === "yes" || tagMap.bridge === "viaduct") score += 8;
    if (tagMap.tunnel === "yes") score += 8;
  }
  return score;
};

const requestGeocode = async (
  query: string,
  apiKey: string,
  language: string,
): Promise<GeocodeResult | null> => {
  const params = new URLSearchParams({
    key: apiKey,
    language,
    country: process.env.MAPTILER_GEOCODE_COUNTRY ?? "vn",
    bbox: bboxValue(),
    proximity: proximityValue(),
    limit: "5",
    autocomplete: "false",
    fuzzyMatch: "true",
  });
  const url = `${MAPTILER_BASE}/${encodeURIComponent(query)}.json?${params}`;
  let lastStatus = 0;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    let response: Response;
    try {
      response = await fetch(url, {
        signal: AbortSignal.timeout(
          Number(process.env.MAPTILER_GEOCODE_TIMEOUT_MS ?? 10000),
        ),
      });
    } catch {
      throw new AppError("MapTiler request failed", 502);
    }
    lastStatus = response.status;
    if (response.ok) {
      const payload = await response.json() as {
        features?: Array<Record<string, unknown>>;
      };
      const features = Array.isArray(payload.features) ?
        payload.features :
        [];
      const results: Array<{result: GeocodeResult; score: number}> = [];
      for (const feature of features) {
        const center = feature.center;
        if (!Array.isArray(center) || center.length < 2) continue;
        const lng = Number(center[0]);
        const lat = Number(center[1]);
        if (!Number.isFinite(lat) || !Number.isFinite(lng)) continue;
        if (!inBounds(lat, lng)) continue;
        const properties = (feature.properties ?? {}) as Record<
          string,
          unknown
        >;
        const text = typeof feature.text === "string" ?
          feature.text :
          typeof feature.place_name === "string" ?
            feature.place_name :
            query;
        const result: GeocodeResult = {
          lat,
          lng,
          label: text,
          kind: typeof properties.kind === "string" ?
            properties.kind :
            undefined,
          osmRef: typeof properties.ref === "string" ?
            properties.ref :
            undefined,
          relevance: typeof feature.relevance === "number" ?
            feature.relevance :
            undefined,
          placeName: typeof feature.place_name === "string" ?
            feature.place_name :
            undefined,
        };
        results.push({
          result,
          score: featureScore(query, feature, result),
        });
      }
      results.sort((a, b) => b.score - a.score);
      return results[0]?.result ?? null;
    }
    if (response.status !== 429 && response.status < 500) break;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new AppError(`MapTiler request failed: ${lastStatus}`, 502);
};

const geocodeLocation = async (
  query: string,
  options: {language?: string} = {},
): Promise<GeocodeResult | null> => {
  const cleaned = query.trim();
  if (cleaned.length < 2) {
    throw new ValidationError("Geocode query is too short");
  }
  const apiKey = process.env.MAPTILER_KEY ?? "";
  if (apiKey === "") {
    throw new AppError("MapTiler is not configured", 503);
  }
  const language = options.language ??
    process.env.MAPTILER_GEOCODE_LANGUAGE ??
    "vi";
  const bbox = bboxValue();
  const proximity = proximityValue();
  const key = cacheKey(cleaned, language, bbox, proximity);
  const cached = cacheGet(key);
  if (cached) return cached.result;
  const result = await requestGeocode(cleaned, apiKey, language);
  cacheSet(key, result);
  return result;
};

const clearGeocodeCache = (): void => {
  cache.clear();
};

export {
  geocodeLocation,
  clearGeocodeCache,
  normalise,
  inBounds,
  DEFAULT_BBOX,
  DEFAULT_PROXIMITY,
};
export type {GeocodeResult};
