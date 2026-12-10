import {db, FieldValue, Timestamp} from "../config/firebase";
import {STATUS_FLAGS} from "../constants/status";
import {
  boundsForRadiusMeters,
  cellsCoveringBounds,
  encodeGeohash,
} from "../utils/geo";
import {
  reconcilePoints,
} from "../utils/points";

export interface FlagRecord {
  id: string;
  type: string;
  status: string;
  severity?: string | null;
  geoHash: string;
  lat: number;
  lng: number;
  voteCount: number;
  voters?: string[];
  votes?: Record<string, number>;
  radiusMeters?: number;
  ttlExpiresAt: Date;
  reporterUid: string;
  pointsAwarded?: number;
  photoUrls?: string[];
  source?: string | null;
  sourceDetail?: Record<string, unknown> | null;
  confidence?: number | null;
  lastSeenAt?: string | null;
  mentionCount?: number | null;
  [key: string]: unknown;
}

const RULE_OF_THREE = 3;

const findAll = async (limit = 100): Promise<FlagRecord[]> => {
  const snapshot = await db
    .collection("flags")
    .orderBy("createdAt", "desc")
    .limit(limit)
    .get();
  const results: FlagRecord[] = [];
  snapshot.forEach((doc) =>
    results.push({id: doc.id, ...doc.data()} as FlagRecord),
  );
  return results;
};

const findSince = async (
  since: string,
  limit = 5000,
): Promise<FlagRecord[]> => {
  const snapshot = await db
    .collection("flags")
    .where("createdAt", ">=", since)
    .orderBy("createdAt", "desc")
    .limit(limit)
    .get();
  const results: FlagRecord[] = [];
  snapshot.forEach((doc) =>
    results.push({id: doc.id, ...doc.data()} as FlagRecord),
  );
  return results;
};

const findById = async (flagId: string): Promise<FlagRecord | null> => {
  const doc = await db.collection("flags").doc(flagId).get();
  if (!doc.exists) return null;
  return {id: doc.id, ...doc.data()} as FlagRecord;
};

const findByReporterUid = async (uid: string): Promise<FlagRecord[]> => {
  const snapshot = await db
    .collection("flags")
    .where("reporterUid", "==", uid)
    .orderBy("createdAt", "desc")
    .get();
  const results: FlagRecord[] = [];
  snapshot.forEach((doc) =>
    results.push({id: doc.id, ...doc.data()} as FlagRecord),
  );
  return results;
};

const findRadioRecent = async (limit = 200): Promise<FlagRecord[]> => {
  const snapshot = await db
    .collection("flags")
    .where("source", "==", "RADIO")
    .limit(limit)
    .get();
  const results: FlagRecord[] = [];
  snapshot.forEach((doc) =>
    results.push({id: doc.id, ...doc.data()} as FlagRecord),
  );
  return results;
};

const findByGeohashPrefixes = async (
  prefixes: string[],
): Promise<FlagRecord[]> => {
  const IN_CHUNK_SIZE = 30;
  const results: FlagRecord[] = [];
  for (let i = 0; i < prefixes.length; i += IN_CHUNK_SIZE) {
    const chunk = prefixes.slice(i, i + IN_CHUNK_SIZE);
    const snapshot = await db
      .collection("flags")
      .where("geoCell", "in", chunk)
      .get();
    snapshot.forEach((doc) =>
      results.push({id: doc.id, ...doc.data()} as FlagRecord),
    );
  }
  return results;
};

const findActiveNear = async (
  lat: number,
  lng: number,
  radiusMeters = 1500,
): Promise<FlagRecord[]> => {
  const cells = cellsCoveringBounds(
    boundsForRadiusMeters(lat, lng, radiusMeters),
    5,
  );
  return await findByGeohashPrefixes(cells);
};

const findRadioNear = async (
  lat: number,
  lng: number,
  radiusMeters = 1500,
): Promise<FlagRecord[]> => {
  const flags = await findActiveNear(lat, lng, radiusMeters);
  return flags.filter((flag) => flag.source === "RADIO");
};

