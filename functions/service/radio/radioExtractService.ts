import {AppError, ValidationError} from "../../utils/errors";
import {callCloudflare, cloudflareConfig} from "./cloudflareExtract";
import {insideHcmc} from "./hcmcBoundary";
import {geocodeLocation} from "./mapTilerGeocoder";
import {
  aliasSupported,
  classifyType,
  isForecastQuote,
  isGenericRadioLocation,
  outsideRegionCue,
  quoteSupportsLabel,
} from "./radioIncidentRules";
import {derivedAnchors} from "./radioAnchors";
import {resolveIntersectionLocation} from "./radioLocation";
import {normalise} from "./radioText";
import {
  nearestSegment,
  roadIndexFor,
  roadIndicesFor,
} from "./segmentIndex";

const GEMINI_URL =
  "https://generativelanguage.googleapis.com/v1beta/models";
const HCMC_BOUNDS = {
  south: 8.62,
  west: 106.32,
  north: 11.51,
  east: 107.58,
};
const TYPES = new Set([
  "FLOOD",
  "ACCIDENT",
  "OBSTRUCTION",
  "CONGESTION",
]);
const SEVERITIES = new Set(["LOW", "MEDIUM", "HIGH"]);
const KIND_RANK: Record<string, number> = {
  road: 0,
  bridge: 0,
  tunnel: 0,
  junction: 0,
  landmark: 1,
  ward: 2,
};
const GENERIC_ALIASES = new Set([
  "cau",
  "cao toc",
  "dai lo",
  "duong",
  "hem",
  "huyen lo",
  "kiet",
  "nga ba",
  "nga tu",
  "nut giao",
  "pho",
  "quoc lo",
  "tinh lo",
  "xa lo",
]);
const GEOCODE_MAX_DRIFT_METERS = 3000;
const ENFORCE_ANCHOR_DISTANCE_METERS = 5000;
const LEGACY_ANCHOR_DISTANCE_METERS = 12000;
const ANCHOR_FALLBACK_METERS = 3000;
const COMPONENT_SNAP_METERS = 1200;
const WEAK_ANCHOR_KINDS = new Set([
  "district",
  "hamlet",
  "neighbourhood",
  "place",
  "quarter",
  "suburb",
  "village",
  "ward",
]);
const GENERIC_ANCHOR_KINDS = new Set([
  "bridge",
  "junction",
  "road",
  "tunnel",
]);
const MAX_CANDIDATES = 50;
const GEOCODE_POLICIES = new Set(["legacy", "components", "enforce"]);

type GeocodePolicy = "legacy" | "components" | "enforce";

const geocodePolicy = (): GeocodePolicy => {
  const value = (process.env.RADIO_GEOCODE_POLICY ?? "legacy")
    .trim()
    .toLowerCase();
  return GEOCODE_POLICIES.has(value) ? value as GeocodePolicy : "legacy";
};

const usesComponents = (): boolean => geocodePolicy() !== "legacy";

const maxAnchorDistance = (): number =>
  geocodePolicy() === "enforce" ?
    ENFORCE_ANCHOR_DISTANCE_METERS : LEGACY_ANCHOR_DISTANCE_METERS;

const envNumber = (name: string, fallback: number): number => {
  const value = Number(process.env[name] ?? fallback);
  return Number.isFinite(value) ? value : fallback;
};

const unanchoredRoadMaxMeters = (): number =>
  Math.max(200, envNumber("RADIO_UNANCHORED_ROAD_MAX_METERS", 1500));

type Candidate = {
  name: string;
  aliases?: string[];
  lat: number;
  lng: number;
  kind?: string;
  points?: number[][];
  components?: number[][][];
  ambiguous?: boolean;
  generic?: boolean;
  inHcmc?: boolean;
  manual?: boolean;
  componentCount?: number;
  componentSpanMeters?: number;
};

type Source = Record<string, unknown>;

type Incident = {
  type: string;
  lat: number;
  lng: number;
  confidence: number;
  providerConfidence?: number;
  fallback?: boolean;
  cleared: boolean;
  severity?: string;
  quote?: string;
  matchedLabel?: string;
  kind?: string;
  segmentId?: string;
  locationPrecision?: string;
};

type Decision = {
  isTrafficIncident: boolean;
  reason: string;
};

const RESPONSE_SCHEMA = {
  type: "OBJECT",
  properties: {
    isTrafficIncident: {type: "BOOLEAN"},
    reason: {type: "STRING"},
    checks: {
      type: "ARRAY",
      items: {
        type: "OBJECT",
        properties: {
          roadText: {type: "STRING"},
          state: {
            type: "STRING",
            enum: ["CONGESTION", "CLEAR", "UNKNOWN", "HAZARD"],
          },
        },
        required: ["roadText", "state"],
      },
    },
    incidents: {
      type: "ARRAY",
      items: {
        type: "OBJECT",
        properties: {
          type: {
            type: "STRING",
            enum: [
              "FLOOD",
              "ACCIDENT",
              "OBSTRUCTION",
              "CONGESTION",
            ],
          },
          severity: {
            type: "STRING",
            enum: ["LOW", "MEDIUM", "HIGH"],
          },
          roadText: {type: "STRING"},
          fromText: {type: "STRING"},
          toText: {type: "STRING"},
          landmarkText: {type: "STRING"},
          locationText: {type: "STRING"},
          evidenceQuote: {type: "STRING"},
          confidence: {type: "NUMBER"},
          cleared: {type: "BOOLEAN"},
        },
        required: [
          "type",
          "evidenceQuote",
          "confidence",
          "cleared",
        ],
      },
    },
  },
  required: ["isTrafficIncident", "reason", "checks", "incidents"],
};

const inHcmc = (lat: number, lng: number): boolean =>
  insideHcmc(lat, lng);

const candidateIndex = (candidates: Candidate[]): Map<string, Candidate> => {
  const index = new Map<string, Candidate>();
  for (const candidate of candidates) {
    const key = normalise(candidate.name);
    if (key && !index.has(key)) index.set(key, candidate);
  }
  for (const candidate of candidates) {
    for (const alias of candidate.aliases ?? []) {
      const key = normalise(alias);
      if (key && !index.has(key)) index.set(key, candidate);
    }
  }
  return index;
};

