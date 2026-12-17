import * as flagRepository from "../repository/flagRepository";
import * as userRepository from "../repository/userRepository";
import * as savedRouteRepository from "../repository/savedRouteRepository";
import * as savedPlaceRepository from "../repository/savedPlaceRepository";
import {STATUS_FLAGS} from "../constants/status";
import {
  boundsForRadiusMeters,
  cellsCoveringBounds,
  haversineMeters,
} from "../utils/geo";
import * as cacheManager from "../utils/cacheManager";
import {reporterHandle} from "../utils/points";
import {deleteObjects, validatePhotoPaths} from "../utils/media";
import {FLAG_PHOTO_PREFIX} from "../constants/media";
import {effectiveRadiusMeters} from "./closureService";
import {enqueueHazardPush} from "./taskQueueService";
import * as auditService from "./auditService";

import {ConflictError, ForbiddenError, NotFoundError, ValidationError}
  from "../utils/errors";

interface FlagRecord {
  id: string;
  type: string;
  status: string;
  voteCount?: number;
  reporterTrust?: number;
  voters?: string[];
  votes?: Record<string, number>;
  photoUrls?: string[];
  alreadyVoted?: boolean;
  voteDirection?: "up" | "down" | null;
  [key: string]: unknown;
}

const NS = "flag";

const TTL_MS: Record<string, number> = {
  ACCIDENT: 60 * 60 * 1000,
  FLOOD: 6 * 60 * 60 * 1000,
  OBSTRUCTION: 3 * 60 * 60 * 1000,
  CONGESTION: 20 * 60 * 1000,
};

const CONGESTION_TTL_MS: Record<string, number> = {
  LOW: 10 * 60 * 1000,
  MEDIUM: 20 * 60 * 1000,
  HIGH: 30 * 60 * 1000,
};

const CONGESTION_RADIUS_METERS: Record<string, number> = {
  LOW: 75,
  MEDIUM: 150,
  HIGH: 250,
};

const CONSENSUS_THRESHOLD = 3;

const assertNoCoveredDestination = async ({
  userId,
  type,
  lat,
  lng,
  radiusMeters,
}: {
  userId: string;
  type: string;
  lat: number;
  lng: number;
  radiusMeters?: number;
}): Promise<void> => {
  const radius = effectiveRadiusMeters(type, radiusMeters);
  const [routes, places] = await Promise.all([
    savedRouteRepository.listByUserId(userId),
    savedPlaceRepository.listByUserId(userId),
  ]);
  const points: Array<{
    kind: string;
    label: string;
    lat: number;
    lng: number;
  }> = [];
  for (const route of routes) {
    const label =
      typeof route.name === "string" && route.name !== "" ?
        route.name :
        route.id;
    for (const end of [
      {kind: "destination", lat: route.destLat, lng: route.destLng},
      {kind: "origin", lat: route.originLat, lng: route.originLng},
    ]) {
      if (typeof end.lat === "number" && typeof end.lng === "number") {
        points.push({
          kind: `route ${end.kind}`,
          label,
          lat: end.lat,
          lng: end.lng,
        });
      }
    }
  }
  for (const place of places) {
    if (typeof place.lat === "number" && typeof place.lng === "number") {
      points.push({
        kind: "saved place",
        label: place.label,
        lat: place.lat,
        lng: place.lng,
      });
    }
  }
  for (const point of points) {
    if (haversineMeters(lat, lng, point.lat, point.lng) <= radius) {
      throw new ConflictError(
        `Flag covers your ${point.kind} "${point.label}"`,
        {kind: point.kind, label: point.label},
      );
    }
  }
};

