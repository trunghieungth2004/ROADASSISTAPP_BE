import crypto from "crypto";
import * as engineRepository from "../repository/engineRepository";
import * as auditService from "./auditService";
import {
  ForbiddenError,
  NotFoundError,
  ValidationError,
} from "../utils/errors";

const NODE_ACTIONS = new Set([
  "RADIO_STATUS",
  "RADIO_START",
  "RADIO_STOP",
  "RADIO_RESTART",
  "RADIO_PAUSE_PUBLISH",
  "RADIO_RESUME_PUBLISH",
  "RADIO_TEST_TRANSCRIBE",
  "RADIO_TEST_PROCESS",
  "RADIO_LOGS",
  "RADIO_DIAGNOSTICS",
  "RADIO_SOURCES_STATUS",
  "RADIO_SOURCE_SET",
  "VALHALLA_STATUS",
  "VALHALLA_RESTART",
  "VALHALLA_SYNC",
  "VALHALLA_SMOKE",
  "VALHALLA_LOGS",
  "NODE_DIAGNOSTICS",
]);

const HOSTINGS = new Set([
  "CLOUD_RUN",
  "CLOUD_VM",
  "LOCAL_DEV",
  "LOCAL_PI",
]);

const KINDS = new Set(["ROUTING", "RADIO"]);

const hashSecret = (secret: string): string =>
  crypto.createHash("sha256").update(secret).digest("hex");

const verifyNode = async (
  nodeId: string,
  secret: string,
): Promise<engineRepository.EngineNode> => {
  const node = await engineRepository.getNode(nodeId);
  if (!node) throw new NotFoundError("Node not found");
  if (node.status === "REVOKED") throw new ForbiddenError("Node revoked");
  if (node.secretHash !== hashSecret(secret)) {
    throw new ForbiddenError("Invalid node secret");
  }
  return node;
};

const publicNode = (node: engineRepository.EngineNode) => {
  const copy = {...node};
  delete (copy as {secretHash?: string}).secretHash;
  return copy;
};

const verifyEngineSecret = (secret: string): void => {
  const expected = process.env.ENGINE_REGISTRY_SECRET ?? "";
  if (expected === "" || secret === "" || secret !== expected) {
    throw new ForbiddenError("Invalid engine registry secret");
  }
};

const registerEngine = async ({
  secret,
  engine,
}: {
  secret: string;
  engine: Record<string, unknown>;
}) => {
  verifyEngineSecret(secret);
  const engineId = String(engine.engineId ?? "").trim();
  const kind = String(engine.kind ?? "").trim().toUpperCase();
  const hosting = String(engine.hosting ?? "").trim().toUpperCase();
  const control = String(engine.control ?? "").trim().toUpperCase();
  if (!/^[a-z0-9-]{3,60}$/.test(engineId)) {
    throw new ValidationError("Invalid engineId");
  }
  if (!KINDS.has(kind)) throw new ValidationError("Invalid engine kind");
  if (!HOSTINGS.has(hosting)) {
    throw new ValidationError("Invalid engine hosting");
  }
  if (control !== "GCP" && control !== "AGENT") {
    throw new ValidationError("Invalid engine control");
  }
  const saved = await engineRepository.upsertEngine(engineId, {
    kind: kind as engineRepository.EngineKind,
    hosting: hosting as engineRepository.EngineHosting,
    control: control as engineRepository.EngineControl,
    nodeId: typeof engine.nodeId === "string" ? engine.nodeId : null,
    status: "ONLINE",
    url: typeof engine.url === "string" ? engine.url : null,
    service: typeof engine.service === "string" ? engine.service : null,
    region: typeof engine.region === "string" ? engine.region : null,
    image: typeof engine.image === "string" ? engine.image : null,
    version: typeof engine.version === "string" ? engine.version : null,
    model: typeof engine.model === "string" ? engine.model : null,
    capabilities: Array.isArray(engine.capabilities) ?
      engine.capabilities.filter((item): item is string =>
        typeof item === "string") :
      [kind],
    lastRegisteredAt: new Date().toISOString(),
  });
  return saved;
};

