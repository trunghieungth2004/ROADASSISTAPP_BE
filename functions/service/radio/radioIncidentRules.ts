import {containsTerm, normalise} from "./radioText";

const COLLISION_TERMS = [
  "va cham",
  "va quet",
  "tong vao",
  "tong nhau",
  "tong lien hoan",
  "lat xe",
  "tai nan",
  "dung do",
];
const BREAKDOWN_TERMS = [
  "gap su co",
  "chet may",
  "xe hong",
  "bi hong",
  "hu hong",
  "chiet may",
  "hong may",
  "no may",
  "gay can tro",
  "can tro giao thong",
];
const FORECAST_TERMS = [
  "se con",
  "se tang",
  "se tiep tuc",
  "co the",
  "nguy co",
  "du kien",
  "trong tuong lai",
  "sap toi",
];
type AliasCandidate = {
  name: string;
  aliases?: string[];
};

const aliasSupported = (
  label: string,
  resolve: (value: string) => AliasCandidate | undefined,
  transcriptText: string,
): boolean => {
  const candidate = resolve(label);
  if (!candidate) return false;
  return [candidate.name, ...(candidate.aliases ?? [])].some((value) => {
    const key = normalise(value);
    return key.length >= 4 && containsTerm(transcriptText, key);
  });
};

const isForecastQuote = (quoteText: string): boolean =>
  FORECAST_TERMS.some((term) => containsTerm(quoteText, term));

const classifyType = (
  declared: string,
  quoteText: string,
  transcriptText: string,
): string => {
  if (declared !== "ACCIDENT") return declared;
  const quoteCollision = COLLISION_TERMS.some(
    (term) => containsTerm(quoteText, term),
  );
  if (quoteCollision) return declared;
  const quoteBreakdown = BREAKDOWN_TERMS.some(
    (term) => containsTerm(quoteText, term),
  );
  if (quoteBreakdown) return "OBSTRUCTION";
  const transcriptCollision = COLLISION_TERMS.some(
    (term) => containsTerm(transcriptText, term),
  );
  if (transcriptCollision) return declared;
  const transcriptBreakdown = BREAKDOWN_TERMS.some(
    (term) => containsTerm(transcriptText, term),
  );
  return transcriptBreakdown ? "OBSTRUCTION" : declared;
};

export {aliasSupported, classifyType, isForecastQuote};