const promptFor = (
  transcript: string,
  candidates: Candidate[],
): string => {
  const compact = candidates.map((candidate) => ({
    name: candidate.name,
    aliases: (candidate.aliases ?? []).slice(0, 6),
    kind: candidate.kind ?? null,
  }));
  const template = `Bạn là bộ phân loại và trích xuất sự cố giao thông từ bản tin radio tiếng Việt.
Quyết định bản tin có mô tả một sự cố giao thông thực tế đang xảy ra tại khu vực
TP.HCM hiện tại hay không.
Bản tin có thể xen kẽ nhiều địa phương; chỉ trích xuất sự cố có địa điểm và nội dung
thuộc TP.HCM hiện tại (gồm TP.HCM cũ, Bình Dương cũ, Bà Rịa–Vũng Tàu cũ). Bỏ qua
hoàn toàn các đoạn nói về tỉnh/thành khác như Hà Nội, Hải Phòng, Đà Nẵng, Cần Thơ,
kể cả khi tên đường/cầu trùng với đường ở TP.HCM. Nếu địa điểm là mốc ngoài TP.HCM
như Cầu Thăng Long, Cầu Thanh Trì, Cầu Chương Dương, Cầu Vĩnh Tuy, Cầu Nhật Tân,
Sân bay Nội Bài, Sông Hồng, Hà Đông, Long Biên, Thạch Bàn, Cổ Linh, Đàm Quang Trung,
Xã Đàn, Lĩnh Nam thì bỏ qua.
Không loại địa điểm chỉ vì tên tỉnh cũ như Bình Dương, Bà Rịa–Vũng Tàu hoặc tên
đường/cầu nằm trong hay cắt qua TP.HCM hiện tại; hệ thống sẽ kiểm tra ranh giới
hình học sau khi trích xuất.
Chỉ coi là sự cố khi hội đủ: sự kiện FLOOD/ACCIDENT/OBSTRUCTION/CONGESTION
đang xảy ra, địa điểm giao thông cụ thể, và evidenceQuote trích nguyên văn.
Không coi là sự cố: lịch sử, chiến tranh, sức khỏe, quảng cáo, âm nhạc,
thời tiết chung, luật giao thông, hoặc mô tả đông xe chung chung.
CONGESTION hợp lệ khi một địa điểm cụ thể được mô tả là xe đông, di chuyển chậm,
xếp hàng dài, dồn ứ, kẹt xe, ùn tắc hoặc mật độ đỏ trên camera.
Đánh giá từng địa điểm riêng: một địa điểm khác thông thoáng, ổn định hoặc
di chuyển được không được dùng để bỏ qua địa điểm đang đông chậm.
Nếu bản tin nêu nhiều địa điểm đông chậm, trả về mỗi địa điểm thành một incident riêng.
Trước khi trả incidents, lập checks cho từng địa điểm ứng viên hoặc được nêu:
CONGESTION nếu địa điểm đó đông chậm/kẹt xe, CLEAR nếu thông thoáng/ổn định,
HAZARD nếu tai nạn/ngập/chắn đường, UNKNOWN nếu không rõ.
Sau đó incidents chỉ gồm các địa điểm CONGESTION/HAZARD, mỗi địa điểm một object.
Nếu bản tin có tai nạn, ngập hoặc chắn đường kèm ùn tắc, chỉ trả về sự cố gốc,
không trả thêm CONGESTION.
Xe gặp sự cố, xe chết máy, xe hỏng, xe tải gặp sự cố gây cản trở giao thông
là OBSTRUCTION, không phải ACCIDENT.
ACCIDENT chỉ dùng khi có va chạm, tông, lật xe hoặc tai nạn.
Chỉ dùng địa điểm có trong nội dung bản tin; không suy đoán địa điểm tương tự
ở TP.HCM khi ngữ cảnh nêu rõ một tỉnh/thành khác.
Nếu không chắc chắn hoặc thiếu địa điểm cụ thể, trả về isTrafficIncident=false và incidents=[].
Không tạo địa điểm, không tạo tọa độ, không suy đoán.
Với mỗi sự cố, trả về: type, roadText, fromText, toText, landmarkText, locationText,
evidenceQuote, confidence, cleared.
roadText là tên đường/cầu/hầm/ngã tư chính, không dùng tên phường/xã/quận.
Nếu bản tin có cả tên đường và tên phường, chọn đường/cầu làm roadText
và chỉ đưa phường vào locationText.
fromText và toText là hai đầu của đoạn đường được nêu.
Luôn điền cả hai khi bản tin nêu một đoạn giữa hai mốc:
'từ A đến B', 'từ A tới B', 'từ A qua B', 'từ A hướng về B',
'giữa A và B', 'đoạn A đến B', 'qua A đến B'.
Chỉ điền một mốc khi bản tin chỉ nêu một mốc.
Không đặt tên đường chính vào fromText/toText; chỉ đặt tên giao lộ,
cầu, ngã tư hoặc mốc giao cắt. Bỏ tiền tố 'giao lộ', 'ngã tư', 'ngã ba'.
landmarkText là mốc cụ thể khác không phải đầu/cuối đoạn.
locationText là tên đầy đủ để geocode, gồm đường và các mốc nếu có.
evidenceQuote phải là một đoạn nguyên văn trong bản tin, tối đa 300 ký tự.
evidenceQuote phải chứa tên đường/cầu hoặc mốc địa điểm cụ thể của sự cố;
không dùng tên ứng viên chỉ xuất hiện ở lời chào, quảng cáo hoặc cuối bản tin.
confidence từ 0.90 đến 0.99 khi rõ ràng; 0.85 khi đông chậm nhẹ nhưng địa điểm cụ thể;
từ 0.70 đến 0.84 khi còn mơ hồ; dưới 0.70 thì không nên trả về.
Với CONGESTION, trả về severity: LOW khi di chuyển chậm, MEDIUM khi ùn tắc
hoặc kẹt xe, HIGH khi kẹt cứng hoặc dồn ứ kéo dài. Với loại khác bỏ qua severity.
cleared=true khi bản tin nói đã hết, đã thông, đã xử lý hoặc đã giải tỏa.
Ví dụ dương: 'Trên tuyến đường Trường Chinh, đoạn qua nút giao Tây Thạnh
hướng về ngã tư An Sương đã xảy ra va chạm liên hoàn.'
→ ACCIDENT, roadText='Trường Chinh', fromText='Tây Thạnh',
toText='An Sương', locationText='Trường Chinh, Tây Thạnh, An Sương'.
Ví dụ dương: 'Trên Lũy Bán Bích từ giao lộ Âu Cơ đến giao lộ Hòa Bình
đang kẹt xe kéo dài.'
→ CONGESTION, roadText='Lũy Bán Bích', fromText='Âu Cơ',
toText='Hòa Bình', locationText='Lũy Bán Bích, Âu Cơ, Hòa Bình'.
Ví dụ dương: 'Nguyễn Tất Thành tại giao lộ với Lê Văn Linh đang ùn tắc.'
→ CONGESTION, roadText='Nguyễn Tất Thành', landmarkText='Lê Văn Linh',
locationText='Nguyễn Tất Thành, Lê Văn Linh'.
Ví dụ âm: 'Trung đoàn hành quân qua suối, chặn đường rút của đối phương.'
→ false, vì là chương trình lịch sử.
Ví dụ âm: 'Đôi mắt của bác tài thường phải làm việc với cường độ cao.'
→ false, vì là tư vấn sức khỏe.
Ví dụ dương: 'Kẹt xe kéo dài trên đường Cộng Hòa hướng về ngã tư Bảy Hiền.'
→ CONGESTION, roadText='Cộng Hòa', toText='Bảy Hiền', severity='MEDIUM',
locationText='Cộng Hòa, Bảy Hiền'.
Ví dụ dương: 'Xe đông và di chuyển chậm trên Cầu Phú Cường.'
→ CONGESTION, roadText='Cầu Phú Cường', locationText='Cầu Phú Cường',
severity='MEDIUM'.
Ví dụ dương: 'Đường Thăng Long giao với Phan Trúc Duyện xe đông chậm.'
→ CONGESTION, roadText='Thăng Long', toText='Phan Trúc Duyện',
locationText='Thăng Long, Phan Trúc Duyện', severity='MEDIUM'.
Ví dụ âm: 'Kẹt xe trên cầu Thăng Long hướng về sân bay Nội Bài.'
→ false, vì thuộc Hà Nội, không thuộc TP.HCM.
Ví dụ âm: 'Đường đông xe vào giờ cao điểm.' → false, vì không có tên đường cụ thể.`;
  const lines = template.trim().split("\n");
  if (compact.length > 0) {
    lines.push(
      "Nếu địa điểm có trong danh sách ứng viên, dùng đúng tên trong danh sách.",
    );
    lines.push(`Danh sách ứng viên: ${JSON.stringify(compact)}`);
  }
  lines.push(`Bản tin: ${transcript}`);
  return lines.join("\n");
};