const deregisterEngine = async ({
  secret,
  engineId,
}: {
  secret: string;
  engineId: string;
}) => {
  verifyEngineSecret(secret);
  if (!/^[a-z0-9-]{3,60}$/.test(engineId)) {
    throw new ValidationError("Invalid engineId");
  }
  const engine = await engineRepository.getEngine(engineId);
  if (!engine) return {engineId, removed: false};
  await engineRepository.deleteEngine(engineId);
  return {engineId, removed: true};
};

const registerNode = async ({
  nodeId,
  label,
  hosting,
  secret,
  agentVersion,
  capabilities,
  metrics,
  engines,
}: {
  nodeId: string;
  label?: string;
  hosting?: string;
  secret: string;
  agentVersion?: string;
  capabilities?: string[];
  metrics?: Record<string, unknown>;
  engines?: Array<Record<string, unknown>>;
}) => {
  if (!/^[a-z0-9-]{3,60}$/.test(nodeId)) {
    throw new ValidationError("Invalid nodeId");
  }
  if (typeof secret !== "string" || secret.length < 32) {
    throw new ValidationError("Node secret is too short");
  }
  const existing = await engineRepository.getNode(nodeId);
  if (existing && existing.secretHash !== hashSecret(secret)) {
    throw new ForbiddenError("Invalid node secret");
  }
  if (existing?.status === "REVOKED") {
    throw new ForbiddenError("Node revoked");
  }
  const nextHosting = (hosting ?? existing?.hosting ?? "LOCAL_DEV")
    .toUpperCase();
  if (!HOSTINGS.has(nextHosting)) {
    throw new ValidationError("Invalid node hosting");
  }
  const node = await engineRepository.upsertNode(nodeId, {
    label: label ?? existing?.label ?? nodeId,
    hosting: nextHosting as engineRepository.EngineHosting,
    status: existing?.status ?? "PENDING",
    agentVersion: agentVersion ?? existing?.agentVersion ?? "unknown",
    secretHash: hashSecret(secret),
    capabilities: capabilities ?? existing?.capabilities ?? [],
    metrics: metrics ?? existing?.metrics ?? {},
    lastHeartbeat: new Date().toISOString(),
  });
  const status = node.status === "ONLINE" ? "ONLINE" : "PENDING";
  if (Array.isArray(engines)) {
    for (const item of engines) {
      const engineId = String(item.engineId ?? "").trim();
      const kind = String(item.kind ?? "").trim().toUpperCase();
      if (!/^[a-z0-9-]{3,60}$/.test(engineId) || !KINDS.has(kind)) {
        continue;
      }
      await engineRepository.upsertEngine(engineId, {
        kind: kind as engineRepository.EngineKind,
        hosting: node.hosting,
        control: "AGENT",
        nodeId,
        status,
        model: typeof item.model === "string" ? item.model : null,
        version: typeof item.version === "string" ? item.version : null,
        capabilities: [kind],
        lastRegisteredAt: new Date().toISOString(),
        lastHeartbeat: new Date().toISOString(),
      });
    }
  }
  return {nodeId, status: node.status, approved: node.status === "ONLINE"};
};

const deregisterNode = async ({
  nodeId,
  secret,
}: {
  nodeId: string;
  secret: string;
}) => {
  if (!/^[a-z0-9-]{3,60}$/.test(nodeId)) {
    throw new ValidationError("Invalid nodeId");
  }
  const node = await engineRepository.getNode(nodeId);
  if (!node) return {nodeId, removed: false, engines: 0};
  if (node.secretHash !== hashSecret(secret)) {
    throw new ForbiddenError("Invalid node secret");
  }
  const engines = await engineRepository.deleteEnginesByNode(nodeId);
  await engineRepository.deleteNode(nodeId);
  return {nodeId, removed: true, engines};
};