const createFlag = async ({
  userId,
  type,
  severity,
  lat,
  lng,
  note,
  radiusMeters,
  photoUrls,
  ttlMinutes,
}: {
  userId: string;
  type: string;
  severity?: string;
  lat: number;
  lng: number;
  note?: string;
  radiusMeters?: number;
  photoUrls?: string[];
  ttlMinutes?: number;
}) => {
  const user = await userRepository.findById(userId);
  if (!user) throw new NotFoundError("User not found");
  const resolvedSeverity = type === "CONGESTION" ?
    (severity && CONGESTION_TTL_MS[severity] ? severity : "MEDIUM") :
    undefined;
  const maxTtlMinutes = type === "CONGESTION" ? 60 : 7 * 24 * 60;
  if (ttlMinutes !== undefined &&
    (!Number.isInteger(ttlMinutes) || ttlMinutes < 15 ||
      ttlMinutes > maxTtlMinutes)) {
    throw new ValidationError("Hazard duration is out of range");
  }
  const defaultTtl = type === "CONGESTION" && resolvedSeverity ?
    CONGESTION_TTL_MS[resolvedSeverity] :
    TTL_MS[type] ?? 3 * 60 * 60 * 1000;
  const ttlMs = ttlMinutes !== undefined ?
    ttlMinutes * 60 * 1000 :
    defaultTtl;
  const defaultRadius = type === "CONGESTION" && resolvedSeverity ?
    CONGESTION_RADIUS_METERS[resolvedSeverity] :
    undefined;
  const resolvedRadius = effectiveRadiusMeters(
    type,
    radiusMeters ?? defaultRadius,
  );
  await assertNoCoveredDestination({
    userId,
    type,
    lat,
    lng,
    radiusMeters: resolvedRadius,
  });
  const trustScore = (user.trustScore as number) ?? 0;
  const photoPaths = validatePhotoPaths({
    paths: photoUrls,
    ownerUid: userId,
    prefix: FLAG_PHOTO_PREFIX,
  });
  const flag = await flagRepository.create({
    type,
    severity: resolvedSeverity,
    lat,
    lng,
    reporterUid: userId,
    ttlMs,
    trustScore,
    radiusMeters: resolvedRadius,
    note,
    photoUrls: photoPaths,
  });
  cacheManager.del(NS);
  await enqueueHazardPush(flag.id, flag.type, STATUS_FLAGS.SUGGESTED);
  return flag;
};

const voteWeightFor = (_flag: FlagRecord, voterTrust?: number): number =>
  1 + ((typeof voterTrust === "number" ? voterTrust : 0) >= 50 ? 0.5 : 0);

const voteDirectionOf = (
  flag: FlagRecord,
  userId: string,
  weight: number,
): "up" | "down" | null => {
  const stored = flag.votes ?? {};
  const voters = Array.isArray(flag.voters) ? flag.voters : [];
  const current =
    userId in stored ? stored[userId] : voters.includes(userId) ? weight : 0;
  if (current > 0) return "up";
  if (current < 0) return "down";
  return null;
};