const parseJson = (text: string): unknown => {
  const trimmed = text.trim();
  const withoutFence = trimmed
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/, "")
    .trim();
  try {
    return JSON.parse(withoutFence);
  } catch {
    throw new AppError("Gemini returned invalid JSON", 502);
  }
};

const modelText = (payload: unknown): string => {
  if (typeof payload !== "object" || payload === null) {
    throw new AppError("Gemini returned an empty response", 502);
  }
  const candidates = (payload as {candidates?: unknown}).candidates;
  if (!Array.isArray(candidates) || candidates.length === 0) {
    throw new AppError("Gemini returned no candidates", 502);
  }
  const content = (candidates[0] as {content?: unknown}).content;
  if (typeof content !== "object" || content === null) {
    throw new AppError("Gemini returned no content", 502);
  }
  const parts = (content as {parts?: unknown}).parts;
  if (!Array.isArray(parts)) {
    throw new AppError("Gemini returned no parts", 502);
  }
  return parts
    .map((part) => {
      if (typeof part !== "object" || part === null) return "";
      const text = (part as {text?: unknown}).text;
      return typeof text === "string" ? text : "";
    })
    .join("");
};

const haversineMeters = (
  first: number[],
  second: number[],
): number => {
  const radius = 6371000;
  const phi1 = first[0] * Math.PI / 180;
  const phi2 = second[0] * Math.PI / 180;
  const deltaPhi = (second[0] - first[0]) * Math.PI / 180;
  const deltaLambda = (second[1] - first[1]) * Math.PI / 180;
  const a =
    Math.sin(deltaPhi / 2) ** 2 +
    Math.cos(phi1) * Math.cos(phi2) *
    Math.sin(deltaLambda / 2) ** 2;
  return 2 * radius * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
};

const textValue = (value: unknown): string =>
  typeof value === "string" ? value.trim() : "";

const candidateRank = (candidate: Candidate): number =>
  KIND_RANK[candidate.kind ?? ""] ?? 1;

const findCandidate = (
  text: string,
  index: Map<string, Candidate>,
): Candidate | undefined => {
  const wanted = normalise(text);
  if (!wanted || GENERIC_ALIASES.has(wanted)) return undefined;
  const direct = index.get(wanted);
  if (direct) return direct;
  let best: Candidate | undefined;
  let bestLength = 0;
  for (const [alias, candidate] of index) {
    if (GENERIC_ALIASES.has(alias)) continue;
    if (
      alias.length > bestLength &&
      (wanted.includes(alias) || alias.includes(wanted))
    ) {
      best = candidate;
      bestLength = alias.length;
    }
  }
  return best;
};

const findSpecificCandidate = (
  text: string,
  index: Map<string, Candidate>,
): Candidate | undefined => {
  const wanted = normalise(text);
  if (!wanted || GENERIC_ALIASES.has(wanted)) return undefined;
  const direct = index.get(wanted);
  if (direct && direct.kind !== "ward") return direct;
  let best: Candidate | undefined;
  let bestRank = Number.POSITIVE_INFINITY;
  let bestLength = 0;
  for (const [alias, candidate] of index) {
    if (GENERIC_ALIASES.has(alias)) continue;
    if (!(wanted.includes(alias) || alias.includes(wanted))) continue;
    const rank = candidateRank(candidate);
    if (
      rank < bestRank ||
      (rank === bestRank && alias.length > bestLength)
    ) {
      best = candidate;
      bestRank = rank;
      bestLength = alias.length;
    }
  }
  return best && best.kind !== "ward" ? best : undefined;
};

const cleanPoints = (points: unknown): number[][] => {
  if (!Array.isArray(points)) return [];
  return points.filter((point) =>
    Array.isArray(point) &&
    point.length >= 2 &&
    Number.isFinite(point[0]) &&
    Number.isFinite(point[1]),
  ) as number[][];
};

const validPoints = (candidate: Candidate): number[][] =>
  cleanPoints(candidate.points);

const insidePoints = (points: number[][]): number[][] =>
  points.filter((point) => inHcmc(point[0], point[1]));

const componentCache = new WeakMap<Candidate, number[][][]>();