const heartbeat = async ({
  nodeId,
  secret,
  metrics,
  agentVersion,
}: {
  nodeId: string;
  secret: string;
  metrics?: Record<string, unknown>;
  agentVersion?: string;
}) => {
  const node = await verifyNode(nodeId, secret);
  const now = new Date().toISOString();
  const updated = await engineRepository.upsertNode(nodeId, {
    metrics: metrics ?? {},
    agentVersion: agentVersion ?? node.agentVersion,
    lastHeartbeat: now,
    status: node.status === "PENDING" ? "PENDING" : "ONLINE",
  });
  const engines = await engineRepository.listEngines();
  for (const engine of engines) {
    if (engine.nodeId === nodeId) {
      await engineRepository.touchEngine(engine.id, {
        lastHeartbeat: now,
        status: updated.status === "ONLINE" ? "ONLINE" : "PENDING",
      });
    }
  }
  return {
    status: updated.status,
    approved: updated.status === "ONLINE",
  };
};

const approveNode = async ({
  adminUid,
  nodeId,
}: {
  adminUid: string;
  nodeId: string;
}) => {
  const node = await engineRepository.getNode(nodeId);
  if (!node) throw new NotFoundError("Node not found");
  const now = new Date().toISOString();
  await engineRepository.upsertNode(nodeId, {
    status: "ONLINE",
    approvedAt: now,
    approvedBy: adminUid,
  });
  const engines = await engineRepository.listEngines();
  for (const engine of engines) {
    if (engine.nodeId === nodeId) {
      await engineRepository.touchEngine(engine.id, {status: "ONLINE"});
    }
  }
  await auditService.record({
    adminUid,
    action: "ENGINE_NODE_APPROVED",
    targetType: "ENGINE_NODE",
    targetId: nodeId,
    targetLabel: node.label,
    after: {status: "ONLINE"},
  });
  return {updated: 1};
};

const revokeNode = async ({
  adminUid,
  nodeId,
}: {
  adminUid: string;
  nodeId: string;
}) => {
  const node = await engineRepository.getNode(nodeId);
  if (!node) throw new NotFoundError("Node not found");
  await engineRepository.upsertNode(nodeId, {status: "REVOKED"});
  const engines = await engineRepository.listEngines();
  for (const engine of engines) {
    if (engine.nodeId === nodeId) {
      await engineRepository.touchEngine(engine.id, {status: "OFFLINE"});
    }
  }
  await auditService.record({
    adminUid,
    action: "ENGINE_NODE_REVOKED",
    targetType: "ENGINE_NODE",
    targetId: nodeId,
    targetLabel: node.label,
    after: {status: "REVOKED"},
  });
  return {updated: 1};
};

const overview = async () => {
  const [nodes, engines, pending] = await Promise.all([
    engineRepository.listNodes(),
    engineRepository.listEngines(),
    engineRepository.listPendingNodes(),
  ]);
  return {
    nodes: nodes.map(publicNode),
    engines,
    pending: pending.map(publicNode),
  };
};

const createAdminCommand = async ({
  adminUid,
  engineId,
  action,
  payload,
}: {
  adminUid: string;
  engineId: string;
  action: string;
  payload?: Record<string, unknown>;
}) => {
  if (!NODE_ACTIONS.has(action)) {
    throw new ValidationError("Unsupported engine command");
  }
  const engine = await engineRepository.getEngine(engineId);
  if (!engine) throw new NotFoundError("Engine not found");
  if (engine.control !== "AGENT" || !engine.nodeId) {
    throw new ValidationError("This engine is controlled by GCP");
  }
  const node = await engineRepository.getNode(engine.nodeId);
  if (!node) throw new NotFoundError("Node not found");
  if (node.status !== "ONLINE") {
    throw new ValidationError("Node is not online or approved");
  }
  const command = await engineRepository.createCommand({
    nodeId: engine.nodeId,
    action,
    payload: payload ?? {},
    requestedBy: adminUid,
    expiresAt: new Date(Date.now() + 2 * 60 * 1000).toISOString(),
  });
  await auditService.record({
    adminUid,
    action: "ENGINE_COMMAND",
    targetType: "ENGINE",
    targetId: engineId,
    targetLabel: engine.kind,
    after: {action, commandId: command.id},
  });
  return command;
};