const castSignedFlagVote = async (
  flagId: string,
  userId: string,
  sign: 1 | -1,
): Promise<FlagRecord | null> => {
  const flag = await flagRepository.findById(flagId);
  if (!flag) return null;
  if ((flag.reporterUid as string) === userId) {
    throw new ForbiddenError("You cannot vote on your own report");
  }
  if (flag.status === STATUS_FLAGS.LOCKED) {
    const voter = await userRepository.findById(userId);
    const voterTrust = typeof voter?.trustScore === "number" ?
      voter.trustScore :
      undefined;
    return {
      ...flag,
      alreadyVoted: false,
      voteDirection: voteDirectionOf(
        flag,
        userId,
        voteWeightFor(flag, voterTrust),
      ),
    };
  }
  const voter = await userRepository.findById(userId);
  const voterTrust = typeof voter?.trustScore === "number" ?
    voter.trustScore :
    undefined;
  const signedWeight = voteWeightFor(flag, voterTrust) * sign;
  const cast = await flagRepository.castSignedVote(
    flagId,
    userId,
    signedWeight,
  );
  if (!cast) return null;
  if (cast.duplicate) {
    return {...cast.flag, alreadyVoted: true, voteDirection: cast.direction};
  }
  const newCount = cast.flag.voteCount as number;
  if (
    sign > 0 &&
    newCount >= CONSENSUS_THRESHOLD &&
    cast.flag.status !== STATUS_FLAGS.CONFIRMED
  ) {
    await flagRepository.updateStatus(flagId, STATUS_FLAGS.CONFIRMED);
    cacheManager.del(NS, flagId);
    await enqueueHazardPush(flagId, flag.type, STATUS_FLAGS.CONFIRMED);
    await flagRepository.reconcileReporterAward(flagId);
    return {
      ...cast.flag,
      voteCount: newCount,
      status: STATUS_FLAGS.CONFIRMED,
      alreadyVoted: false,
      voteDirection: cast.direction,
    };
  }
  if (sign < 0 && newCount <= -CONSENSUS_THRESHOLD) {
    if (cast.flag.status === STATUS_FLAGS.SUGGESTED) {
      await flagRepository.updateStatus(flagId, STATUS_FLAGS.REJECTED);
      cacheManager.del(NS, flagId);
      await flagRepository.reconcileReporterAward(flagId);
      return {
        ...cast.flag,
        voteCount: newCount,
        status: STATUS_FLAGS.REJECTED,
        alreadyVoted: false,
        voteDirection: cast.direction,
      };
    }
    if (cast.flag.status === STATUS_FLAGS.CONFIRMED) {
      await flagRepository.updateStatus(flagId, STATUS_FLAGS.SUGGESTED);
      cacheManager.del(NS, flagId);
      await flagRepository.reconcileReporterAward(flagId);
      return {
        ...cast.flag,
        voteCount: newCount,
        status: STATUS_FLAGS.SUGGESTED,
        alreadyVoted: false,
        voteDirection: cast.direction,
      };
    }
  }
  cacheManager.del(NS, flagId);
  await flagRepository.reconcileReporterAward(flagId);
  return {
    ...cast.flag,
    voteCount: newCount,
    alreadyVoted: false,
    voteDirection: cast.direction,
  };
};

const confirmFlag = async (
  flagId: string,
  userId: string,
): Promise<FlagRecord | null> => castSignedFlagVote(flagId, userId, 1);

const denyFlag = async (
  flagId: string,
  userId: string,
): Promise<FlagRecord | null> => castSignedFlagVote(flagId, userId, -1);

const stripVoters = (flag: FlagRecord): FlagRecord => {
  const rest = {...flag};
  delete rest.voters;
  delete rest.votes;
  return rest;
};

const publicSourceDetail = (
  value: unknown,
): Record<string, unknown> | null => {
  if (typeof value !== "object" || value === null) return null;
  const detail = value as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  for (const key of [
    "station",
    "frequency",
    "heardAt",
    "matchedLabel",
    "kind",
    "sourceCount",
    "types",
  ]) {
    if (detail[key] !== undefined && detail[key] !== null) {
      out[key] = detail[key];
    }
  }
  const mentions = Array.isArray(detail.mentions) ? detail.mentions : [];
  const first = mentions.find(
    (item) => typeof item === "object" && item !== null,
  ) as Record<string, unknown> | undefined;
  if (first) {
    const quote = first.quote;
    const confidence = first.confidence;
    const severity = first.severity;
    if (typeof quote === "string" && quote !== "") out.quote = quote;
    if (typeof confidence === "number") out.confidence = confidence;
    if (typeof severity === "string" && severity !== "") {
      out.severity = severity;
    }
  }
  return Object.keys(out).length > 0 ? out : null;
};

const isPastTtl = (flag: FlagRecord): boolean => {
  const ttl = flag.ttlExpiresAt as unknown;
  if (!ttl) return false;
  if (ttl instanceof Date) return ttl.getTime() <= Date.now();
  if (typeof ttl !== "object") return false;
  const toMillis = (ttl as {toMillis?: unknown}).toMillis;
  if (typeof toMillis !== "function") return false;
  return (ttl as {toMillis: () => number}).toMillis() <= Date.now();
};

const voteDirectionFor = (
  flag: FlagRecord,
  uid: string | undefined,
): "up" | "down" | null => {
  if (!uid) return null;
  const stored = flag.votes ?? {};
  if (Object.prototype.hasOwnProperty.call(stored, uid)) {
    const value = stored[uid];
    return value > 0 ? "up" : value < 0 ? "down" : null;
  }
  const voters = Array.isArray(flag.voters) ? flag.voters : [];
  return voters.includes(uid) ? "up" : null;
};