const candidateComponents = (candidate: Candidate): number[][][] => {
  if (!usesComponents()) {
    const points = insidePoints(validPoints(candidate));
    return points.length >= 2 ? [points] : [];
  }
  const cached = componentCache.get(candidate);
  if (cached) return cached;
  const components = (candidate.components ?? [])
    .map((component) => insidePoints(cleanPoints(component)))
    .filter((component) => component.length >= 2);
  let result = components;
  if (result.length === 0) {
    const points = insidePoints(validPoints(candidate));
    if (points.length >= 2) result = [points];
  }
  componentCache.set(candidate, result);
  return result;
};

const hasStrongAnchor = (anchors: Candidate[]): boolean =>
  anchors.some(
    (anchor) =>
      !WEAK_ANCHOR_KINDS.has(anchor.kind ?? "") &&
      anchor.generic !== true,
  );

const hasGenericAnchor = (anchors: Candidate[]): boolean =>
  anchors.some(
    (anchor) =>
      GENERIC_ANCHOR_KINDS.has(anchor.kind ?? "") &&
      anchor.generic !== true,
  );

const contextReason = (
  road: Candidate,
  anchors: Candidate[],
): string | null => {
  if (road.ambiguous !== true && road.generic !== true) {
    return null;
  }
  if (road.generic === true) {
    if (hasGenericAnchor(anchors)) return null;
    return anchors.length === 0 ?
      "generic_no_anchor" : "generic_weak_anchor";
  }
  if (hasStrongAnchor(anchors)) return null;
  return anchors.length === 0 ?
    "ambiguous_no_anchor" : "ambiguous_weak_anchor";
};

const shadowLog = (
  reason: string,
  road: Candidate,
  anchors: Candidate[],
  extra: Record<string, unknown> = {},
): void => {
  if (geocodePolicy() !== "components") return;
  console.info(JSON.stringify({
    event: "geocode_shadow",
    reason,
    label: road.name,
    componentCount: candidateComponents(road).length,
    anchorCount: anchors.length,
    ...extra,
  }));
};

const contextRejected = (
  road: Candidate,
  anchors: Candidate[],
): boolean => {
  const policy = geocodePolicy();
  if (policy === "legacy") return false;
  const reason = contextReason(road, anchors);
  if (!reason) return false;
  if (policy === "enforce") return true;
  shadowLog(reason, road, anchors);
  return false;
};

const anchorPoints = (candidate: Candidate): number[][] => {
  const components = candidateComponents(candidate);
  if (components.length > 0) return components.flat();
  const points = insidePoints(validPoints(candidate));
  if (points.length > 0) return points;
  if (inHcmc(candidate.lat, candidate.lng)) {
    return [[candidate.lat, candidate.lng]];
  }
  return [];
};

const componentScore = (
  points: number[][],
  anchors: Candidate[],
): number => {
  let score = 0;
  for (const anchor of anchors) {
    const targets = anchorPoints(anchor);
    let nearest = Number.POSITIVE_INFINITY;
    for (const point of points) {
      for (const target of targets) {
        nearest = Math.min(nearest, haversineMeters(point, target));
      }
    }
    score += nearest;
  }
  return score;
};

const nearestDistance = (
  points: number[][],
  target: number[],
): number => {
  let nearest = Number.POSITIVE_INFINITY;
  for (const point of points) {
    nearest = Math.min(nearest, haversineMeters(point, target));
  }
  return nearest;
};

const anchoredPoint = (
  road: Candidate | undefined,
  anchors: Candidate[],
): {point: number[]; anchorDistance: number} | null => {
  if (!road || anchors.length === 0) return null;
  const components = candidateComponents(road);
  if (components.length === 0) return null;
  let points = components[0];
  if (components.length > 1) {
    let bestScore = Number.POSITIVE_INFINITY;
    for (const component of components) {
      const score = componentScore(component, anchors);
      if (score < bestScore) {
        bestScore = score;
        points = component;
      }
    }
  }
  if (points.length < 2) return null;
  const targets = anchors.map(anchorPoints);
  let best: number[] | null = null;
  let bestScore = Number.POSITIVE_INFINITY;
  for (const point of points) {
    let score = 0;
    for (const anchorTargets of targets) {
      score += Math.min(
        ...anchorTargets.map((target) => haversineMeters(point, target)),
      );
    }
    if (score < bestScore) {
      best = point;
      bestScore = score;
    }
  }
  if (!best) return null;
  const point = best;
  const anchorDistance = Math.min(
    ...targets.flat().map((target) => haversineMeters(point, target)),
  );
  return {point, anchorDistance};
};

const snapToComponents = (
  components: number[][][],
  target: number[],
): {point: number[]; distance: number} | null => {
  let best: number[] | null = null;
  let bestDistance = Number.POSITIVE_INFINITY;
  for (const component of components) {
    for (const point of component) {
      const distance = haversineMeters(point, target);
      if (distance < bestDistance) {
        best = point;
        bestDistance = distance;
      }
    }
  }
  return best ? {point: best, distance: bestDistance} : null;
};

type ResolvedLocation = {
  lat: number;
  lng: number;
  label: string;
  kind?: string;
  segmentId?: string;
  locationPrecision?: string;
};

const safeGeocode = async (
  text: string,
): Promise<Awaited<ReturnType<typeof geocodeLocation>>> => {
  try {
    return await geocodeLocation(text);
  } catch {
    return null;
  }
};

const resolveMultiComponent = async (
  road: Candidate,
  components: number[][][],
  locationText: string,
): Promise<ResolvedLocation | null> => {
  if (!locationText) return null;
  const geocoded = await safeGeocode(locationText);
  if (!geocoded) return null;
  if (isGenericRadioLocation(geocoded.label, geocoded.kind, "geocode")) {
    return null;
  }
  const snapped = snapToComponents(
    components,
    [geocoded.lat, geocoded.lng],
  );
  if (!snapped || snapped.distance > COMPONENT_SNAP_METERS) return null;
  return {
    lat: snapped.point[0],
    lng: snapped.point[1],
    label: road.name,
    kind: road.kind,
    locationPrecision: "component",
  };
};

