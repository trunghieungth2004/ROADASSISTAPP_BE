import {AppError} from "../../utils/errors";

type Candidate = {
  id?: string | null;
  name: string;
};

const INCIDENT_SCHEMA = {
  type: "object",
  properties: {
    type: {
      type: "string",
      enum: ["FLOOD", "ACCIDENT", "OBSTRUCTION", "CONGESTION"],
    },
    roadText: {type: "string"},
    candidateId: {type: "string"},
    locationText: {type: "string"},
    fromText: {type: "string"},
    toText: {type: "string"},
    nearText: {type: "string"},
    directionText: {type: "string"},
    landmarkText: {type: "string"},
    localityText: {type: "string"},
    evidenceQuote: {type: "string"},
    confidence: {type: "number", minimum: 0, maximum: 1},
    cleared: {type: "boolean"},
  },
  required: ["type", "roadText", "locationText", "evidenceQuote", "confidence"],
};

const SCHEMA = {
  type: "object",
  properties: {
    isTrafficIncident: {type: "boolean"},
    reason: {type: "string"},
    incidents: {
      type: "array",
      items: INCIDENT_SCHEMA,
    },
  },
  required: ["isTrafficIncident", "reason", "incidents"],
};
const SYSTEM = `Bạn là bộ lọc sự cố giao thông radio TP.HCM. Trả về JSON theo schema.
Chỉ true nếu có sự cố thực tế đang xảy ra tại TP.HCM hiện tại với địa điểm cụ thể.
Bản tin có thể xen kẽ tỉnh/thành khác; bỏ qua các đoạn nói về địa danh nằm
ngoài TP.HCM hiện tại, kể cả khi tên đường trùng với đường ở TP.HCM.
Không loại địa điểm chỉ vì tên tỉnh cũ Bình Dương, Bà Rịa–Vũng Tàu hoặc
tên đường/cầu nằm trong hay cắt qua TP.HCM hiện tại.
Nếu bản tin có tai nạn/ngập/chắn đường, chọn đúng loại gốc, không chọn CONGESTION phụ.
Nếu chỉ ùn tắc, chọn CONGESTION.
CONGESTION hợp lệ khi một địa điểm cụ thể được mô tả là xe đông, di chuyển chậm,
xếp hàng dài, dồn ứ, kẹt xe, ùn tắc hoặc mật độ đỏ trên camera.
Một địa điểm khác thông thoáng/ổn định không được dùng để bỏ qua địa điểm đang đông chậm.
Nếu bản tin nêu nhiều địa điểm, trả về mỗi địa điểm thành một object trong incidents.
Không gộp nhiều địa điểm vào một object.
roadText là tên đường/cầu/ngã tư chính, không dùng tên phường/quận.
Nếu bản tin nêu đoạn giữa hai mốc ('từ A đến B', 'từ A hướng về B',
'giữa A và B'), điền fromText và toText bằng hai mốc.
nearText là mốc dùng 'gần', 'cạnh', 'ngay chân', 'trước', 'sau', 'đối diện'.
directionText chỉ là hướng di chuyển như 'hướng đi Tây Ninh', 'hướng về
Đồng Nai'; không dùng directionText làm địa điểm sự cố. Nếu mốc là giao lộ
hoặc đường cụ thể trên tuyến thì đưa vào toText hoặc landmarkText.
landmarkText là mốc cụ thể khác không phải đầu/cuối đoạn.
localityText là phường/xã/quận/huyện/tỉnh/thành phố hoặc tên tỉnh cũ như
Bình Dương, Bà Rịa–Vũng Tàu, TP.HCM nếu bản tin nêu rõ.
Nếu chỉ nêu một mốc giao cắt, điền landmarkText.
Không đặt tên đường chính vào fromText/toText.
Mọi trường manh mối phải được lấy từ evidenceQuote hoặc câu liền kề.
Nếu có danh sách ứng viên, chọn đúng tên ứng viên làm roadText.
locationText là roadText kèm mốc giao lộ/hướng đi nếu có.
evidenceQuote phải là đoạn nguyên văn trong bản tin, không diễn giải.
evidenceQuote phải chứa tên đường hoặc mốc địa điểm cụ thể; không chọn ứng viên
chỉ xuất hiện ở lời chào, quảng cáo hoặc cuối bản tin.
confidence là số thực 0..1, ví dụ 0.95, không dùng 95.
Chỉ dùng confidence từ 0.90 đến 0.99 khi rõ ràng; 0.85 khi đông chậm nhẹ nhưng địa điểm cụ thể;
từ 0.70 đến 0.84 khi còn mơ hồ; dưới 0.70 thì không nên trả về.
Không thổi phồng confidence; nêu lý do ngắn trong reason.
Nếu không phải sự cố, isTrafficIncident=false và incidents=[].
Nếu bản tin chỉ mô tả một địa điểm, incidents có đúng một object.`;

