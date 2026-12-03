import {db} from "../config/firebase";

export type EngineKind = "ROUTING" | "RADIO";
export type EngineHosting =
  | "CLOUD_RUN"
  | "CLOUD_VM"
  | "LOCAL_DEV"
  | "LOCAL_PI";
export type EngineControl = "GCP" | "AGENT";
export type NodeStatus = "PENDING" | "ONLINE" | "OFFLINE" | "REVOKED";
export type CommandStatus =
  | "PENDING"
  | "RUNNING"
  | "SUCCEEDED"
  | "FAILED"
  | "EXPIRED";

export type EngineNode = {
  id: string;
  label: string;
  hosting: EngineHosting;
  status: NodeStatus;
  agentVersion: string;
  secretHash: string;
  capabilities: string[];
  metrics: Record<string, unknown>;
  approvedAt?: string | null;
  approvedBy?: string | null;
  lastHeartbeat?: string | null;
  createdAt: string;
  updatedAt: string;
};

export type EngineRecord = {
  id: string;
  kind: EngineKind;
  hosting: EngineHosting;
  control: EngineControl;
  nodeId?: string | null;
  status: string;
  url?: string | null;
  service?: string | null;
  region?: string | null;
  image?: string | null;
  version?: string | null;
  model?: string | null;
  capabilities?: string[];
  lastRegisteredAt?: string | null;
  lastHeartbeat?: string | null;
  createdAt: string;
  updatedAt: string;
};

export type NodeCommand = {
  id: string;
  nodeId: string;
  action: string;
  payload: Record<string, unknown>;
  status: CommandStatus;
  requestedBy: string;
  requestedAt: string;
  startedAt?: string | null;
  completedAt?: string | null;
  expiresAt: string;
  result?: Record<string, unknown> | null;
  error?: string | null;
};

export type EngineLog = {
  id: string;
  engineId: string;
  nodeId?: string | null;
  service: string;
  lines: number;
  since: string;
  severity?: string | null;
  text: string;
  requestedBy: string;
  createdAt: string;
  expiresAt: string;
};

const nodeCollection = () => db.collection("engine_nodes");
const engineCollection = () => db.collection("engines");
const commandCollection = () => db.collection("engine_commands");
const logCollection = () => db.collection("engine_logs");

const toRecord = <T>(doc: FirebaseFirestore.DocumentSnapshot): T => ({
  id: doc.id,
  ...(doc.data() ?? {}),
}) as T;

const listNodes = async (): Promise<EngineNode[]> => {
  const snapshot = await nodeCollection().orderBy("label").get();
  return snapshot.docs.map((doc) => toRecord<EngineNode>(doc));
};

const getNode = async (nodeId: string): Promise<EngineNode | null> => {
  const doc = await nodeCollection().doc(nodeId).get();
  return doc.exists ? toRecord<EngineNode>(doc) : null;
};

const upsertNode = async (
  nodeId: string,
  data: Partial<EngineNode>,
): Promise<EngineNode> => {
  const now = new Date().toISOString();
  const ref = nodeCollection().doc(nodeId);
  const current = await ref.get();
  await ref.set(
    {
      ...data,
      ...(current.exists ? {} : {createdAt: now}),
      updatedAt: now,
    },
    {merge: true},
  );
  const saved = await ref.get();
  return toRecord<EngineNode>(saved);
};

const listPendingNodes = async (): Promise<EngineNode[]> => {
  const snapshot = await nodeCollection()
    .where("status", "==", "PENDING")
    .get();
  return snapshot.docs.map((doc) => toRecord<EngineNode>(doc));
};

const listEngines = async (): Promise<EngineRecord[]> => {
  const snapshot = await engineCollection().orderBy("kind").get();
  return snapshot.docs.map((doc) => toRecord<EngineRecord>(doc));
};

const getEngine = async (engineId: string): Promise<EngineRecord | null> => {
  const doc = await engineCollection().doc(engineId).get();
  return doc.exists ? toRecord<EngineRecord>(doc) : null;
};

const upsertEngine = async (
  engineId: string,
  data: Partial<EngineRecord>,
): Promise<EngineRecord> => {
  const now = new Date().toISOString();
  const ref = engineCollection().doc(engineId);
  const current = await ref.get();
  await ref.set(
    {
      ...data,
      ...(current.exists ? {} : {createdAt: now}),
      updatedAt: now,
    },
    {merge: true},
  );
  const saved = await ref.get();
  return toRecord<EngineRecord>(saved);
};

const deleteEngine = async (engineId: string): Promise<void> => {
  await engineCollection().doc(engineId).delete();
};

const deleteNode = async (nodeId: string): Promise<void> => {
  await nodeCollection().doc(nodeId).delete();
};