const resolveWithAnchors = (
  road: Candidate,
  components: number[][][],
  anchors: Candidate[],
): ResolvedLocation | null => {
  if (anchors.length === 0) return null;
  const anchored = anchoredPoint(road, anchors);
  if (anchored && anchored.anchorDistance <= maxAnchorDistance()) {
    if (
      geocodePolicy() === "components" &&
      anchored.anchorDistance > ENFORCE_ANCHOR_DISTANCE_METERS
    ) {
      shadowLog("anchor_distance", road, anchors, {
        anchorDistance: Math.round(anchored.anchorDistance),
      });
    }
    return {
      lat: anchored.point[0],
      lng: anchored.point[1],
      label: road.name,
      kind: road.kind,
      locationPrecision: "component",
    };
  }
  if (components.length > 0) return null;
  const roadPoints = validPoints(road);
  if (roadPoints.length === 0 && inHcmc(road.lat, road.lng)) {
    roadPoints.push([road.lat, road.lng]);
  }
  if (roadPoints.length === 0) return null;
  let chosen: Candidate | null = null;
  let chosenDistance = Number.POSITIVE_INFINITY;
  for (const anchor of anchors) {
    const targets = anchorPoints(anchor);
    if (targets.length === 0) continue;
    let nearest = Number.POSITIVE_INFINITY;
    for (const target of targets) {
      for (const roadPoint of roadPoints) {
        nearest = Math.min(
          nearest,
          haversineMeters(roadPoint, target),
        );
      }
    }
    if (nearest < chosenDistance) {
      chosenDistance = nearest;
      chosen = anchor;
    }
  }
  if (!chosen || chosenDistance > ANCHOR_FALLBACK_METERS) return null;
  const point = anchorPoints(chosen)[0];
  if (!point) return null;
  return {
    lat: point[0],
    lng: point[1],
    label: road.name,
    kind: road.kind,
    locationPrecision: "anchor",
  };
};

const segmentAlignedPoint = (
  road: Candidate,
  components: number[][][],
): number[] | null => {
  const indices = roadIndicesFor(road);
  if (indices.length === 0) return null;
  let best: {point: number[]; distance: number} | null = null;
  for (const component of components) {
    for (const point of component) {
      const segment = nearestSegment(
        indices,
        point[0],
        point[1],
        2000,
      );
      if (!segment) continue;
      if (!best || segment.distance < best.distance) {
        best = {point, distance: segment.distance};
      }
    }
  }
  return best?.point ?? null;
};

const geometrySpanMeters = (candidate: Candidate): number => {
  const points = insidePoints(validPoints(candidate));
  if (points.length < 2) return 0;
  let maximum = 0;
  for (let index = 0; index < points.length; index += 1) {
    for (let other = index + 1; other < points.length; other += 1) {
      const distance = haversineMeters(points[index], points[other]);
      if (distance > maximum) maximum = distance;
    }
  }
  return maximum;
};

const resolveWithoutAnchors = (
  road: Candidate,
  components: number[][][],
): ResolvedLocation | null => {
  const span = geometrySpanMeters(road);
  const isRoad = !road.kind || road.kind === "road";
  if (isRoad && span > unanchoredRoadMaxMeters()) {
    if (geocodePolicy() === "enforce") return null;
    if (geocodePolicy() === "components") {
      console.info(JSON.stringify({
        event: "geocode_shadow",
        reason: "unanchored_long_road",
        label: road.name,
        spanMeters: Math.round(span),
      }));
    }
  }
  const aligned = segmentAlignedPoint(road, components);
  if (aligned) {
    return {
      lat: aligned[0],
      lng: aligned[1],
      label: road.name,
      kind: road.kind,
      locationPrecision: "component",
    };
  }
  if (components.length !== 1) return null;
  const point = components[0].reduce((best, current) =>
    nearestDistance([current], [road.lat, road.lng]) <
    nearestDistance([best], [road.lat, road.lng]) ?
      current : best,
  );
  return {
    lat: point[0],
    lng: point[1],
    label: road.name,
    kind: road.kind,
    locationPrecision: "component",
  };
};

const resolveByGeocode = async (
  road: Candidate | undefined,
  components: number[][][],
  anchors: Candidate[],
  locationText: string,
): Promise<ResolvedLocation | null> => {
  if (!locationText) return null;
  const geocoded = await safeGeocode(locationText);
  if (!geocoded) return null;
  if (isGenericRadioLocation(geocoded.label, geocoded.kind, "geocode")) {
    return null;
  }
  const referencePoints = components.flat();
  for (const anchor of anchors) {
    referencePoints.push(...anchorPoints(anchor));
  }
  if (road && referencePoints.length === 0) {
    referencePoints.push([road.lat, road.lng]);
  }
  const drifted = referencePoints.length > 0 &&
    nearestDistance(
      referencePoints,
      [geocoded.lat, geocoded.lng],
    ) > GEOCODE_MAX_DRIFT_METERS;
  if (drifted) return null;
  return {
    lat: geocoded.lat,
    lng: geocoded.lng,
    label: road?.name ?? geocoded.label,
    kind: road?.kind ?? geocoded.kind,
    locationPrecision: "geocode",
  };
};

const snapAnchor = (
  road: Candidate,
  anchor: Candidate,
): {point: number[]; distance: number} | null => {
  const anchored = anchoredPoint(road, [anchor]);
  if (!anchored) return null;
  if (anchored.anchorDistance > maxAnchorDistance()) return null;
  if (
    geocodePolicy() === "components" &&
    anchored.anchorDistance > ENFORCE_ANCHOR_DISTANCE_METERS
  ) {
    shadowLog("anchor_distance", road, [anchor], {
      anchorDistance: Math.round(anchored.anchorDistance),
    });
  }
  return {point: anchored.point, distance: anchored.anchorDistance};
};

const intersectionAnchorsFor = (
  road: Candidate | undefined,
  texts: {from: string; to: string; landmark: string},
  index: Map<string, Candidate>,
  transcript: string,
  quote: string,
): Candidate[] => {
  const anchors: Candidate[] = [];
  const seen = new Set<string>();
  const add = (
    candidate: Candidate | undefined,
    roadLikeOnly: boolean,
  ): void => {
    if (!candidate) return;
    if (road && candidate.name === road.name) return;
    if (roadLikeOnly && roadIndexFor(candidate.name) === undefined) return;
    const key = normalise(candidate.name);
    if (!key || seen.has(key)) return;
    seen.add(key);
    anchors.push(candidate);
  };
  add(findCandidate(texts.from, index), false);
  add(findCandidate(texts.to, index), false);
  if (anchors.length < 2) {
    add(findCandidate(texts.landmark, index), true);
  }
  const known = new Set(anchors.map((anchor) => normalise(anchor.name)));
  const derived = derivedAnchors(
    road,
    transcript,
    quote,
    [...new Set(index.values())],
    known,
  );
  for (const candidate of derived) {
    const key = normalise(candidate.name);
    if (known.has(key)) continue;
    known.add(key);
    anchors.push(candidate);
  }
  return anchors;
};

const addAnchorCandidate = (
  candidate: Candidate | undefined,
  road: Candidate | undefined,
  names: Set<string>,
  anchors: Candidate[],
): void => {
  if (!candidate || names.has(candidate.name)) return;
  if (road && candidate.name === road.name) return;
  if (anchorPoints(candidate).length === 0) return;
  names.add(candidate.name);
  anchors.push(candidate);
};