const countRadioSince = async (
  sinceIso: string,
  type?: string,
): Promise<number> => {
  let query = db
    .collection("flags")
    .where("source", "==", "RADIO")
    .where("createdAt", ">=", sinceIso);
  if (type !== undefined) {
    query = query.where("type", "==", type);
  }
  const snapshot = await query.count().get();
  return snapshot.data().count;
};

const create = async (data: {
  type: string;
  severity?: string;
  lat: number;
  lng: number;
  reporterUid: string;
  ttlMs: number;
  trustScore: number;
  radiusMeters?: number;
  note?: string;
  photoUrls?: string[];
  status?: string;
  source?: string;
  sourceDetail?: Record<string, unknown>;
  confidence?: number;
  lastSeenAt?: string;
  mentionCount?: number;
}): Promise<FlagRecord> => {
  const ref = db.collection("flags").doc();
  const geoHash = encodeGeohash(data.lat, data.lng, 7);
  const ttlExpiresAt = new Date(Date.now() + data.ttlMs);
  const doc = {
    id: ref.id,
    type: data.type,
    status: data.status ?? STATUS_FLAGS.SUGGESTED,
    ...(data.severity !== undefined ? {severity: data.severity} : {}),
    geoHash,
    geoCell: encodeGeohash(data.lat, data.lng, 5),
    lat: data.lat,
    lng: data.lng,
    voteCount: 0,
    radiusMeters: data.radiusMeters ?? null,
    reporterUid: data.reporterUid,
    note: data.note ?? null,
    photoUrls: data.photoUrls ?? [],
    createdAt: new Date().toISOString(),
    ttlExpiresAt: Timestamp.fromDate(ttlExpiresAt),
    reporterTrust: data.trustScore,
    ...(data.source !== undefined ? {source: data.source} : {}),
    ...(data.sourceDetail !== undefined ?
      {sourceDetail: data.sourceDetail} :
      {}),
    ...(data.confidence !== undefined ?
      {confidence: data.confidence} :
      {}),
    ...(data.lastSeenAt !== undefined ?
      {lastSeenAt: data.lastSeenAt} :
      {}),
    ...(data.mentionCount !== undefined ?
      {mentionCount: data.mentionCount} :
      {}),
  };
  await ref.set(doc);
  return doc as unknown as FlagRecord;
};

const touchRadio = async (
  flagId: string,
  ttlMs: number,
): Promise<void> => {
  await db.collection("flags").doc(flagId).update({
    lastSeenAt: new Date().toISOString(),
    mentionCount: FieldValue.increment(1),
    ttlExpiresAt: Timestamp.fromDate(new Date(Date.now() + ttlMs)),
  });
};

type RadioMention = {
  station?: string;
  frequency?: string;
  heardAt?: string;
  segment?: string;
  confidence?: number;
  type?: string;
  quote?: string;
  matchedLabel?: string | null;
};