const deleteEnginesByNode = async (nodeId: string): Promise<number> => {
  const snapshot = await engineCollection()
    .where("nodeId", "==", nodeId)
    .get();
  if (snapshot.empty) return 0;
  const batch = db.batch();
  snapshot.forEach((doc) => batch.delete(doc.ref));
  await batch.commit();
  return snapshot.size;
};

const createCommand = async (data: {
  nodeId: string;
  action: string;
  payload: Record<string, unknown>;
  requestedBy: string;
  expiresAt: string;
}): Promise<NodeCommand> => {
  const now = new Date().toISOString();
  const ref = commandCollection().doc();
  const doc = {
    id: ref.id,
    nodeId: data.nodeId,
    action: data.action,
    payload: data.payload,
    status: "PENDING",
    requestedBy: data.requestedBy,
    requestedAt: now,
    expiresAt: data.expiresAt,
  };
  await ref.set(doc);
  return doc as NodeCommand;
};

const claimCommand = async (nodeId: string): Promise<NodeCommand | null> => {
  const now = new Date().toISOString();
  const snapshot = await commandCollection()
    .where("nodeId", "==", nodeId)
    .where("status", "==", "PENDING")
    .orderBy("requestedAt")
    .limit(1)
    .get();
  if (snapshot.empty) return null;
  const doc = snapshot.docs[0];
  const command = toRecord<NodeCommand>(doc);
  if (Date.parse(command.expiresAt) <= Date.now()) {
    await doc.ref.update({status: "EXPIRED", completedAt: now});
    return null;
  }
  await doc.ref.update({status: "RUNNING", startedAt: now});
  return {...command, status: "RUNNING", startedAt: now};
};

const completeCommand = async (
  commandId: string,
  result: Record<string, unknown> | null,
  error: string | null,
): Promise<void> => {
  await commandCollection().doc(commandId).update({
    status: error === null ? "SUCCEEDED" : "FAILED",
    result,
    error,
    completedAt: new Date().toISOString(),
  });
};

const getCommand = async (commandId: string): Promise<NodeCommand | null> => {
  const doc = await commandCollection().doc(commandId).get();
  return doc.exists ? toRecord<NodeCommand>(doc) : null;
};

const listCommands = async (
  nodeId: string,
  limit = 50,
): Promise<NodeCommand[]> => {
  const snapshot = await commandCollection()
    .where("nodeId", "==", nodeId)
    .orderBy("requestedAt", "desc")
    .limit(limit)
    .get();
  return snapshot.docs.map((doc) => toRecord<NodeCommand>(doc));
};

const saveLog = async (data: {
  engineId: string;
  nodeId?: string | null;
  service: string;
  lines: number;
  since: string;
  severity?: string | null;
  text: string;
  requestedBy: string;
}): Promise<EngineLog> => {
  const now = new Date();
  const ref = logCollection().doc();
  const doc = {
    id: ref.id,
    engineId: data.engineId,
    nodeId: data.nodeId ?? null,
    service: data.service,
    lines: data.lines,
    since: data.since,
    severity: data.severity ?? null,
    text: data.text,
    requestedBy: data.requestedBy,
    createdAt: now.toISOString(),
    expiresAt: new Date(now.getTime() + 30 * 24 * 60 * 60 * 1000)
      .toISOString(),
  };
  await ref.set(doc);
  return doc as EngineLog;
};

const getLog = async (logId: string): Promise<EngineLog | null> => {
  const doc = await logCollection().doc(logId).get();
  return doc.exists ? toRecord<EngineLog>(doc) : null;
};

const listLogs = async (
  engineId: string,
  limit = 20,
): Promise<EngineLog[]> => {
  const snapshot = await logCollection()
    .where("engineId", "==", engineId)
    .orderBy("createdAt", "desc")
    .limit(limit)
    .get();
  return snapshot.docs.map((doc) => toRecord<EngineLog>(doc));
};

const deleteExpiredLogs = async (): Promise<number> => {
  const nowIso = new Date().toISOString();
  let deleted = 0;
  for (;;) {
    const snapshot = await logCollection()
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

const touchEngine = async (
  engineId: string,
  data: Partial<EngineRecord>,
): Promise<void> => {
  await engineCollection().doc(engineId).set(
    {...data, updatedAt: new Date().toISOString()},
    {merge: true},
  );
};

export {
  listNodes,
  getNode,
  upsertNode,
  listPendingNodes,
  listEngines,
  getEngine,
  upsertEngine,
  deleteEngine,
  deleteNode,
  deleteEnginesByNode,
  createCommand,
  claimCommand,
  completeCommand,
  getCommand,
  listCommands,
  saveLog,
  getLog,
  listLogs,
  deleteExpiredLogs,
  touchEngine,
};