const claimCommand = async ({
  nodeId,
  secret,
}: {
  nodeId: string;
  secret: string;
}) => {
  const node = await verifyNode(nodeId, secret);
  if (node.status !== "ONLINE") {
    return {command: null, approved: false};
  }
  const command = await engineRepository.claimCommand(nodeId);
  return {command, approved: true};
};

const completeCommand = async ({
  nodeId,
  secret,
  commandId,
  result,
  error,
}: {
  nodeId: string;
  secret: string;
  commandId: string;
  result?: Record<string, unknown> | null;
  error?: string | null;
}) => {
  await verifyNode(nodeId, secret);
  const command = await engineRepository.getCommand(commandId);
  if (!command || command.nodeId !== nodeId) {
    throw new NotFoundError("Command not found");
  }
  let payload = result ?? null;
  if (
    (command.action === "RADIO_LOGS" || command.action === "VALHALLA_LOGS") &&
    result &&
    typeof result.text === "string"
  ) {
    const log = await engineRepository.saveLog({
      engineId: String(command.payload.engineId ?? ""),
      nodeId,
      service: String(command.payload.service ?? "radio"),
      lines: Number(command.payload.lines ?? 500),
      since: String(command.payload.since ?? "1h"),
      severity: typeof command.payload.severity === "string" ?
        command.payload.severity :
        null,
      text: result.text.slice(0, 512 * 1024),
      requestedBy: command.requestedBy,
    });
    payload = {...result, logId: log.id};
  }
  await engineRepository.completeCommand(
    commandId,
    payload,
    error ?? null,
  );
  return {updated: 1};
};

const listCommands = async (engineId: string) => {
  const engine = await engineRepository.getEngine(engineId);
  if (!engine) throw new NotFoundError("Engine not found");
  if (!engine.nodeId) return [];
  return engineRepository.listCommands(engine.nodeId);
};

const requestLogs = async ({
  adminUid,
  engineId,
  service,
  lines,
  since,
  severity,
}: {
  adminUid: string;
  engineId: string;
  service?: string;
  lines?: number;
  since?: string;
  severity?: string;
}) => {
  const engine = await engineRepository.getEngine(engineId);
  if (!engine) throw new NotFoundError("Engine not found");
  if (engine.control !== "AGENT") {
    throw new ValidationError("Cloud Run logs use the Cloud Logging adapter");
  }
  return createAdminCommand({
    adminUid,
    engineId,
    action: engine.kind === "ROUTING" ? "VALHALLA_LOGS" : "RADIO_LOGS",
    payload: {
      engineId,
      service: service ?? (engine.kind === "ROUTING" ? "valhalla" : "radio"),
      lines: Math.min(Math.max(lines ?? 500, 1), 2000),
      since: since ?? "1h",
      severity: severity ?? "",
    },
  });
};

const downloadLog = async ({
  adminUid,
  logId,
}: {
  adminUid: string;
  logId: string;
}) => {
  const log = await engineRepository.getLog(logId);
  if (!log) throw new NotFoundError("Log not found");
  if (Date.parse(log.expiresAt) <= Date.now()) {
    throw new NotFoundError("Log expired");
  }
  await auditService.record({
    adminUid,
    action: "ENGINE_LOG_DOWNLOADED",
    targetType: "ENGINE_LOG",
    targetId: logId,
    targetLabel: log.engineId,
  });
  return log;
};

const listLogs = async (engineId: string) =>
  engineRepository.listLogs(engineId);

export {
  registerEngine,
  deregisterEngine,
  registerNode,
  deregisterNode,
  heartbeat,
  approveNode,
  revokeNode,
  overview,
  createAdminCommand,
  claimCommand,
  completeCommand,
  listCommands,
  requestLogs,
  downloadLog,
  listLogs,
};
