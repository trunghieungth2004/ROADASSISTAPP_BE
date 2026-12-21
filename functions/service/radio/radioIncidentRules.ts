import {containsTerm, normalise} from "./radioText";
import {OUTSIDE_REGION_LEXICON} from "./outsideRegionLexicon";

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

const GENERIC_KINDS = new Set([
  "ward",
  "generic",
  "place",
  "admin_area",
  "locality",
  "neighbourhood",
  "city",
  "district",
  "region",
]);
const NON_LOCATION_LABELS = new Set([
  "duong quan ly",
  "duong trung tam",
  "duong van hanh",
  "duong ven song",
  "duong dan tri",
  "duong chua",
  "duong lien",
  "duong noi bo",
  "duong vao",
  "duong ra",
  "loi vao",
  "loi ra",
]);
const GENERIC_LABEL_NAMES = new Set([
  "vanh dai",
  "vong xoay",
  "duong dan sinh",
  ...NON_LOCATION_LABELS,
]);
const ROAD_LIKE_KINDS = new Set([
  "road",
  "bridge",
  "tunnel",
  "junction",
  "street",
]);
const DIRECTIONAL_PREFIXES = [
  "di ",
  "den ",
  "huong di ",
  "huong ve ",
  "huong den ",
  "huong toi ",
  "huong vao ",
  "huong ra ",
  "loi vao ",
  "loi ra ",
  "duong vao ",
  "duong ra ",
];
const DIRECTIONAL_ALLOW_PREFIXES = ["di tich ", "di chi "];
const GENERIC_LOCATION_TOKENS = new Set([
  "duong",
  "pho",
  "dai",
  "lo",
  "xa",
  "quoc",
  "tinh",
  "huyen",
  "hem",
  "kiet",
  "nga",
  "ba",
  "tu",
  "nut",
  "giao",
  "cao",
  "toc",
  "cau",
  "ham",
  "vuot",
  "chui",
]);

const isDirectionalRadioLabel = (label?: string | null): boolean => {
  const key = normalise(String(label ?? ""));
  if (!key) return false;
  if (DIRECTIONAL_ALLOW_PREFIXES.some((prefix) => key.startsWith(prefix))) {
    return false;
  }
  return DIRECTIONAL_PREFIXES.some(
    (prefix) => key === prefix.trim() || key.startsWith(prefix),
  );
};

const isNonLocationRadioLabel = (
  label?: string | null,
  kind?: string | null,
): boolean => {
  const key = normalise(String(label ?? ""));
  if (!key) return false;
  if (NON_LOCATION_LABELS.has(key)) return true;
  const kindValue = String(kind ?? "").trim().toLowerCase();
  if (kindValue && !ROAD_LIKE_KINDS.has(kindValue)) return false;
  return isDirectionalRadioLabel(label);
};

const isGenericRadioLocation = (
  label?: string | null,
  kind?: string | null,
  locationPrecision?: string | null,
): boolean => {
  const kindValue = String(kind ?? "").trim().toLowerCase();
  if (GENERIC_KINDS.has(kindValue)) return true;
  if (String(locationPrecision ?? "").trim().toLowerCase() === "ward") {
    return true;
  }
  if (isNonLocationRadioLabel(label, kind)) return true;
  const key = normalise(String(label ?? ""));
  if (!key) return false;
  if (key === "pham van" || GENERIC_LABEL_NAMES.has(key)) return true;
  if (key.startsWith("xa lo ")) return false;
  return /^(phuong|xa|hem|kiet|duong trung tam|kenh)\b/.test(key);
};

const quoteSupportsLabel = (
  quoteText: string,
  label?: string | null,
  aliases?: string[],
): boolean => {
  const keys = [normalise(String(label ?? ""))]
    .concat((aliases ?? []).map((alias) => normalise(alias)))
    .filter((key) => key.length >= 4);
  if (keys.some((key) => containsTerm(quoteText, key))) return true;
  const tokens = normalise(String(label ?? ""))
    .split(" ")
    .filter((token) => token.length >= 2 || /^\d+[a-z]?$/.test(token))
    .filter((token) => !GENERIC_LOCATION_TOKENS.has(token));
  if (tokens.length === 0) return false;
  const matched = tokens.filter((token) => containsTerm(quoteText, token));
  const required = Math.max(1, Math.ceil(tokens.length * 0.5));
  return matched.length >= required;
};

