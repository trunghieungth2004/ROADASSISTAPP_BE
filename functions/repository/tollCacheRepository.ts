import {db} from "../config/firebase";
import type {TollQuote} from "../service/toll/types";

interface TollCacheEntry extends TollQuote {
  expiresAt?: string;
}

const isExpired = (expiresAt: string | undefined): boolean => {
  if (expiresAt === undefined) return true;
  const value = Date.parse(expiresAt);
  return Number.isNaN(value) || value <= Date.now();
};

const find = async (key: string): Promise<TollQuote | null> => {
  const doc = await db.collection("toll_quotes").doc(key).get();
  if (!doc.exists) return null;
  const entry = doc.data() as TollCacheEntry | undefined;
  if (!entry || isExpired(entry.expiresAt)) return null;
  const quote = {...entry};
  delete quote.expiresAt;
  return quote;
};

const save = async (
  key: string,
  quote: TollQuote,
  ttlSeconds: number,
): Promise<void> => {
  const expiresAt = new Date(Date.now() + ttlSeconds * 1000).toISOString();
  await db
    .collection("toll_quotes")
    .doc(key)
    .set({...quote, expiresAt});
};

const deleteExpired = async (): Promise<number> => {
  const now = new Date().toISOString();
  let deleted = 0;
  for (;;) {
    const snapshot = await db
      .collection("toll_quotes")
      .where("expiresAt", "<=", now)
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

export {find, save, deleteExpired, isExpired};
