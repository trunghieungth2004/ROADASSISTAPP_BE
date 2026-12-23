import {AppError, ValidationError} from "../../utils/errors";
import {callCloudflare, cloudflareConfig} from "./cloudflareExtract";
import {insideHcmc} from "./hcmcBoundary";
import {callGeoResolver} from "./radioGeoResolver";
import {
  classifyType,
  isForecastQuote,
  isGenericRadioLocation,
  outsideRegionCue,
  quoteSupportsLabel,
} from "./radioIncidentRules";
import {containsTerm, normalise} from "./radioText";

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
const MAX_CANDIDATES = 50;

type Candidate = {
  id?: string | null;
  name: string;
  aliases?: string[];
  lat: number;
  lng: number;
  kind?: string;
  points?: number[][];
  components?: number[][][];
  entityIds?: string[];
  componentIds?: string[];
  componentScopes?: string[][];
  ambiguous?: boolean;
  generic?: boolean;
  inHcmc?: boolean;
  manual?: boolean;
  componentCount?: number;
  componentSpanMeters?: number;
  trafficRelevant?: boolean;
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
  entityId?: string;
  componentId?: string;
  trafficRelevant?: boolean;
  resolverVersion?: number;
  matchMethod?: string;
  matchScore?: number;
  matchMargin?: number;
  collisionCount?: number;
};

type Decision = {
  isTrafficIncident: boolean;
  reason: string;
};

type ResolvedPoint = {
  lat: number;
  lng: number;
  label: string;
  kind?: string;
  segmentId?: string;
  locationPrecision?: string;
  aliases: string[];
  entityId?: string;
  componentId?: string;
  trafficRelevant?: boolean;
  grounded?: boolean;
  resolverVersion?: number;
  matchMethod?: string;
  matchScore?: number;
  matchMargin?: number;
  collisionCount?: number;
  matchAlias?: string;
  matchQuery?: string;
};

type ResolverTelemetry = {
  calls: number;
  totalLatencyMs: number;
  rejections: number;
  rejectionReasons: Record<string, number>;
};

