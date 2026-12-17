import {GoogleAuth} from "google-auth-library";
import * as routingCacheRepository from "../repository/routingCacheRepository";
import {valhallaHeaders} from "../utils/valhalla";
import {ValidationError} from "../utils/errors";

const project = (): string =>
  process.env.GCLOUD_PROJECT ?? process.env.GOOGLE_CLOUD_PROJECT ?? "";
const region = (): string =>
  process.env.TASK_QUEUE_LOCATION ?? "asia-southeast1";
const service = (): string => process.env.VALHALLA_SERVICE ?? "valhalla";
const job = (): string =>
  process.env.VALHALLA_REFRESH_JOB ?? "valhalla-tiles-refresh";

const client = async () => {
  const auth = new GoogleAuth({
    scopes: ["https://www.googleapis.com/auth/cloud-platform"],
  });
  return auth.getClient();
};

const refreshTiles = async () => {
  const projectId = project();
  if (!projectId) throw new ValidationError("Project is not configured");
  const auth = await client();
  const url =
    `https://run.googleapis.com/v2/projects/${projectId}` +
    `/locations/${region()}/jobs/${job()}:run`;
  const response = await auth.request({
    url,
    method: "POST",
    data: {},
  });
  return {started: true, operation: response.data};
};

const cloudLogs = async ({
  lines,
  severity,
}: {
  lines?: number;
  severity?: string;
}) => {
  const projectId = project();
  if (!projectId) throw new ValidationError("Project is not configured");
  const filter = [
    "resource.type=\"cloud_run_revision\"",
    `resource.labels.service_name="${service()}"`,
    severity ? `severity>=${severity}` : "",
  ].filter(Boolean).join(" AND ");
  const auth = await client();
  const response = await auth.request<{
    entries?: Array<{
      timestamp?: string;
      severity?: string;
      textPayload?: string;
      jsonPayload?: {message?: string};
    }>;
  }>({
    url: "https://logging.googleapis.com/v2/entries:list",
    method: "POST",
    data: {
      resourceNames: [`projects/${projectId}`],
      filter,
      orderBy: "timestamp desc",
      pageSize: Math.min(Math.max(lines ?? 500, 1), 1000),
    },
  });
  const entries = response.data.entries ?? [];
  const text = entries
    .map((entry) => {
      const message = entry.textPayload ??
        entry.jsonPayload?.message ??
        "";
      return `${entry.timestamp ?? ""} ${entry.severity ?? ""} ${message}`;
    })
    .join("\n");
  return {text, entries: entries.length};
};

const restart = async () => {
  const projectId = project();
  if (!projectId) throw new ValidationError("Project is not configured");
  const auth = await client();
  const base =
    `https://run.googleapis.com/v2/projects/${projectId}` +
    `/locations/${region()}/services/${service()}`;
  const response = await auth.request<{
    template?: {
      containers?: Array<{
        env?: Array<{name?: string; value?: string}>;
      }>;
    };
  }>({url: base, method: "GET"});
  const template = response.data.template;
  const container = template?.containers?.[0];
  if (!template || !container) {
    throw new ValidationError("Cloud Run service template is unavailable");
  }
  container.env = [
    ...(container.env ?? []).filter((entry) =>
      entry.name !== "RESTARTED_AT"),
    {name: "RESTARTED_AT", value: new Date().toISOString()},
  ];
  await auth.request({
    url: `${base}?updateMask=template`,
    method: "PATCH",
    data: {template},
  });
  return {restarted: true};
};

const smoke = async (url?: string) => {
  const target = (url ?? process.env.VALHALLA_URL ?? "").replace(/\/$/, "");
  if (!target) throw new ValidationError("Routing engine URL is missing");
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const started = Date.now();
    const response = await fetch(`${target}/route`, {
      method: "POST",
      headers: valhallaHeaders(),
      signal: controller.signal,
      body: JSON.stringify({
        locations: [
          {lat: 10.7626, lon: 106.6602},
          {lat: 10.7758, lon: 106.7019},
        ],
        costing: "motor_scooter",
      }),
    });
    const body = await response.json() as {
      trip?: {
        status?: number;
        summary?: {length?: number; time?: number};
      };
    };
    return {
      statusCode: response.status,
      latencyMs: Date.now() - started,
      tripStatus: body.trip?.status ?? null,
      distanceMeters: body.trip?.summary?.length ?? null,
      durationSeconds: body.trip?.summary?.time ?? null,
    };
  } finally {
    clearTimeout(timer);
  }
};

const clearCache = async () => {
  const deleted = await routingCacheRepository.clearAll();
  return {deleted};
};

export {refreshTiles, cloudLogs, restart, smoke, clearCache};
