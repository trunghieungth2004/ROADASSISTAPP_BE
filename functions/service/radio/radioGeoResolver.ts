type GeoResolverLocation = {
  lat: number;
  lng: number;
  label: string;
  kind?: string;
  locationPrecision?: string;
  segmentId?: string | null;
  aliases?: string[];
  grounded?: boolean;
  directionUsed?: boolean;
  adminAreaCodes?: string[];
  entityId?: string | null;
  componentId?: string | null;
  trafficRelevant?: boolean;
  resolverVersion?: number;
  matchMethod?: string;
  matchScore?: number;
  matchMargin?: number;
  collisionCount?: number;
  matchAlias?: string;
  matchQuery?: string;
};

type GeoResolverResult = {
  accepted: boolean;
  resolved: GeoResolverLocation | null;
  grounded?: boolean;
  reasons?: string[];
  ambiguity?: Record<string, unknown>;
  clues?: Record<string, unknown>;
};

type GeoResolverEnvelope = {
  ok: boolean;
  resolver?: string;
  version?: string;
  result?: GeoResolverResult;
};

const envNumber = (name: string, fallback: number): number => {
  const value = Number(process.env[name] ?? fallback);
  return Number.isFinite(value) ? value : fallback;
};

const resolverUrl = (): string =>
  (process.env.RADIO_GEO_RESOLVER_URL ?? "").trim().replace(/\/+$/, "");

const metadataTokenCache = new Map<string, {token: string; expiresAt: number}>();

const metadataIdentityToken = async (audience: string): Promise<string> => {
  const cached = metadataTokenCache.get(audience);
  const now = Date.now();
  if (cached && cached.expiresAt > now) return cached.token;
  const url =
    "http://metadata.google.internal/computeMetadata/v1/instance/" +
    "service-accounts/default/identity?audience=" +
    encodeURIComponent(audience);
  const response = await fetch(url, {
    headers: {"Metadata-Flavor": "Google"},
    signal: AbortSignal.timeout(3000),
  });
  if (!response.ok) {
    throw new Error(`metadata identity token failed: ${response.status}`);
  }
  const token = (await response.text()).trim();
  if (!token) throw new Error("metadata identity token is empty");
  metadataTokenCache.set(audience, {
    token,
    expiresAt: now + 10 * 60 * 1000,
  });
  return token;
};

const resolverAuthHeaders = async (
  url: string,
): Promise<Record<string, string>> => {
  const headers: Record<string, string> = {};
  const secret = (process.env.RADIO_GEO_RESOLVER_SECRET ?? "").trim();
  const configured = (
    process.env.RADIO_GEO_RESOLVER_AUTH ?? ""
  ).trim().toLowerCase();
  const authMode = configured || (secret ? "secret" : "oidc");
  if (secret && authMode !== "none") {
    headers["X-Radio-Resolver-Secret"] = secret;
  }
  if (authMode === "oidc") {
    const audience = (
      process.env.RADIO_GEO_RESOLVER_AUDIENCE || url
    ).trim();
    if (audience) {
      headers.Authorization = `Bearer ${await metadataIdentityToken(audience)}`;
    }
  }
  return headers;
};

const callGeoResolver = async (
  transcript: string,
  incident: Record<string, unknown>,
  source?: Record<string, unknown>,
): Promise<GeoResolverResult> => {
  const url = resolverUrl();
  if (!url) throw new Error("RADIO_GEO_RESOLVER_URL is not configured");
  const timeout = Math.max(
    500,
    envNumber("RADIO_GEO_RESOLVER_TIMEOUT_MS", 15000),
  );
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(await resolverAuthHeaders(url)),
  };
  let response: Response;
  try {
    response = await fetch(`${url}/resolve`, {
      method: "POST",
      headers,
      body: JSON.stringify({transcript, incident, source}),
      signal: AbortSignal.timeout(timeout),
    });
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    throw new Error(`geo resolver request failed: ${message}`);
  }
  if (!response.ok) {
    const body = response.text ? (await response.text()).slice(0, 300) : "";
    throw new Error(`geo resolver returned ${response.status}: ${body}`);
  }
  const payload = await response.json() as GeoResolverEnvelope;
  if (!payload || payload.ok !== true || !payload.result) {
    throw new Error("geo resolver returned an invalid response");
  }
  return payload.result;
};

export {callGeoResolver, resolverUrl};
export type {GeoResolverLocation, GeoResolverResult};