type ExtractionTelemetry = {
  resolver: ResolverTelemetry;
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
          candidateId: {type: "STRING"},
          fromText: {type: "STRING"},
          toText: {type: "STRING"},
          nearText: {type: "STRING"},
          directionText: {type: "STRING"},
          landmarkText: {type: "STRING"},
          localityText: {type: "STRING"},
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

const envNumber = (name: string, fallback: number): number => {
  const value = Number(process.env[name] ?? fallback);
  return Number.isFinite(value) ? value : fallback;
};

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
    id: candidate.id ?? null,
    name: candidate.name,
    aliases: (candidate.aliases ?? []).slice(0, 6),
    kind: candidate.kind ?? null,
  }));
  const template = `Bạn là bộ phân loại và trích xuất sự cố giao thông từ bản tin radio tiếng Việt.
Quyết định bản tin có mô tả một sự cố giao thông thực tế đang xảy ra tại khu vực
TP.HCM hiện tại hay không.
Bản tin có thể xen kẽ nhiều địa phương; chỉ trích xuất sự cố có địa điểm và nội dung
thuộc TP.HCM hiện tại (gồm TP.HCM cũ, Bình Dương cũ, Bà Rịa–Vũng Tàu cũ). Bỏ qua
hoàn toàn các đoạn nói về tỉnh/thành hoặc địa danh nằm ngoài TP.HCM hiện tại,
kể cả khi tên đường/cầu trùng với đường ở TP.HCM. Không loại địa điểm chỉ vì tên
tỉnh cũ như Bình Dương, Bà Rịa–Vũng Tàu hoặc tên đường/cầu nằm trong hay cắt qua
TP.HCM hiện tại; hệ thống sẽ kiểm tra ranh giới hành chính và hình học sau khi
trích xuất.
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
Với mỗi sự cố, trả về: type, roadText, candidateId (nếu ứng viên có id),
fromText, toText, nearText, directionText, landmarkText, localityText, locationText,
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
nearText là mốc được nêu bằng 'gần', 'cạnh', 'ngay chân', 'trước', 'sau',
'đối diện' (ví dụ 'gần chợ Bến Thành', 'cạnh cầu vượt').
directionText chỉ là hướng di chuyển như 'hướng đi Tây Ninh', 'hướng về
Đồng Nai', 'về phía Bình Dương'; không bao giờ dùng directionText làm địa
điểm sự cố. Nếu mốc là giao lộ/đường cụ thể trên tuyến (ví dụ 'hướng về
ngã tư Bảy Hiền') thì đưa mốc đó vào toText hoặc landmarkText, không đưa
vào directionText.
landmarkText là mốc cụ thể khác không phải đầu/cuối đoạn.
localityText là tên phường/xã/quận/huyện/tỉnh/thành phố hoặc tên tỉnh cũ
như Bình Dương, Bà Rịa–Vũng Tàu, TP.HCM nếu bản tin nêu rõ.
locationText là tên đầy đủ để geocode, gồm đường và các mốc nếu có.
evidenceQuote phải là một đoạn nguyên văn trong bản tin, tối đa 300 ký tự.
evidenceQuote phải chứa tên đường/cầu hoặc mốc địa điểm cụ thể của sự cố;
không dùng tên ứng viên chỉ xuất hiện ở lời chào, quảng cáo hoặc cuối bản tin.
Mọi trường manh mối phải được lấy từ chính evidenceQuote hoặc câu liền kề,
không suy đoán từ lời chào, quảng cáo hay phần cuối bản tin.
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
Ví dụ âm: 'Kẹt xe trên một cây cầu và sân bay ngoài TP.HCM.'
→ false, vì địa điểm nằm ngoài TP.HCM.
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

const textValue = (value: unknown): string =>
  typeof value === "string" ? value.trim() : "";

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
  const paddedWanted = ` ${wanted} `;
  for (const [alias, candidate] of index) {
    if (GENERIC_ALIASES.has(alias)) continue;
    const paddedAlias = ` ${alias} `;
    if (paddedWanted.includes(paddedAlias) || paddedAlias.includes(paddedWanted)) {
      if (alias.length > bestLength) {
        best = candidate;
        bestLength = alias.length;
      }
    }
  }
  return best;
};

const resolverPayload = (
  row: Record<string, unknown>,
  quote: string,
): Record<string, unknown> => ({
  type: textValue(row.type).toUpperCase(),
  roadText: textValue(row.roadText),
  candidateId: textValue(row.candidateId),
  fromText: textValue(row.fromText),
  toText: textValue(row.toText),
  nearText: textValue(row.nearText),
  directionText: textValue(row.directionText),
  landmarkText: textValue(row.landmarkText),
  localityText: textValue(row.localityText),
  locationText: textValue(row.locationText),
  evidenceQuote: quote,
});

const recordResolverRejection = (
  telemetry: ResolverTelemetry,
  reasons: string[] | undefined,
): void => {
  telemetry.rejections += 1;
  for (const reason of reasons ?? ["unknown"]) {
    telemetry.rejectionReasons[reason] =
      (telemetry.rejectionReasons[reason] ?? 0) + 1;
  }
};

const callIncidentResolver = async (
  row: Record<string, unknown>,
  quote: string,
  transcript: string,
  telemetry: ResolverTelemetry,
): Promise<ResolvedPoint | null> => {
  const started = Date.now();
  telemetry.calls += 1;
  try {
    const remote = await callGeoResolver(
      transcript,
      resolverPayload(row, quote),
    );
    telemetry.totalLatencyMs += Date.now() - started;
    if (!remote.accepted || !remote.resolved) {
      recordResolverRejection(telemetry, remote.reasons);
      console.info(JSON.stringify({
        event: "radio_geo_resolver_rejected",
        reasons: remote.reasons ?? [],
        roadText: textValue(row.roadText),
        ambiguity: remote.ambiguity ?? {},
      }));
      return null;
    }
    const location = remote.resolved;
    if (!Number.isFinite(location.lat) || !Number.isFinite(location.lng)) {
      return null;
    }
    if (remote.grounded === false || location.grounded === false) {
      return null;
    }
    if (location.trafficRelevant === false) {
      return null;
    }
    return {
      lat: location.lat,
      lng: location.lng,
      label: location.label,
      kind: location.kind,
      locationPrecision: location.locationPrecision,
      segmentId: location.segmentId ?? undefined,
      aliases: Array.isArray(location.aliases) ? location.aliases : [],
      entityId: location.entityId ?? undefined,
      componentId: location.componentId ?? undefined,
      trafficRelevant: location.trafficRelevant,
      grounded: location.grounded,
      resolverVersion: location.resolverVersion ?? 2,
      matchMethod: location.matchMethod,
      matchScore: location.matchScore,
      matchMargin: location.matchMargin,
      collisionCount: location.collisionCount,
      matchAlias: location.matchAlias,
      matchQuery: location.matchQuery,
    };
  } catch (error) {
    telemetry.totalLatencyMs += Date.now() - started;
    recordResolverRejection(telemetry, ["resolver_error"]);
    console.warn(JSON.stringify({
      event: "radio_geo_resolver_error",
      message: error instanceof Error ?
        error.message.slice(0, 300) : String(error).slice(0, 300),
    }));
    return null;
  }
};

const incidentKeys = (
  resolved: ResolvedPoint,
  matchedCandidate: Candidate | undefined,
): string[] => [
  resolved.label,
  resolved.matchAlias ?? "",
  resolved.matchQuery ?? "",
  ...(matchedCandidate?.aliases ?? []),
  ...resolved.aliases,
]
  .map((value) => normalise(value))
  .filter((key) => key.length >= 4);

const parseIncident = async (
  row: Record<string, unknown>,
  transcriptText: string,
  transcript: string,
  index: Map<string, Candidate>,
  telemetry: ResolverTelemetry,
): Promise<Incident | null> => {
  const declaredType = String(row.type ?? "").toUpperCase();
  const confidence = Number(row.confidence);
  const cleared = row.cleared === true;
  const quote = textValue(row.evidenceQuote ?? row.quote).slice(0, 500);
  const quoteText = normalise(quote);
  if (!TYPES.has(declaredType) || !quoteText) return null;
  if (!transcriptText.includes(quoteText)) return null;
  if (isForecastQuote(quoteText)) return null;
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
  const resolved = await callIncidentResolver(
    row,
    quote,
    transcript,
    telemetry,
  );
  if (resolved === null) return null;
  if (!inHcmc(resolved.lat, resolved.lng)) return null;
  if (isGenericRadioLocation(
    resolved.label,
    resolved.kind,
    resolved.locationPrecision,
  )) {
    return null;
  }
  const matchedCandidate = findCandidate(resolved.label, index);
  const supportedAliases = [
    ...(matchedCandidate?.aliases ?? []),
    ...resolved.aliases,
  ];
  if (!incidentKeys(resolved, matchedCandidate)
    .some((key) => containsTerm(transcriptText, key))) {
    return null;
  }
  const quoteGrounded = quoteSupportsLabel(
    quoteText,
    resolved.label,
    supportedAliases,
  );
  const resolvedConfidence = quoteGrounded ?
    confidence : Math.min(confidence, 0.85);
  const severity = textValue(row.severity).toUpperCase();
  const resolvedSeverity = type === "CONGESTION" ?
    (SEVERITIES.has(severity) ? severity : "MEDIUM") : undefined;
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
    ...(resolved.entityId !== undefined ? {entityId: resolved.entityId} : {}),
    ...(resolved.componentId !== undefined ? {componentId: resolved.componentId} : {}),
    ...(resolved.trafficRelevant !== undefined ? {trafficRelevant: resolved.trafficRelevant} : {}),
    ...(resolved.resolverVersion !== undefined ? {resolverVersion: resolved.resolverVersion} : {}),
    ...(resolved.matchMethod !== undefined ? {matchMethod: resolved.matchMethod} : {}),
    ...(resolved.matchScore !== undefined ? {matchScore: resolved.matchScore} : {}),
    ...(resolved.matchMargin !== undefined ? {matchMargin: resolved.matchMargin} : {}),
    ...(resolved.collisionCount !== undefined ? {collisionCount: resolved.collisionCount} : {}),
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
  telemetry: ExtractionTelemetry;
}> => {
  const telemetry: ExtractionTelemetry = {
    resolver: {
      calls: 0,
      totalLatencyMs: 0,
      rejections: 0,
      rejectionReasons: {},
    },
  };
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
      telemetry,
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
      telemetry.resolver,
    );
    if (incident === null) continue;
    const locationKey = incident.componentId ??
      incident.segmentId ??
      `${incident.lat.toFixed(3)}:${incident.lng.toFixed(3)}`;
    const key = (
      `${incident.type}:` +
      `${incident.entityId ?? normalise(incident.matchedLabel ?? "")}:` +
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
    telemetry,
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

type GeminiCircuitStatus = {
  state: string;
  failures: number;
  threshold: number;
  openUntil: string | null;
  cooldownMs: number;
  cooldownSeconds: number;
  lastStatus: number;
  lastOpenedAt: string | null;
};

type GeminiCallResult = {
  payload: unknown;
  attempts: number;
  retries: number;
};

const geminiCircuit = {
  failures: 0,
  openUntil: 0,
  lastOpenedAt: 0,
  lastStatus: 0,
};

const geminiCircuitThreshold = (): number =>
  Math.max(
    1,
    Math.min(20, Math.floor(envNumber("RADIO_GEMINI_CIRCUIT_FAILURES", 3))),
  );

const geminiCircuitCooldownMs = (): number =>
  Math.max(1, envNumber("RADIO_GEMINI_CIRCUIT_COOLDOWN_MS", 300000));

const geminiQuotaCooldownMs = (): number =>
  Math.max(
    geminiCircuitCooldownMs(),
    envNumber("RADIO_GEMINI_QUOTA_COOLDOWN_MS", 900000),
  );

const geminiCircuitStatus = (): GeminiCircuitStatus => {
  const now = Date.now();
  const threshold = geminiCircuitThreshold();
  const open = now < geminiCircuit.openUntil;
  const state = open ?
    "open" :
    (geminiCircuit.failures >= threshold ? "half_open" : "closed");
  const cooldownMs = Math.max(0, geminiCircuit.openUntil - now);
  return {
    state,
    failures: geminiCircuit.failures,
    threshold,
    openUntil: geminiCircuit.openUntil ?
      new Date(geminiCircuit.openUntil).toISOString() : null,
    cooldownMs,
    cooldownSeconds: Math.ceil(cooldownMs / 1000),
    lastStatus: geminiCircuit.lastStatus,
    lastOpenedAt: geminiCircuit.lastOpenedAt ?
      new Date(geminiCircuit.lastOpenedAt).toISOString() : null,
  };
};

const resetGeminiCircuit = (): void => {
  geminiCircuit.failures = 0;
  geminiCircuit.openUntil = 0;
  geminiCircuit.lastOpenedAt = 0;
  geminiCircuit.lastStatus = 0;
};

const recordGeminiSuccess = (): void => {
  if (geminiCircuit.failures > 0 || geminiCircuit.openUntil > 0) {
    console.info(JSON.stringify({
      event: "radio_gemini_circuit_close",
    }));
  }
  geminiCircuit.failures = 0;
  geminiCircuit.openUntil = 0;
  geminiCircuit.lastOpenedAt = 0;
  geminiCircuit.lastStatus = 200;
};

const geminiQuotaBody = (body: string): boolean =>
  /quota|billing|resource_exhausted/i.test(body);

const recordGeminiQuotaFailure = (status: number, body: string): void => {
  geminiCircuit.lastStatus = status;
  geminiCircuit.failures += 1;
  const threshold = geminiCircuitThreshold();
  if (geminiCircuit.failures >= threshold) {
    const quota = geminiQuotaBody(body);
    const cooldownMs = quota ?
      geminiQuotaCooldownMs() :
      geminiCircuitCooldownMs();
    const now = Date.now();
    geminiCircuit.openUntil = now + cooldownMs;
    geminiCircuit.lastOpenedAt = now;
    console.warn(JSON.stringify({
      event: "radio_gemini_circuit_open",
      failures: geminiCircuit.failures,
      threshold,
      status,
      quota,
      cooldownMs,
    }));
  }
};

const retryableGeminiStatus = (status: number): boolean =>
  status === 429 || status >= 500;

const geminiRetryDelay = (
  response: Response | null,
  attempt: number,
  retryBase: number,
  deadlineAt: number,
): number | null => {
  const remaining = deadlineAt - Date.now();
  if (remaining <= 1500) return null;
  const status = response?.status ?? 0;
  const multiplier = status === 429 ? 2 ** attempt : attempt + 1;
  let delay = Math.min(5000, retryBase * multiplier);
  const retryAfter = (
    response !== null &&
    typeof response.headers?.get === "function" ?
      response.headers.get("retry-after") : null
  );
  if (retryAfter !== null && retryAfter !== undefined) {
    const seconds = Number(retryAfter);
    if (Number.isFinite(seconds) && seconds >= 0) {
      delay = Math.min(5000, seconds * 1000);
    }
  }
  return remaining - delay > 1500 ? delay : null;
};

const callGemini = async (
  apiKey: string,
  model: string,
  prompt: string,
  deadlineAt: number,
): Promise<GeminiCallResult> => {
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
  const openCircuit = geminiCircuitStatus();
  if (openCircuit.state === "open") {
    console.warn(JSON.stringify({
      event: "radio_gemini_circuit_skip",
      state: openCircuit.state,
      cooldownSeconds: openCircuit.cooldownSeconds,
    }));
    throw new AppError("Gemini circuit open", 429, {
      geminiCircuit: openCircuit,
      geminiAttempts: 0,
      geminiRetries: 0,
    });
  }
  const timeoutCap = Math.max(
    1000,
    envNumber("RADIO_GEMINI_TIMEOUT_MS", 15000),
  );
  const maxAttempts = Math.max(
    1,
    Math.min(3, Math.floor(envNumber("RADIO_GEMINI_MAX_ATTEMPTS", 2))),
  );
  const retryBase = Math.max(
    1,
    envNumber("RADIO_GEMINI_RETRY_BASE_MS", 500),
  );
  const started = Date.now();
  let lastStatus = 0;
  let lastErrorBody = "";
  let attempts = 0;
  const details = () => ({
    geminiCircuit: geminiCircuitStatus(),
    geminiAttempts: attempts,
    geminiRetries: Math.max(0, attempts - 1),
  });
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    if (deadlineAt - Date.now() < 1000) {
      console.warn(JSON.stringify({
        event: "radio_gemini_error",
        attempt: attempt + 1,
        cause: "deadline_exceeded",
        latencyMs: Date.now() - started,
      }));
      throw new AppError("Gemini deadline exceeded", 502, details());
    }
    attempts = attempt + 1;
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
        throw new AppError("Gemini request timed out", 502, details());
      }
      const delay = attempt + 1 < maxAttempts ?
        geminiRetryDelay(null, attempt, retryBase, deadlineAt) : null;
      if (delay !== null) {
        await sleep(delay);
        continue;
      }
      throw new AppError("Gemini request failed", 502, details());
    }
    lastStatus = response.status;
    if (response.ok) {
      const payload = await response.json();
      recordGeminiSuccess();
      return {
        payload,
        attempts,
        retries: Math.max(0, attempts - 1),
      };
    }
    lastErrorBody = await responseErrorBody(response);
    console.warn(JSON.stringify({
      event: "radio_gemini_error",
      attempt: attempt + 1,
      status: response.status,
      body: lastErrorBody,
      latencyMs: Date.now() - started,
    }));
    if (!retryableGeminiStatus(response.status)) break;
    const delay = attempt + 1 < maxAttempts ?
      geminiRetryDelay(response, attempt, retryBase, deadlineAt) : null;
    if (delay === null) break;
    await sleep(delay);
  }
  if (lastStatus === 429) {
    recordGeminiQuotaFailure(429, lastErrorBody);
    throw new AppError("Gemini rate limited", 429, details());
  }
  throw new AppError(`Gemini request failed: ${lastStatus}`, 502, details());
};

const fallbackConfidence = (): number => {
  const raw = Number(process.env.RADIO_FALLBACK_CONFIDENCE ?? 1);
  if (!Number.isFinite(raw)) return 1;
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

const providerFallbackError = (
  original: unknown,
  fallbackError: unknown,
): AppError => {
  const originalMessage = original instanceof Error ?
    original.message : String(original);
  const fallbackMessage = fallbackError instanceof Error ?
    fallbackError.message : String(fallbackError);
  const originalStatus = original instanceof AppError ?
    original.statusCode : 502;
  return new AppError(
    `${originalMessage}; Cloudflare fallback failed: ${fallbackMessage}`
      .slice(0, 500),
    originalStatus,
    {
      fallbackProvider: "cloudflare",
      fallbackMessage: fallbackMessage.slice(0, 300),
    },
  );
};

const geminiErrorTelemetry = (
  error: unknown,
  attempts: number,
  retries: number,
): {geminiAttempts: number; geminiRetries: number} => {
  let nextAttempts = attempts;
  let nextRetries = retries;
  if (
    error instanceof AppError &&
    typeof error.errors === "object" &&
    error.errors !== null
  ) {
    const payload = error.errors as Record<string, unknown>;
    const attemptsValue = Number(payload.geminiAttempts);
    const retriesValue = Number(payload.geminiRetries);
    if (Number.isFinite(attemptsValue)) nextAttempts = attemptsValue;
    if (Number.isFinite(retriesValue)) nextRetries = retriesValue;
  }
  return {
    geminiAttempts: nextAttempts,
    geminiRetries: nextRetries,
  };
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
  let geminiAttempts = 0;
  let geminiRetries = 0;
  const geminiTelemetry = () => ({
    geminiCircuit: geminiCircuitStatus(),
    geminiAttempts,
    geminiRetries,
  });

  const runGemini = async () => {
    if (apiKey === "") {
      throw new AppError("Gemini is not configured", 503);
    }
    const call = await callGemini(
      apiKey,
      model,
      promptFor(transcript, limited),
      deadlineAt,
    );
    geminiAttempts = call.attempts;
    geminiRetries = call.retries;
    const payload = call.payload;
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
        resolverEngine: "spatialite",
        fallbackReason: undefined,
        resolverLatencyMs: resolved.telemetry.resolver.totalLatencyMs,
        telemetry: resolved.telemetry,
        ...geminiTelemetry(),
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
      resolverEngine: "spatialite",
      fallbackReason: undefined,
      resolverLatencyMs: resolved.telemetry.resolver.totalLatencyMs,
      telemetry: resolved.telemetry,
      ...geminiTelemetry(),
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
    const parsedTelemetry = geminiErrorTelemetry(
      error,
      geminiAttempts,
      geminiRetries,
    );
    geminiAttempts = parsedTelemetry.geminiAttempts;
    geminiRetries = parsedTelemetry.geminiRetries;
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
        const fallbackMessage = fallbackError instanceof Error ?
          fallbackError.message : String(fallbackError);
        console.warn(JSON.stringify({
          event: "radio_extract_error",
          provider: "cloudflare",
          cause: "fallback_failed",
          reason: "provider_error",
          message: fallbackMessage.slice(0, 300),
          latencyMs: Date.now() - started,
        }));
        throw providerFallbackError(error, fallbackError);
      }
    }
    throw error;
  }
};

export {
  extractRadio,
  resolveIncidents,
  normalise,
  geminiCircuitStatus,
  resetGeminiCircuit,
  MAX_CANDIDATES,
  HCMC_BOUNDS,
  TYPES,
};
export type {Candidate, Incident, Source};
