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

const EXTERNAL_REGION_CUES = [
  "cau thang long",
  "cau thanh tri",
  "cau chuong duong",
  "cau vinh tuy",
  "cau long bien",
  "cau nhat tan",
  "san bay noi bai",
  "noi bai",
  "song hong",
  "thu do ha noi",
  "cao toc ha noi lang son",
  "ha noi lang son",
  "dam quang trung",
  "co linh",
  "thach ban",
  "xa dan",
  "linh nam",
  "bo son",
  "vanh dai hai phay nam",
  "vanh dai 2 5",
  "ha dong",
  "thong nhat dong nai",
  "cau thuong dinh",
  "duong hai cham nam",
  "duong hai phay nam",
];
const OUTSIDE_ADMIN_AREAS = [
  "an giang",
  "bac giang",
  "bac kan",
  "bac lieu",
  "bac ninh",
  "ben tre",
  "binh dinh",
  "binh phuoc",
  "binh thuan",
  "ca mau",
  "cao bang",
  "can tho",
  "da nang",
  "dak lak",
  "dak nong",
  "dien bien",
  "dong nai",
  "dong thap",
  "gia lai",
  "ha giang",
  "ha nam",
  "ha noi",
  "ha tinh",
  "hai duong",
  "hai phong",
  "hau giang",
  "hoa binh",
  "hung yen",
  "hue",
  "khanh hoa",
  "kien giang",
  "kon tum",
  "lai chau",
  "lam dong",
  "lang son",
  "lao cai",
  "long an",
  "nam dinh",
  "nghe an",
  "ninh binh",
  "ninh thuan",
  "phu tho",
  "phu yen",
  "quang binh",
  "quang nam",
  "quang ngai",
  "quang ninh",
  "quang tri",
  "soc trang",
  "son la",
  "tay ninh",
  "thai binh",
  "thai nguyen",
  "thanh hoa",
  "thua thien hue",
  "tien giang",
  "tra vinh",
  "tuyen quang",
  "vinh long",
  "vinh phuc",
  "yen bai",
];
const OUTSIDE_ADMIN_PATTERN = new RegExp(
  "\\b(?:tinh|thanh pho)\\s+(?:" +
  OUTSIDE_ADMIN_AREAS.join("|") +
  ")\\b",
);

const outsideRegionCue = (value?: string | null): string | null => {
  const text = normalise(String(value ?? ""))
    .replace(/\bbinh ha dong\b/g, " ");
  const padded = ` ${text} `;
  for (const cue of EXTERNAL_REGION_CUES) {
    if (padded.includes(` ${cue} `)) return cue;
  }
  const locality = new RegExp(
    "\\b(?:" +
    "tai|o|khu vuc|thu do|thanh pho|huong ve|huong di ve|" +
    "huong den|huong toi|huong vao|di den|di ve|tu" +
    ") ha noi\\b",
  );
  if (locality.test(text)) return "ha noi";
  if (OUTSIDE_ADMIN_PATTERN.test(text)) return "ngoai tinh";
  return null;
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

export {
  aliasSupported,
  classifyType,
  isDirectionalRadioLabel,
  isForecastQuote,
  isGenericRadioLocation,
  isNonLocationRadioLabel,
  outsideRegionCue,
  quoteSupportsLabel,
};