const resolveLocation = async (
  row: Record<string, unknown>,
  index: Map<string, Candidate>,
  transcript: string,
  quote: string,
): Promise<ResolvedLocation | null> => {
  const roadText = textValue(row.roadText);
  const fromText = textValue(row.fromText);
  const toText = textValue(row.toText);
  const landmarkText = textValue(row.landmarkText);
  const anchorTexts = [fromText, toText, landmarkText].filter(Boolean);
  const locationText = textValue(row.locationText) ||
    [roadText, landmarkText, fromText, toText].filter(Boolean).join(", ");
  let roadCandidate = findCandidate(roadText, index);
  if (!roadCandidate || roadCandidate.kind === "ward") {
    roadCandidate = findSpecificCandidate(locationText, index) ??
      roadCandidate;
  }
  const intersectionAnchors = intersectionAnchorsFor(
    roadCandidate,
    {from: fromText, to: toText, landmark: landmarkText},
    index,
    transcript,
    quote,
  );
  const anchorCandidates: Candidate[] = [];
  const anchorNames = new Set<string>();
  for (const anchorText of anchorTexts) {
    addAnchorCandidate(
      findCandidate(anchorText, index),
      roadCandidate,
      anchorNames,
      anchorCandidates,
    );
  }
  for (const anchor of intersectionAnchors) {
    if (anchor.kind === "ward") continue;
    addAnchorCandidate(
      anchor,
      roadCandidate,
      anchorNames,
      anchorCandidates,
    );
  }
  const specificAnchors = anchorCandidates.filter(
    (anchor) => anchor.kind !== "ward",
  );
  const anchors = specificAnchors.length > 0 ?
    specificAnchors : anchorCandidates;
  const components = roadCandidate ?
    candidateComponents(roadCandidate) : [];
  if (roadCandidate && contextRejected(roadCandidate, anchors)) {
    return null;
  }
  const intersected = resolveIntersectionLocation(
    roadCandidate,
    intersectionAnchors,
    snapAnchor,
  );
  if (intersected) return intersected;
  if (roadCandidate && components.length > 1 && anchors.length === 0) {
    return resolveMultiComponent(roadCandidate, components, locationText);
  }
  if (roadCandidate && anchors.length > 0) {
    return resolveWithAnchors(roadCandidate, components, anchors);
  }
  if (
    roadCandidate &&
    anchors.length === 0 &&
    components.length === 1
  ) {
    return resolveWithoutAnchors(roadCandidate, components);
  }
  const geocoded = await resolveByGeocode(
    roadCandidate,
    components,
    anchors,
    locationText,
  );
  if (geocoded) return geocoded;
  if (roadCandidate?.kind === "road") return null;
  const candidate = findSpecificCandidate(locationText || roadText, index) ??
    findCandidate(locationText || roadText, index);
  if (!candidate) return null;
  if (contextRejected(candidate, anchors)) return null;
  if (
    candidate.kind === "road" &&
    candidateComponents(candidate).length > 1
  ) {
    return null;
  }
  return {
    lat: candidate.lat,
    lng: candidate.lng,
    label: candidate.name,
    kind: candidate.kind,
    locationPrecision: "candidate",
  };
};

const parseIncident = async (
  row: Record<string, unknown>,
  transcriptText: string,
  transcript: string,
  index: Map<string, Candidate>,
): Promise<Incident | null> => {
  const declaredType = String(row.type ?? "").toUpperCase();
  const confidence = Number(row.confidence);
  const cleared = row.cleared === true;
  const quote = textValue(row.evidenceQuote ?? row.quote).slice(0, 500);
  const quoteText = normalise(quote);
  if (!TYPES.has(declaredType) || !quoteText) return null;
  if (!transcriptText.includes(quoteText)) return null;
  if (isForecastQuote(quoteText)) {
    return null;
  }
  if (
    [quote, textValue(row.roadText), textValue(row.locationText)]
      .some((value) => outsideRegionCue(value) !== null)
  ) {
    return null;
  }
  if (!Number.isFinite(confidence) || confidence < 0 || confidence > 1) {
    return null;
  }
  const type = classifyType(declaredType, quoteText, transcriptText);
  const resolved = await resolveLocation(row, index, transcript, quote);
  if (resolved === null || !inHcmc(resolved.lat, resolved.lng)) {
    return null;
  }
  if (isGenericRadioLocation(
    resolved.label,
    resolved.kind,
    resolved.locationPrecision,
  )) {
    return null;
  }
  if (!aliasSupported(
    resolved.label,
    (value) => findCandidate(value, index),
    transcriptText,
  )) {
    return null;
  }
  const matchedCandidate = findCandidate(resolved.label, index);
  const quoteGrounded = quoteSupportsLabel(
    quoteText,
    resolved.label,
    matchedCandidate?.aliases,
  );
  const resolvedConfidence = quoteGrounded ?
    confidence :
    Math.min(confidence, 0.85);
  const severity = textValue(row.severity).toUpperCase();
  const resolvedSeverity = type === "CONGESTION" ?
    (SEVERITIES.has(severity) ? severity : "MEDIUM") :
    undefined;
  return {
    type,
    lat: resolved.lat,
    lng: resolved.lng,
    confidence: resolvedConfidence,
    providerConfidence: confidence,
    cleared,
    ...(resolvedSeverity !== undefined ? {severity: resolvedSeverity} : {}),
    quote,
    matchedLabel: resolved.label,
    kind: resolved.kind,
    ...(resolved.segmentId !== undefined ?
      {segmentId: resolved.segmentId} : {}),
    ...(resolved.locationPrecision !== undefined ?
      {locationPrecision: resolved.locationPrecision} : {}),
  };
};

const checkLabels = (
  payload: Record<string, unknown>,
  index: Map<string, Candidate>,
): Array<{label: string; state: string}> => {
  const checks = payload.checks;
  if (!Array.isArray(checks)) return [];
  const labels: Array<{label: string; state: string}> = [];
  const seen = new Set<string>();
  for (const item of checks) {
    if (typeof item !== "object" || item === null) continue;
    const row = item as Record<string, unknown>;
    const state = textValue(row.state).toUpperCase();
    if (state !== "CONGESTION" && state !== "HAZARD") continue;
    const candidate = findCandidate(textValue(row.roadText), index);
    if (!candidate) continue;
    const key = normalise(candidate.name);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    labels.push({label: candidate.name, state});
  }
  return labels;
};

