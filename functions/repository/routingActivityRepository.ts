import {randomUUID} from "crypto";
import {db} from "../config/firebase";

const COLLECTION = "routing_requests";
const DOCUMENT = "recent";
const MAX_ROUTES = 30;

type RouteEntry = {
  id?: string;
  createdAt?: string;
  lastSeenAt?: string;
  hits?: number;
  signature?: string;
  cached?: boolean;
  [key: string]: unknown;
};

const isRouteEntry = (value: unknown): value is RouteEntry =>
  typeof value === "object" &&
  value !== null &&
  typeof (value as RouteEntry).signature === "string";

const signatureOf = (entry: RouteEntry): string =>
  JSON.stringify({
    origin: entry.origin,
    destination: entry.destination,
    stops: entry.stops,
    width: entry.width,
    costing: entry.costing,
  });

const mergeEntries = (
  items: RouteEntry[],
  entry: RouteEntry,
  now: string,
): RouteEntry[] => {
  const signature = signatureOf(entry);
  if (entry.cached === true) {
    const index = items.findIndex((item) => item.signature === signature);
    if (index >= 0) {
      const hit = items[index];
      return [
        {
          ...hit,
          cached: true,
          hits: (hit.hits ?? 1) + 1,
          lastSeenAt: now,
        },
        ...items.slice(0, index),
        ...items.slice(index + 1),
      ].slice(0, MAX_ROUTES);
    }
  }
  return [
    {
      ...entry,
      id: randomUUID(),
      createdAt: now,
      lastSeenAt: now,
      hits: 1,
      signature,
    },
    ...items,
  ].slice(0, MAX_ROUTES);
};

const record = async (entry: RouteEntry): Promise<void> => {
  const now = new Date().toISOString();
  const ref = db.collection(COLLECTION).doc(DOCUMENT);
  await db.runTransaction(async (transaction) => {
    const snapshot = await transaction.get(ref);
    const stored = snapshot.exists ? snapshot.data() : null;
    const items = Array.isArray(stored?.items) ?
      stored.items.filter(isRouteEntry) :
      [];
    transaction.set(ref, {
      items: mergeEntries(items, entry, now),
      updatedAt: now,
    });
  });
};

const listRecent = async (
  limit = MAX_ROUTES,
): Promise<Record<string, unknown>[]> => {
  const doc = await db.collection(COLLECTION).doc(DOCUMENT).get();
  if (!doc.exists) return [];
  const stored = doc.data() ?? {};
  const items = Array.isArray(stored.items) ? stored.items : [];
  const capped = Math.max(1, Math.min(limit, MAX_ROUTES));
  return items
    .filter(isRouteEntry)
    .slice(0, capped)
    .map((item) => {
      const copy: Record<string, unknown> = {...item};
      delete copy.signature;
      return copy;
    });
};

export {record, listRecent, mergeEntries, MAX_ROUTES};