const outOfScopeLocalitySingle = new Set([
  "tai",
  "o",
  "phuong",
  "xa",
  "quan",
  "huyen",
  "tinh",
  "tu",
]);
const outOfScopeLocalityPairs = new Set([
  "khu vuc",
  "dia ban",
  "thi tran",
  "thi xa",
  "thanh pho",
  "thu do",
  "huong ve",
  "huong den",
  "huong toi",
  "huong vao",
  "huong di",
  "di den",
  "di ve",
  "ngoai tinh",
]);
const outsideLexiconLandmarks = new Set<string>(
  OUTSIDE_REGION_LEXICON.landmarks,
);
const outsideLexiconAdmins = new Set<string>(
  OUTSIDE_REGION_LEXICON.admins,
);
let outsideLexiconMaxWords = 1;
for (const term of [
  ...OUTSIDE_REGION_LEXICON.landmarks,
  ...OUTSIDE_REGION_LEXICON.admins,
]) {
  const count = term.split(" ").length;
  if (count > outsideLexiconMaxWords) outsideLexiconMaxWords = count;
}

const hasLocalityContext = (tokens: string[], start: number): boolean => {
  if (start <= 0) return false;
  const last = tokens[start - 1];
  if (outOfScopeLocalitySingle.has(last)) return true;
  if (start >= 2) {
    const pair = `${tokens[start - 2]} ${last}`;
    if (outOfScopeLocalityPairs.has(pair)) return true;
  }
  return false;
};

const outsideRegionCue = (value?: string | null): string | null => {
  const text = normalise(String(value ?? ""));
  if (!text) return null;
  const tokens = text.split(" ");
  let best: string | null = null;
  for (let start = 0; start < tokens.length; start += 1) {
    const maxEnd = Math.min(
      tokens.length,
      start + outsideLexiconMaxWords,
    );
    for (let end = start + 1; end <= maxEnd; end += 1) {
      const term = tokens.slice(start, end).join(" ");
      if (outsideLexiconLandmarks.has(term)) {
        if (best === null || term.length > best.length) best = term;
      } else if (
        outsideLexiconAdmins.has(term) &&
        hasLocalityContext(tokens, start)
      ) {
        if (best === null || term.length > best.length) best = term;
      }
    }
  }
  return best;
};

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

const STRUCTURAL_PRECISIONS = new Set([
  "segment",
  "intersection",
  "near",
  "direction",
  "component",
]);
const STRUCTURAL_KINDS = new Set([
  "road",
  "bridge",
  "tunnel",
  "junction",
]);

const quarantineReason = (incident: {
  trafficRelevant?: boolean | null;
  entityId?: string | null;
  componentId?: string | null;
  kind?: string | null;
  locationPrecision?: string | null;
  matchedLabel?: string | null;
}): string | null => {
  if (incident.trafficRelevant === false) return "traffic_ineligible";
  if (!String(incident.entityId ?? "").trim()) return "missing_entity_id";
  if (!String(incident.componentId ?? "").trim()) return "missing_component_id";
  if (!String(incident.matchedLabel ?? "").trim()) return "missing_label";
  const kind = String(incident.kind ?? "").trim().toLowerCase();
  if (!kind) return "missing_kind";
  if (!STRUCTURAL_KINDS.has(kind)) return "non_road_kind";
  const precision = String(incident.locationPrecision ?? "")
    .trim()
    .toLowerCase();
  if (!precision) return "missing_precision";
  if (!STRUCTURAL_PRECISIONS.has(precision)) return "invalid_precision";
  return null;
};

export {
  aliasSupported,
  classifyType,
  isDirectionalRadioLabel,
  isForecastQuote,
  isGenericRadioLocation,
  isNonLocationRadioLabel,
  outsideRegionCue,
  quarantineReason,
  quoteSupportsLabel,
};