const labelCovered = (label: string, incidents: Incident[]): boolean => {
  const wanted = normalise(label);
  if (!wanted) return true;
  return incidents.some((incident) => {
    const got = normalise(incident.matchedLabel ?? "");
    if (!got) return false;
    return got === wanted ||
      (got.length >= 4 && wanted.length >= 4 &&
        (got.includes(wanted) || wanted.includes(got)));
  });
};

const resolveIncidents = async (
  raw: unknown,
  candidates: Candidate[],
  transcript: string,
): Promise<{
  incidents: Incident[];
  decision: Decision;
  incomplete: string[];
}> => {
  if (typeof raw !== "object" || raw === null) {
    throw new AppError("Gemini returned an invalid incident list", 502);
  }
  const payload = raw as Record<string, unknown>;
  const reason = textValue(payload.reason).slice(0, 500);
  const index = candidateIndex(candidates);
  const transcriptText = normalise(transcript);
  const checks = checkLabels(payload, index);
  if (payload.isTrafficIncident === false) {
    return {
      incidents: [],
      decision: {
        isTrafficIncident: false,
        reason: reason || "Gemini classified the transcript as non-traffic",
      },
      incomplete: checks.map((check) => check.label),
    };
  }
  const list = payload.incidents;
  if (!Array.isArray(list)) {
    throw new AppError("Gemini returned an invalid incident list", 502);
  }
  const incidents: Incident[] = [];
  const seen = new Set<string>();
  for (const item of list) {
    if (typeof item !== "object" || item === null) continue;
    const incident = await parseIncident(
      item as Record<string, unknown>,
      transcriptText,
      transcript,
      index,
    );
    if (incident === null) continue;
    const locationKey = incident.segmentId ??
      `${incident.lat.toFixed(3)}:${incident.lng.toFixed(3)}`;
    const key = (
      `${incident.type}:${normalise(incident.matchedLabel ?? "")}:` +
      locationKey
    );
    if (seen.has(key)) continue;
    seen.add(key);
    incidents.push(incident);
    if (incidents.length >= 20) break;
  }
  const hasHazard = incidents.some(
    (incident) => incident.type !== "CONGESTION",
  );
  const publishable = hasHazard ?
    incidents.filter((incident) => incident.type !== "CONGESTION") :
    incidents;
  const expected = hasHazard ?
    checks.filter((check) => check.state === "HAZARD") :
    checks;
  const incomplete = expected
    .filter((check) => !labelCovered(check.label, publishable))
    .map((check) => check.label);
  return {
    incidents: publishable,
    decision: {
      isTrafficIncident: publishable.length > 0,
      reason: reason || (
        publishable.length > 0 ?
          "Gemini extracted a traffic incident" :
          "Gemini returned no publishable traffic incident"
      ),
    },
    incomplete,
  };
};

const sleep = (ms: number): Promise<void> =>
  new Promise((resolve) => setTimeout(resolve, ms));

const responseErrorBody = async (response: Response): Promise<string> => {
  try {
    if (typeof response.text === "function") {
      return (await response.text()).slice(0, 300);
    }
  } catch {
    return "";
  }
  return "";
};

const callGemini = async (
  apiKey: string,
  model: string,
  prompt: string,
  deadlineAt: number,
): Promise<unknown> => {
  const url =
    `${GEMINI_URL}/${encodeURIComponent(model)}:generateContent`;
  const body = {
    systemInstruction: {
      parts: [{
        text: "Bạn chỉ trả về JSON hợp lệ theo đúng schema được yêu cầu.",
      }],
    },
    contents: [{
      role: "user",
      parts: [{text: prompt}],
    }],
    generationConfig: {
      temperature: 0,
      topP: 1,
      topK: 1,
      responseMimeType: "application/json",
      responseSchema: RESPONSE_SCHEMA,
    },
  };
  const timeoutCap = Math.max(
    1000,
    envNumber("RADIO_GEMINI_TIMEOUT_MS", 15000),
  );
  const maxAttempts = Math.max(
    1,
    Math.min(3, Math.floor(envNumber("RADIO_GEMINI_MAX_ATTEMPTS", 2))),
  );
  const started = Date.now();
  let lastStatus = 0;
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    if (deadlineAt - Date.now() < 1000) {
      console.warn(JSON.stringify({
        event: "radio_gemini_error",
        attempt: attempt + 1,
        cause: "deadline_exceeded",
        latencyMs: Date.now() - started,
      }));
      throw new AppError("Gemini deadline exceeded", 502);
    }
    const timeout = Math.max(
      1000,
      Math.min(timeoutCap, deadlineAt - Date.now()),
    );
    let response: Response;
    try {
      response = await fetch(url, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-goog-api-key": apiKey,
        },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(timeout),
      });
    } catch (error) {
      const cause = (error as {name?: string})?.name ?? "Error";
      const message = error instanceof Error ?
        error.message : String(error);
      const timedOut = cause === "TimeoutError" || cause === "AbortError";
      console.warn(JSON.stringify({
        event: "radio_gemini_error",
        attempt: attempt + 1,
        cause: timedOut ? "timeout" : cause,
        message: message.slice(0, 300),
        timeoutMs: timeout,
        latencyMs: Date.now() - started,
      }));
      if (timedOut) {
        throw new AppError("Gemini request timed out", 502);
      }
      if (
        attempt + 1 < maxAttempts &&
        deadlineAt - Date.now() > 1500
      ) {
        await sleep(250);
        continue;
      }
      throw new AppError("Gemini request failed", 502);
    }
    lastStatus = response.status;
    if (response.ok) return response.json();
    const errorBody = await responseErrorBody(response);
    console.warn(JSON.stringify({
      event: "radio_gemini_error",
      attempt: attempt + 1,
      status: response.status,
      body: errorBody,
      latencyMs: Date.now() - started,
    }));
    if (response.status < 500) break;
    if (
      attempt + 1 < maxAttempts &&
      deadlineAt - Date.now() > 1500
    ) {
      await sleep(250 * (attempt + 1));
      continue;
    }
    break;
  }
  if (lastStatus === 429) {
    throw new AppError("Gemini rate limited", 429);
  }
  throw new AppError(`Gemini request failed: ${lastStatus}`, 502);
};

const fallbackConfidence = (): number => {
  const raw = Number(process.env.RADIO_FALLBACK_CONFIDENCE ?? 0.85);
  if (!Number.isFinite(raw)) return 0.85;
  return Math.max(0, Math.min(1, raw));
};