const mergeRadioMention = async (
  flagId: string,
  data: {
    ttlMs: number;
    confidence?: number;
    mention: RadioMention;
    type?: string;
    severity?: string | null;
    radiusMeters?: number;
    status?: string;
  },
): Promise<FlagRecord | null> => {
  const ref = db.collection("flags").doc(flagId);
  return db.runTransaction(async (tx) => {
    const snap = await tx.get(ref);
    if (!snap.exists) return null;
    const existing = {id: snap.id, ...snap.data()} as FlagRecord;
    const detail: Record<string, unknown> = (
      typeof existing.sourceDetail === "object" &&
      existing.sourceDetail !== null
    ) ? existing.sourceDetail : {};
    const existingMentions = Array.isArray(detail.mentions) ?
      detail.mentions.filter(
        (item): item is RadioMention =>
          typeof item === "object" && item !== null,
      ) :
      [];
    const mentions = [...existingMentions, data.mention].slice(-20);
    const stations = Array.from(new Set(
      mentions
        .map((item) => item.station)
        .filter((value): value is string => typeof value === "string"),
    ));
    const types = Array.from(new Set(
      mentions
        .map((item) => item.type)
        .filter((value): value is string => typeof value === "string"),
    ));
    const confidence = Math.max(
      typeof existing.confidence === "number" ? existing.confidence : 0,
      data.confidence ?? 0,
    );
    const update: Record<string, unknown> = {
      lastSeenAt: new Date().toISOString(),
      mentionCount: (typeof existing.mentionCount === "number" ?
        existing.mentionCount :
        0) + 1,
      ttlExpiresAt: Timestamp.fromDate(new Date(Date.now() + data.ttlMs)),
      confidence,
      radioLastSeenAt: new Date().toISOString(),
      radioMentionCount: (typeof existing.radioMentionCount === "number" ?
        existing.radioMentionCount :
        0) + 1,
      ...(data.status !== undefined &&
      existing.status === STATUS_FLAGS.SUGGESTED ?
        {status: data.status} :
        {}),
      sourceDetail: {
        ...detail,
        mentions,
        stations,
        sourceCount: stations.length,
        types,
      },
      ...(data.type !== undefined ? {type: data.type} : {}),
      ...(data.severity !== undefined ? {severity: data.severity} : {}),
      ...(data.radiusMeters !== undefined ?
        {radiusMeters: data.radiusMeters} :
        {}),
    };
    tx.update(ref, update);
    return {...existing, ...update} as FlagRecord;
  });
};

const requestRadioClear = async (
  flagId: string,
  source: string,
  ttlMs: number,
): Promise<void> => {
  await db.collection("flags").doc(flagId).update({
    clearRequestedAt: new Date().toISOString(),
    clearRequestedBy: source,
    ttlExpiresAt: Timestamp.fromDate(new Date(Date.now() + ttlMs)),
  });
};

const incrementVote = async (flagId: string): Promise<void> => {
  await db
    .collection("flags")
    .doc(flagId)
    .update({voteCount: FieldValue.increment(1)});
};

const castVote = async (
  flagId: string,
  uid: string,
  weight: number,
): Promise<{flag: FlagRecord; duplicate: boolean} | null> => {
  const cast = await castSignedVote(flagId, uid, weight);
  if (!cast) return null;
  return {flag: cast.flag, duplicate: cast.duplicate};
};

const castSignedVote = async (
  flagId: string,
  uid: string,
  signedWeight: number,
): Promise<{
  flag: FlagRecord;
  duplicate: boolean;
  direction: "up" | "down";
} | null> => {
  const ref = db.collection("flags").doc(flagId);
  return db.runTransaction(async (tx) => {
    const snap = await tx.get(ref);
    if (!snap.exists) return null;
    const data = {id: snap.id, ...(snap.data() ?? {})} as FlagRecord;
    const weight = Math.abs(signedWeight);
    const direction = signedWeight >= 0 ? "up" : "down";
    const stored =
      data.votes !== undefined && data.votes !== null ?
        (data.votes as Record<string, number>) :
        {};
    const legacyVoters = Array.isArray(data.voters) ?
      (data.voters as string[]) :
      [];
    const current =
      uid in stored ? stored[uid] : legacyVoters.includes(uid) ? weight : 0;
    const next = direction === "up" ? weight : -weight;
    if (current === next) return {flag: data, duplicate: true, direction};
    const votes = {...stored, [uid]: next};
    const voteCount = (data.voteCount ?? 0) + (next - current);
    tx.update(ref, {
      votes,
      voteCount,
      voters:
        direction === "up" ?
          FieldValue.arrayUnion(uid) :
          FieldValue.arrayRemove(uid),
    });
    return {
      flag: {
        ...data,
        votes,
        voters:
          direction === "up" ?
            Array.from(new Set([...legacyVoters, uid])) :
            legacyVoters.filter((voter) => voter !== uid),
        voteCount,
      },
      duplicate: false,
      direction,
    };
  });
};

const updateStatus = async (flagId: string, status: string): Promise<void> => {
  await db.collection("flags").doc(flagId).update({status});
};