const toPublicFlag = (
  flag: FlagRecord,
  requesterUid: string | undefined,
): FlagRecord => {
  const voters = Array.isArray(flag.voters) ? flag.voters : [];
  const consensus = {
    consensusThreshold: CONSENSUS_THRESHOLD,
    confirmerCount: voters.length,
    voteDirection: voteDirectionFor(flag, requesterUid),
  };
  const pub = stripVoters(flag);
  if (pub.source === "RADIO") {
    pub.sourceDetail = publicSourceDetail(pub.sourceDetail);
    delete (pub as Partial<FlagRecord>).reporterUid;
    return {...pub, ...consensus};
  }
  const reporterUid = pub.reporterUid as string | undefined;
  if (reporterUid !== undefined && reporterUid === requesterUid) {
    return {...pub, ...consensus};
  }
  delete (pub as Partial<FlagRecord>).reporterUid;
  if (reporterUid === undefined) return {...pub, ...consensus};
  return {...pub, reporterHandle: reporterHandle(reporterUid), ...consensus};
};

const getNear = cacheManager.wrap(
  async ({
    lat,
    lng,
    radiusMeters = 2000,
    requesterUid,
  }: {
    lat: number;
    lng: number;
    radiusMeters?: number;
    requesterUid?: string;
  }) => {
    const bounds = boundsForRadiusMeters(lat, lng, radiusMeters);
    const unique = cellsCoveringBounds(bounds);
    const active = await flagRepository.findByGeohashPrefixes(unique);
    return active
      .filter(
        (f) =>
          f.status !== STATUS_FLAGS.EXPIRED &&
          f.status !== STATUS_FLAGS.REJECTED &&
          !isPastTtl(f),
      )
      .map((f) => toPublicFlag(f, requesterUid));
  },
  {
    namespace: NS,
    keyFn: ({
      lat,
      lng,
      radiusMeters,
      requesterUid,
    }: {
      lat: number;
      lng: number;
      radiusMeters?: number;
      requesterUid?: string;
    }) =>
      `${lat.toFixed(3)},${lng.toFixed(3)},${radiusMeters ?? 2000},` +
      `${requesterUid ?? "-"}`,
  },
) as unknown as (arg: {
  lat: number;
  lng: number;
  radiusMeters?: number;
  requesterUid?: string;
}) => Promise<FlagRecord[]>;

const getById = async (
  flagId: string,
  requesterUid?: string,
): Promise<FlagRecord | null> => {
  const flag = await flagRepository.findById(flagId);
  if (!flag) return null;
  if (
    flag.status === STATUS_FLAGS.EXPIRED ||
    flag.status === STATUS_FLAGS.REJECTED
  ) {
    return null;
  }
  return toPublicFlag(flag, requesterUid);
};

const getMine = async (userId: string): Promise<FlagRecord[]> => {
  const flags = await flagRepository.findByReporterUid(userId);
  return flags
    .filter(
      (f) =>
        f.status !== STATUS_FLAGS.EXPIRED &&
        f.status !== STATUS_FLAGS.REJECTED &&
        !isPastTtl(f),
    )
    .map(stripVoters);
};

const getAllFlags = async (): Promise<FlagRecord[]> => {
  const flags = await flagRepository.findAll();
  return flags.map(stripVoters);
};

const moderateFlag = async ({
  adminUid,
  flagId,
  status,
}: {
  adminUid?: string;
  flagId: string;
  status: string;
}) => {
  const flag = await flagRepository.findById(flagId);
  if (!flag) throw new NotFoundError("Flag not found");
  await flagRepository.updateStatus(flagId, status);
  await flagRepository.reconcileReporterAward(flagId);
  cacheManager.del(NS, flagId);
  cacheManager.del(NS);
  if (status === STATUS_FLAGS.CONFIRMED || status === STATUS_FLAGS.LOCKED) {
    await enqueueHazardPush(flagId, flag.type, status);
  }
  if (adminUid !== undefined) {
    await auditService.record({
      adminUid,
      action: "FLAG_MODERATED",
      category: "CONTENT",
      targetType: "FLAG",
      targetId: flagId,
      targetLabel: String(flag.type ?? flagId),
      before: {status: flag.status},
      after: {status},
    });
  }
  return {updated: 1};
};