type Config = {
  baseUrl: string;
  token: string;
  model: string;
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
    throw new AppError("Cloudflare returned invalid JSON", 502);
  }
};

const config = (): Config | null => {
  const account = (process.env.CLOUDFLARE_ACCOUNT_ID ?? "").trim();
  const token = (process.env.CLOUDFLARE_API_TOKEN ?? "").trim();
  const model = (
    process.env.CLOUDFLARE_MODEL ??
    "@cf/mistralai/mistral-small-3.1-24b-instruct"
  ).trim();
  const baseUrl = (
    process.env.CLOUDFLARE_BASE_URL ??
    (account ?
      `https://api.cloudflare.com/client/v4/accounts/${account}/ai/v1` :
      "")
  ).trim();
  if (!baseUrl || !token || !model) return null;
  return {baseUrl, token, model};
};

const promptFor = (
  transcript: string,
  candidates: Candidate[],
): string => {
  const names = candidates
    .slice(0, 10)
    .map((candidate) =>
      candidate.id ?
        `${candidate.name} [id=${candidate.id}]` :
        candidate.name,
    )
    .filter(Boolean);
  const lines = [];
  if (names.length > 0) {
    lines.push(`Ứng viên: ${names.join(", ")}`);
  }
  lines.push(`Bản tin: ${transcript}`);
  return lines.join("\n");
};

const callCloudflare = async (
  settings: Config,
  transcript: string,
  candidates: Candidate[],
  timeoutMs?: number,
): Promise<unknown> => {
  const configuredTimeout = Number(
    process.env.RADIO_CLOUDFLARE_TIMEOUT_MS ?? 9000,
  );
  const timeout = Math.max(
    1000,
    Number.isFinite(configuredTimeout) ? configuredTimeout : 9000,
  );
  const effectiveTimeout = timeoutMs === undefined ?
    timeout :
    Math.max(1000, Math.min(timeout, timeoutMs));
  let response: Response;
  try {
    response = await fetch(`${settings.baseUrl}/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Authorization": `Bearer ${settings.token}`,
      },
      body: JSON.stringify({
        model: settings.model,
        messages: [
          {role: "system", content: SYSTEM},
          {
            role: "user",
            content: promptFor(transcript, candidates),
          },
        ],
        temperature: 0,
        max_tokens: 700,
        response_format: {
          type: "json_schema",
          json_schema: {
            name: "traffic_extraction",
            schema: SCHEMA,
          },
        },
      }),
      signal: AbortSignal.timeout(effectiveTimeout),
    });
  } catch {
    throw new AppError("Cloudflare request failed", 502);
  }
  if (response.status === 429) {
    throw new AppError("Cloudflare rate limited", 429);
  }
  if (!response.ok) {
    throw new AppError(
      `Cloudflare request failed: ${response.status}`,
      502,
    );
  }
  const payload = await response.json() as {
    choices?: Array<{message?: {content?: unknown}}>;
  };
  const content = payload.choices?.[0]?.message?.content;
  if (typeof content !== "string" || content.trim() === "") {
    throw new AppError("Cloudflare returned no content", 502);
  }
  const parsed = parseJson(content) as Record<string, unknown>;
  if (typeof parsed !== "object" || parsed === null) {
    throw new AppError("Cloudflare returned invalid content", 502);
  }
  const reason = typeof parsed.reason === "string" ? parsed.reason : "";
  const isTraffic = parsed.isTrafficIncident === true;
  if (!isTraffic) {
    return {
      isTrafficIncident: false,
      reason,
      incidents: [],
    };
  }
  const rawIncidents = (
    Array.isArray(parsed.incidents) ? parsed.incidents : []
  ).filter(
    (item) => typeof item === "object" && item !== null,
  ) as Array<Record<string, unknown>>;
  const incidents = rawIncidents.map((item) => ({
    type: item.type,
    roadText: item.roadText,
    candidateId: item.candidateId,
    locationText: item.locationText,
    fromText: item.fromText,
    toText: item.toText,
    nearText: item.nearText,
    directionText: item.directionText,
    landmarkText: item.landmarkText,
    localityText: item.localityText,
    evidenceQuote: item.evidenceQuote,
    confidence: item.confidence,
    cleared: item.cleared === true,
  }));
  if (incidents.length === 0 && parsed.type) {
    incidents.push({
      type: parsed.type,
      roadText: parsed.roadText,
      candidateId: parsed.candidateId,
      locationText: parsed.locationText,
      fromText: parsed.fromText,
      toText: parsed.toText,
      nearText: parsed.nearText,
      directionText: parsed.directionText,
      landmarkText: parsed.landmarkText,
      localityText: parsed.localityText,
      evidenceQuote: parsed.evidenceQuote,
      confidence: parsed.confidence,
      cleared: parsed.cleared === true,
    });
  }
  return {
    isTrafficIncident: true,
    reason,
    incidents,
  };
};

export {callCloudflare, config as cloudflareConfig};
export type {Config as CloudflareConfig};
