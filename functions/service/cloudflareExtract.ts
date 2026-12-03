import {AppError} from "../utils/errors";

type Candidate = {
  name: string;
};

const SCHEMA = {
  type: "object",
  properties: {
    isTrafficIncident: {type: "boolean"},
    reason: {type: "string"},
    type: {
      type: ["string", "null"],
      enum: ["FLOOD", "ACCIDENT", "OBSTRUCTION", "CONGESTION", null],
    },
    roadText: {type: ["string", "null"]},
    locationText: {type: ["string", "null"]},
    fromText: {type: ["string", "null"]},
    toText: {type: ["string", "null"]},
    landmarkText: {type: ["string", "null"]},
    evidenceQuote: {type: ["string", "null"]},
    confidence: {type: "number", minimum: 0, maximum: 1},
    cleared: {type: "boolean"},
  },
  required: [
    "isTrafficIncident",
    "reason",
    "type",
    "roadText",
    "locationText",
    "evidenceQuote",
    "confidence",
    "cleared",
  ],
};
const SYSTEM = `Bạn là bộ lọc sự cố giao thông radio TP.HCM. Trả về JSON theo schema.
Chỉ true nếu có sự cố thực tế đang xảy ra tại TP.HCM với địa điểm cụ thể.
Nếu bản tin có tai nạn/ngập/chắn đường, chọn đúng loại gốc, không chọn CONGESTION phụ.
Nếu chỉ ùn tắc, chọn CONGESTION.
roadText là tên đường/cầu/ngã tư chính, không dùng tên phường/quận.
Nếu bản tin nêu đoạn giữa hai mốc ('từ A đến B', 'từ A hướng về B',
'giữa A và B'), điền fromText và toText bằng hai mốc.
Nếu chỉ nêu một mốc giao cắt, điền landmarkText.
Không đặt tên đường chính vào fromText/toText.
Nếu có danh sách ứng viên, chọn đúng một tên ứng viên
làm roadText.
locationText là roadText kèm mốc giao lộ/hướng đi nếu có.
evidenceQuote phải là đoạn nguyên văn trong bản tin, không diễn giải.
confidence là số thực 0..1, ví dụ 0.95, không dùng 95.
Nếu không phải sự cố, isTrafficIncident=false và
type/roadText/locationText/evidenceQuote phải là null.`;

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
    .map((candidate) => candidate.name)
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
): Promise<unknown> => {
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
        max_tokens: 300,
        response_format: {
          type: "json_schema",
          json_schema: {
            name: "traffic_extraction",
            schema: SCHEMA,
          },
        },
      }),
      signal: AbortSignal.timeout(20000),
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
  const isTraffic = parsed.isTrafficIncident === true;
  if (!isTraffic) {
    return {
      isTrafficIncident: false,
      reason: typeof parsed.reason === "string" ? parsed.reason : "",
      incidents: [],
    };
  }
  return {
    isTrafficIncident: true,
    reason: typeof parsed.reason === "string" ? parsed.reason : "",
    incidents: [{
      type: parsed.type,
      roadText: parsed.roadText,
      locationText: parsed.locationText,
      fromText: parsed.fromText,
      toText: parsed.toText,
      landmarkText: parsed.landmarkText,
      evidenceQuote: parsed.evidenceQuote,
      confidence: parsed.confidence,
      cleared: parsed.cleared === true,
    }],
  };
};

export {callCloudflare, config as cloudflareConfig};
export type {Config as CloudflareConfig};
