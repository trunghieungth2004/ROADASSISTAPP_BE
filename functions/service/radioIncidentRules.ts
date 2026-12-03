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
const JUNCTION_PREFIXES = [
  "nga tu",
  "nga ba",
  "nga 3",
  "nga 4",
  "nut giao",
  "giao lo",
  "vong xoay",
];

const isJunctionLabel = (label: string): boolean => {
  const text = normalise(label);
  return JUNCTION_PREFIXES.some(
    (prefix) => text === prefix || text.startsWith(`${prefix} `),
  );
};

const labelSupported = (
  label: string,
  kind: string | undefined,
  transcriptText: string,
): boolean => {
  const full = normalise(label);
  if (isJunctionLabel(label)) {
    return containsTerm(transcriptText, full);
  }
  if (kind === "landmark") {
    const tokens = full.split(" ").filter(Boolean);
    if (tokens.length <= 2) return containsTerm(transcriptText, full);
  }
  return true;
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

export {classifyType, isForecastQuote, labelSupported};