const unflagFlag = async ({
  flagId,
  userId,
}: {
  flagId: string;
  userId: string;
}) => {
  const flag = await flagRepository.findById(flagId);
  if (!flag) return null;
  if (
    flag.status === STATUS_FLAGS.EXPIRED ||
    flag.status === STATUS_FLAGS.REJECTED
  ) {
    return null;
  }
  if (flag.status === STATUS_FLAGS.LOCKED) {
    throw new ValidationError(
      "Locked flags can only be removed by an administrator",
    );
  }
  if ((flag.reporterUid as string) !== userId) {
    throw new ForbiddenError("Only the reporter can unflag this report");
  }
  await flagRepository.deleteById(flagId);
  await deleteObjects(flag.photoUrls ?? []);
  cacheManager.del(NS, flagId);
  cacheManager.del(NS);
  await enqueueHazardPush(flag.id, flag.type, "REMOVED", {
    type: flag.type,
    lat: flag.lat as number,
    lng: flag.lng as number,
    radiusMeters: effectiveRadiusMeters(
      flag.type,
      flag.radiusMeters as number | null | undefined,
    ),
    removed: true,
  });
  return {unflagged: 1};
};

const archiveExpiredFlags = async (
  days = Number(process.env.FLAG_ARCHIVE_DAYS ?? 90),
  limit = 200,
): Promise<number> => {
  const windowDays = Number.isFinite(days) && days > 0 ? days : 90;
  const cutoff = new Date(
    Date.now() - windowDays * 24 * 60 * 60 * 1000,
  ).toISOString();
  const flags = await flagRepository.findStaleFlags(cutoff, limit);
  let archived = 0;
  for (const flag of flags) {
    await deleteObjects(flag.photoUrls ?? []);
    await flagRepository.archiveAndDelete(flag);
    cacheManager.del(NS, flag.id);
    archived += 1;
  }
  if (archived > 0) {
    cacheManager.del(NS);
  }
  return archived;
};

const expireFlags = async (adminUid?: string): Promise<number> => {
  const expired = await flagRepository.findExpired();
  for (const flag of expired) {
    await flagRepository.updateStatus(flag.id, STATUS_FLAGS.EXPIRED);
    await deleteObjects(flag.photoUrls ?? []);
    await flagRepository.reconcileReporterAward(flag.id);
    if (flag.clearRequestedAt) {
      await enqueueHazardPush(
        flag.id,
        String(flag.type ?? "OBSTRUCTION"),
        "REMOVED",
        {
          type: flag.type,
          lat: flag.lat,
          lng: flag.lng,
          radiusMeters: effectiveRadiusMeters(
            String(flag.type ?? "OBSTRUCTION"),
            flag.radiusMeters as number | null | undefined,
          ),
          removed: true,
        },
      );
    }
    cacheManager.del(NS, flag.id);
    if (adminUid !== undefined) {
      await auditService.record({
        adminUid,
        action: "FLAG_EXPIRED",
        category: "CONTENT",
        targetType: "FLAG",
        targetId: flag.id,
        targetLabel: String(flag.type ?? flag.id),
        before: {status: flag.status},
        after: {status: STATUS_FLAGS.EXPIRED},
      });
    }
  }
  return expired.length;
};

export {
  createFlag,
  confirmFlag,
  denyFlag,
  getNear,
  getById,
  getMine,
  getAllFlags,
  moderateFlag,
  unflagFlag,
  expireFlags,
  archiveExpiredFlags,
  ValidationError,
  ConflictError,
  ForbiddenError,
  NotFoundError,
};

export {
  POINTS_PER_UPVOTE,
  POINTS_PER_DOWNVOTE,
  POINTS_PER_CONFIRMED,
  reconcilePoints,
} from "../utils/points";