const reconcileReporterAward = async (flagId: string): Promise<void> => {
  await db.runTransaction(async (tx) => {
    const flagRef = db.collection("flags").doc(flagId);
    const snap = await tx.get(flagRef);
    if (!snap.exists) return;
    const flag = {id: snap.id, ...snap.data()} as FlagRecord;
    const reporterUid = flag.reporterUid as string | undefined;
    if (!reporterUid) return;
    const prev = typeof flag.pointsAwarded === "number" ?
      flag.pointsAwarded :
      0;
    const votes = flag.votes as Record<string, number> | undefined;
    const {earned, delta} = reconcilePoints(
      votes,
      flag.status,
      prev,
    );
    if (delta === 0) {
      if (flag.pointsAwarded === undefined) {
        tx.update(flagRef, {pointsAwarded: earned});
      }
      return;
    }
    const userRef = db.collection("users").doc(reporterUid);
    const userSnap = await tx.get(userRef);
    if (!userSnap.exists) return;
    const data = userSnap.data() ?? {};
    const current = typeof data.points === "number" ? data.points : 0;
    tx.update(flagRef, {pointsAwarded: earned});
    tx.update(userRef, {points: Math.max(0, current + delta)});
  });
};

const deleteById = async (flagId: string): Promise<void> => {
  await db.collection("flags").doc(flagId).delete();
};

const ACTIVE_STATUSES = [
  STATUS_FLAGS.SUGGESTED,
  STATUS_FLAGS.CONFIRMED,
  STATUS_FLAGS.LOCKED,
];

const findIngest = async (key: string): Promise<string | null> => {
  const snap = await db.collection("radio_ingest").doc(key).get();
  if (!snap.exists) return null;
  const data = snap.data() ?? {};
  const expiresAt = data.expiresAt;
  if (expiresAt instanceof Timestamp && expiresAt.toMillis() <= Date.now()) {
    return null;
  }
  return typeof data.flagId === "string" ? data.flagId : null;
};

const saveIngest = async (
  key: string,
  flagId: string,
  ttlMs = 48 * 60 * 60 * 1000,
): Promise<void> => {
  await db.collection("radio_ingest").doc(key).set({
    flagId,
    createdAt: new Date().toISOString(),
    expiresAt: Timestamp.fromDate(new Date(Date.now() + ttlMs)),
  });
};

const findExpired = async (): Promise<FlagRecord[]> => {
  const snapshot = await db
    .collection("flags")
    .where("status", "in", ACTIVE_STATUSES)
    .where("ttlExpiresAt", "<=", Timestamp.fromDate(new Date()))
    .get();
  const results: FlagRecord[] = [];
  snapshot.forEach((doc) =>
    results.push({id: doc.id, ...doc.data()} as FlagRecord),
  );
  return results;
};

const findStaleFlags = async (
  beforeIso: string,
  limit = 200,
): Promise<FlagRecord[]> => {
  const snapshot = await db
    .collection("flags")
    .where(
      "status",
      "in",
      [STATUS_FLAGS.EXPIRED, STATUS_FLAGS.REJECTED],
    )
    .where("createdAt", "<=", beforeIso)
    .limit(limit)
    .get();
  const results: FlagRecord[] = [];
  snapshot.forEach((doc) =>
    results.push({id: doc.id, ...doc.data()} as FlagRecord),
  );
  return results;
};

const archiveAndDelete = async (flag: FlagRecord): Promise<void> => {
  const batch = db.batch();
  batch.set(db.collection("flags_archive").doc(flag.id), {
    ...flag,
    archivedAt: new Date().toISOString(),
  });
  batch.delete(db.collection("flags").doc(flag.id));
  await batch.commit();
};

export {
  findAll,
  findSince,
  findById,
  findByReporterUid,
  findRadioRecent,
  findActiveNear,
  findRadioNear,
  countRadioSince,
  findByGeohashPrefixes,
  create,
  touchRadio,
  mergeRadioMention,
  requestRadioClear,
  findIngest,
  saveIngest,
  incrementVote,
  castVote,
  castSignedVote,
  updateStatus,
  reconcileReporterAward,
  deleteById,
  findExpired,
  findStaleFlags,
  archiveAndDelete,
  RULE_OF_THREE,
};
