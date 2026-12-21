const WATCH_TILES_TIMEOUT_MS = 5000;
const MAX_TILE_ZOOM = 22;
const THEMES = new Set(["light", "dark"]);

class WatchTilesError extends Error {
  statusCode: number;

  constructor(message: string, statusCode = 502) {
    super(message);
    this.name = "WatchTilesError";
    this.statusCode = statusCode;
  }
}

interface WatchTile {
  data: Buffer;
  contentType: string;
}

const trimSlash = (value: string): string => value.replace(/\/+$/, "");

const watchTilesBaseUrl = (): string =>
  trimSlash((process.env.WATCH_TILES_URL ?? "").trim());

const watchTilesAuthToken = (): string =>
  (process.env.WATCH_TILES_AUTH_TOKEN ?? "").trim();

const watchTilesConfig = (): {baseUrl: string; token: string} => {
  const baseUrl = watchTilesBaseUrl();
  const token = watchTilesAuthToken();
  if (!baseUrl || !token) {
    throw new WatchTilesError(
      "Watch tiles upstream is not configured",
      502,
    );
  }
  return {baseUrl, token};
};

const watchTilesHeaders = (
  accept: string,
  token = watchTilesAuthToken(),
): Record<string, string> => {
  const headers: Record<string, string> = {Accept: accept};
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
};

const isValidTheme = (theme: unknown): theme is "light" | "dark" =>
  typeof theme === "string" && THEMES.has(theme);

const parseTileCoordinate = (value: unknown, max: number): number | null => {
  if (typeof value !== "string" || !/^\d{1,8}$/.test(value)) return null;
  const parsed = Number(value);
  if (!Number.isInteger(parsed) || parsed < 0 || parsed > max) return null;
  return parsed;
};

const parseTileRequest = (
  theme: unknown,
  z: unknown,
  x: unknown,
  y: unknown,
): {theme: "light" | "dark"; z: number; x: number; y: number} | null => {
  if (!isValidTheme(theme)) return null;
  const zoom = parseTileCoordinate(z, MAX_TILE_ZOOM);
  if (zoom === null) return null;
  const limit = 2 ** zoom - 1;
  const tileX = parseTileCoordinate(x, limit);
  const tileY = parseTileCoordinate(y, limit);
  if (tileX === null || tileY === null) return null;
  return {theme, z: zoom, x: tileX, y: tileY};
};

const fetchWithDeadline = async (
  url: string,
  headers: Record<string, string>,
): Promise<Response> => {
  const deadline = Date.now() + WATCH_TILES_TIMEOUT_MS;
  let timedOut = false;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const remaining = deadline - Date.now();
    if (remaining <= 0) break;
    const attemptTimeout = attempt === 0 ?
      Math.min(2500, remaining) :
      remaining;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), attemptTimeout);
    try {
      return await fetch(url, {
        method: "GET",
        headers,
        signal: controller.signal,
      });
    } catch (error) {
      timedOut = error instanceof Error && error.name === "AbortError";
    } finally {
      clearTimeout(timer);
    }
  }
  if (timedOut) {
    throw new WatchTilesError("Watch tiles upstream timed out", 504);
  }
  throw new WatchTilesError("Watch tiles upstream unreachable", 502);
};

const fetchWatchTilesManifest = async (): Promise<Record<string, unknown>> => {
  const {baseUrl, token} = watchTilesConfig();
  const response = await fetchWithDeadline(
    `${baseUrl}/manifest.json`,
    watchTilesHeaders("application/json", token),
  );
  if (!response.ok) {
    throw new WatchTilesError("Watch tiles manifest unavailable", 502);
  }
  try {
    const body = await response.json() as unknown;
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      throw new Error("manifest is not an object");
    }
    return body as Record<string, unknown>;
  } catch {
    throw new WatchTilesError("Watch tiles manifest is invalid", 502);
  }
};

const fetchWatchTile = async (
  theme: "light" | "dark",
  z: number,
  x: number,
  y: number,
): Promise<WatchTile | null> => {
  if (!parseTileRequest(theme, String(z), String(x), String(y))) {
    throw new WatchTilesError("Invalid watch tile request", 400);
  }
  const {baseUrl, token} = watchTilesConfig();
  const url = `${baseUrl}/${theme}/${z}/${x}/${y}.webp`;
  const response = await fetchWithDeadline(
    url,
    watchTilesHeaders("image/webp,image/*", token),
  );
  if (response.status === 404) return null;
  if (!response.ok) {
    throw new WatchTilesError("Watch tile unavailable", 502);
  }
  const buffer = Buffer.from(await response.arrayBuffer());
  if (buffer.length === 0) {
    throw new WatchTilesError("Watch tile is empty", 502);
  }
  const contentType = response.headers.get("content-type") ?? "image/webp";
  return {data: buffer, contentType};
};

export {
  WatchTilesError,
  WatchTile,
  fetchWatchTile,
  fetchWatchTilesManifest,
  isValidTheme,
  parseTileRequest,
  watchTilesAuthToken,
  watchTilesBaseUrl,
  watchTilesHeaders,
};
