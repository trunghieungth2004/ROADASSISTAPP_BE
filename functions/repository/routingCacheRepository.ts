import {db} from "../config/firebase";

const DEFAULT_TTL_SECONDS = 30 * 24 * 60 * 60;

const ttlSeconds = (): number => {
  const raw = Number(process.env.ROUTING_CACHE_TTL_SECONDS);
  if (!Number.isFinite(raw) || raw <= 0) return DEFAULT_TTL_SECONDS;
  return raw;
};

interface CachedRoute {
  geometry: unknown;
  distanceMeters?: number;
  durationSeconds?: number;
}

interface TilesMetadata {
  tilesetLastModified: number | null;
  checkedAt: string;
  error?: string | null;
}

interface RouteCacheEntry {
  id: string;
  originLat: number;
  originLng: number;
  destLat: number;
  destLng: number;
  stops?: {lat: number; lng: number}[];
  widthBucket: string;
  routes?: unknown;
  geometry?: unknown;
  distanceMeters?: number;
  durationSeconds?: number;
  cachedAt: string;
  expiresAt?: string;
  [key: string]: unknown;
}

const isExpired = (
  expiresAt?: string,
  now: number = Date.now(),
): boolean => {
  if (expiresAt === undefined) return false;
  const ts = Date.parse(expiresAt);
  if (Number.isNaN(ts)) return true;
  return ts <= now;
};

const TILES_CLOCK_TOLERANCE_MS = 5000;

const isTilesStale = (
  entry: {cachedAt?: unknown},
  tilesLastModified: number | null,
): boolean => {
  if (
    typeof tilesLastModified !== "number" ||
    !Number.isFinite(tilesLastModified) ||
    tilesLastModified <= 0
  ) {
    return false;
  }
  const cachedAt = Date.parse(String(entry.cachedAt ?? ""));
  if (Number.isNaN(cachedAt)) return false;
  return tilesLastModified * 1000 > cachedAt + TILES_CLOCK_TOLERANCE_MS;
};

const findTilesMetadata = async (): Promise<TilesMetadata | null> => {
  const doc = await db.collection("routing_meta").doc("tiles").get();
  if (!doc.exists) return null;
  const data = doc.data() as Partial<TilesMetadata> | undefined;
  if (!data) return null;
  return {
    tilesetLastModified:
      typeof data.tilesetLastModified === "number" &&
      Number.isFinite(data.tilesetLastModified) &&
      data.tilesetLastModified > 0 ?
        data.tilesetLastModified :
        null,
    checkedAt: typeof data.checkedAt === "string" ? data.checkedAt : "",
    error: typeof data.error === "string" ? data.error : null,
  };
};

const saveTilesMetadata = async (
  metadata: TilesMetadata,
): Promise<void> => {
  await db.collection("routing_meta").doc("tiles").set({
    tilesetLastModified: metadata.tilesetLastModified,
    checkedAt: metadata.checkedAt,
    error: metadata.error ?? null,
  });
};

const findExisting = async (key: string): Promise<RouteCacheEntry | null> => {
  const doc = await db.collection("routing_cache").doc(key).get();
  if (!doc.exists) return null;
  const entry = {id: doc.id, ...doc.data()} as RouteCacheEntry;
  if (isExpired(entry.expiresAt)) return null;
  return entry;
};

const save = async (
  key: string,
  entry: {
    originLat: number;
    originLng: number;
    destLat: number;
    destLng: number;
    stops?: {lat: number; lng: number}[];
    widthBucket: string;
    costing?: string;
    routes: CachedRoute[];
  },
): Promise<void> => {
  const now = new Date();
  await db
    .collection("routing_cache")
    .doc(key)
    .set({
      ...entry,
      routes: JSON.stringify(entry.routes ?? []),
      cachedAt: now.toISOString(),
      expiresAt: new Date(now.getTime() + ttlSeconds() * 1000).toISOString(),
    });
};

const clearAll = async (): Promise<number> => {
  let deleted = 0;
  for (;;) {
    const snapshot = await db.collection("routing_cache").limit(500).get();
    if (snapshot.empty) break;
    const batch = db.batch();
    snapshot.forEach((doc) => batch.delete(doc.ref));
    await batch.commit();
    deleted += snapshot.size;
    if (snapshot.size < 500) break;
  }
  return deleted;
};

const deleteExpired = async (): Promise<number> => {
  const nowIso = new Date().toISOString();
  let deleted = 0;
  for (;;) {
    const snapshot = await db
      .collection("routing_cache")
      .where("expiresAt", "<=", nowIso)
      .limit(500)
      .get();
    if (snapshot.empty) break;
    const batch = db.batch();
    snapshot.forEach((doc) => batch.delete(doc.ref));
    await batch.commit();
    deleted += snapshot.size;
    if (snapshot.size < 500) break;
  }
  return deleted;
};

export {
  findExisting,
  findTilesMetadata,
  saveTilesMetadata,
  isTilesStale,
  save,
  clearAll,
  deleteExpired,
  isExpired,
  ttlSeconds,
  DEFAULT_TTL_SECONDS,
  CachedRoute,
  TilesMetadata,
};