const capFallbackConfidence = (
  incidents: Incident[],
  cap: number,
): Incident[] =>
  incidents.map((incident) => ({
    ...incident,
    providerConfidence: incident.providerConfidence ?? incident.confidence,
    confidence: Math.min(incident.confidence, cap),
    fallback: true,
  }));

const incompleteFallbackEnabled = (): boolean => {
  const value = (process.env.RADIO_INCOMPLETE_FALLBACK ?? "")
    .trim()
    .toLowerCase();
  return ["cloudflare", "on", "1", "true", "yes"].includes(value);
};

const extractRadio = async ({
  source,
  transcript,
  candidates,
}: {
  source: Source;
  transcript: string;
  candidates?: Candidate[];
}) => {
  const started = Date.now();
  const deadlineAt = started + Math.max(
    3000,
    envNumber("RADIO_EXTRACT_DEADLINE_MS", 25000),
  );
  const apiKey = process.env.GEMINI_API_KEY ?? "";
  const model = process.env.GEMINI_MODEL ?? "gemini-2.5-flash";
  const provider = (
    process.env.RADIO_EXTRACT_PROVIDER ?? "gemini"
  ).trim().toLowerCase();
  const fallback = (
    process.env.RADIO_EXTRACT_FALLBACK ?? ""
  ).trim().toLowerCase();
  const cloudflare = cloudflareConfig();
  const fallbackEnabled = fallback === "cloudflare" ||
    provider === "auto";
  const given = candidates ?? [];
  if (given.length > MAX_CANDIDATES) {
    throw new ValidationError("Invalid candidate count");
  }
  const limited = given.slice(0, MAX_CANDIDATES);

  const runGemini = async () => {
    if (apiKey === "") {
      throw new AppError("Gemini is not configured", 503);
    }
    const payload = await callGemini(
      apiKey,
      model,
      promptFor(transcript, limited),
      deadlineAt,
    );
    const text = modelText(payload);
    const resolved = await resolveIncidents(
      parseJson(text),
      limited,
      transcript,
    );
    return {
      result: {
        source,
        transcript,
        incidents: resolved.incidents.map((incident) => ({
          ...incident,
          fallback: false,
        })),
        decision: resolved.decision,
        provider: "gemini",
        fallbackReason: undefined,
      },
      incomplete: resolved.incomplete,
    };
  };

  const runCloudflare = async () => {
    if (!cloudflare) {
      throw new AppError("Cloudflare is not configured", 503);
    }
    const timeout = Math.max(
      1000,
      Math.min(
        envNumber("RADIO_CLOUDFLARE_TIMEOUT_MS", 9000),
        deadlineAt - Date.now(),
      ),
    );
    const raw = await callCloudflare(
      cloudflare,
      transcript,
      limited,
      timeout,
    );
    const resolved = await resolveIncidents(
      raw,
      limited,
      transcript,
    );
    return {
      source,
      transcript,
      incidents: capFallbackConfidence(
        resolved.incidents,
        fallbackConfidence(),
      ),
      decision: resolved.decision,
      provider: "cloudflare",
      fallbackReason: undefined,
    };
  };

  if (provider === "cloudflare") {
    return runCloudflare();
  }

  if (apiKey === "") {
    if (cloudflare && fallbackEnabled) {
      return runCloudflare();
    }
    throw new AppError("Gemini is not configured", 503);
  }

  try {
    const gemini = await runGemini();
    if (gemini.incomplete.length === 0) return gemini.result;
    const missing = gemini.incomplete.slice(0, 5);
    console.warn(JSON.stringify({
      event: "radio_extract_incomplete",
      provider: "gemini",
      missing,
      latencyMs: Date.now() - started,
    }));
    const partial = () => {
      const labels = missing.join(", ");
      return {
        ...gemini.result,
        decision: {
          ...gemini.result.decision,
          reason: [
            gemini.result.decision.reason,
            labels ? `Thiếu địa điểm: ${labels}` : "",
          ].filter(Boolean).join(" ").slice(0, 500),
        },
      };
    };
    if (!cloudflare || !fallbackEnabled || !incompleteFallbackEnabled()) {
      return partial();
    }
    try {
      const fallbackResult = await runCloudflare();
      if (
        fallbackResult.incidents.length === 0 &&
        gemini.result.incidents.length > 0
      ) {
        return partial();
      }
      console.info(JSON.stringify({
        event: "radio_extract_fallback",
        provider: "cloudflare",
        reason: "incomplete",
        missing,
        incidents: fallbackResult.incidents.length,
        latencyMs: Date.now() - started,
      }));
      return {
        ...fallbackResult,
        fallbackReason: "incomplete",
      };
    } catch (fallbackError) {
      console.warn(JSON.stringify({
        event: "radio_extract_error",
        provider: "cloudflare",
        cause: "fallback_failed",
        reason: "incomplete",
        message: fallbackError instanceof Error ?
          fallbackError.message.slice(0, 300) :
          String(fallbackError).slice(0, 300),
        latencyMs: Date.now() - started,
      }));
      return partial();
    }
  } catch (error) {
    const statusCode = error instanceof AppError ? error.statusCode : undefined;
    console.warn(JSON.stringify({
      event: "radio_extract_error",
      provider: "gemini",
      statusCode,
      message: error instanceof Error ?
        error.message.slice(0, 300) :
        String(error).slice(0, 300),
      latencyMs: Date.now() - started,
    }));
    if (
      cloudflare &&
      fallbackEnabled &&
      error instanceof AppError &&
      (error.statusCode === 429 || error.statusCode === 502)
    ) {
      try {
        const fallbackResult = await runCloudflare();
        console.warn(JSON.stringify({
          event: "radio_extract_fallback",
          provider: "cloudflare",
          reason: "provider_error",
          statusCode,
          incidents: fallbackResult.incidents.length,
          latencyMs: Date.now() - started,
        }));
        return {
          ...fallbackResult,
          fallbackReason: "provider_error",
        };
      } catch (fallbackError) {
        console.warn(JSON.stringify({
          event: "radio_extract_error",
          provider: "cloudflare",
          cause: "fallback_failed",
          reason: "provider_error",
          message: fallbackError instanceof Error ?
            fallbackError.message.slice(0, 300) :
            String(fallbackError).slice(0, 300),
          latencyMs: Date.now() - started,
        }));
        throw error;
      }
    }
    throw error;
  }
};

export {
  extractRadio,
  resolveIncidents,
  normalise,
  MAX_CANDIDATES,
  HCMC_BOUNDS,
  TYPES,
};
export type {Candidate, Incident, Source};
