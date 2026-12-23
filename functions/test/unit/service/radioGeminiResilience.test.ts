import {
  extractRadio,
  geminiCircuitStatus,
  resetGeminiCircuit,
} from "../../../service/radio/radioExtractService";
import * as geoResolver from "../../../service/radio/radioGeoResolver";

const originalEnv = {...process.env};

const resetEnv = () => {
  for (const key of Object.keys(process.env)) {
    if (!(key in originalEnv)) delete process.env[key];
  }
  Object.assign(process.env, originalEnv);
};

const candidates = [{
  name: "Cộng Hòa",
  aliases: ["cong hoa"],
  lat: 10.75,
  lng: 106.68,
  kind: "road",
  points: [[10.75, 106.68], [10.78, 106.66]],
}];

const resolved = {
  accepted: true,
  grounded: true,
  reasons: [],
  ambiguity: {ambiguous: false, candidateCount: 1},
  resolved: {
    lat: 10.8,
    lng: 106.65,
    label: "Cộng Hòa",
    kind: "road",
    aliases: ["cong hoa"],
    locationPrecision: "segment",
    segmentId: "cong-hoa-0:10.8:106.65",
    entityId: "road:fixture",
    componentId: "road:fixture:c0",
    trafficRelevant: true,
    resolverVersion: 2,
  },
};

const transcript = "Xe đông trên đường Cộng Hòa.";

const jsonResponse = (
  payload: unknown,
  status = 200,
  headers: Record<string, string> = {},
) => ({
  ok: status >= 200 && status < 300,
  status,
  headers: {
    get: (name: string) => headers[name.toLowerCase()] ?? null,
  },
  json: async () => payload,
  text: async () => (
    typeof payload === "string" ? payload : JSON.stringify(payload)
  ),
});

const geminiResponse = (confidence = 0.92) =>
  jsonResponse({
    candidates: [{
      content: {
        parts: [{
          text: JSON.stringify({
            isTrafficIncident: true,
            reason: "ok",
            checks: [],
            incidents: [{
              type: "CONGESTION",
              roadText: "Cộng Hòa",
              evidenceQuote: transcript,
              confidence,
              cleared: false,
            }],
          }),
        }],
      },
    }],
  });

const cloudflareResponse = (confidence = 0.94) =>
  jsonResponse({
    choices: [{
      message: {
        content: JSON.stringify({
          isTrafficIncident: true,
          reason: "ok",
          incidents: [{
            type: "CONGESTION",
            roadText: "Cộng Hòa",
            locationText: "Cộng Hòa",
            evidenceQuote: transcript,
            confidence,
            cleared: false,
          }],
        }),
      },
    }],
  });

beforeEach(() => {
  resetEnv();
  resetGeminiCircuit();
  jest.restoreAllMocks();
  process.env.GEMINI_API_KEY = "test-key";
  process.env.GEMINI_MODEL = "gemini-test";
  process.env.RADIO_EXTRACT_PROVIDER = "gemini";
  process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
  process.env.RADIO_GEMINI_MAX_ATTEMPTS = "2";
  process.env.RADIO_GEMINI_RETRY_BASE_MS = "1";
  process.env.RADIO_GEMINI_CIRCUIT_FAILURES = "3";
  process.env.RADIO_GEMINI_CIRCUIT_COOLDOWN_MS = "1000";
  process.env.RADIO_GEMINI_QUOTA_COOLDOWN_MS = "5000";
  process.env.CLOUDFLARE_ACCOUNT_ID = "account";
  process.env.CLOUDFLARE_API_TOKEN = "token";
  process.env.CLOUDFLARE_MODEL = "cf-model";
  delete process.env.RADIO_FALLBACK_CONFIDENCE;
  global.fetch = jest.fn();
  jest.spyOn(geoResolver, "callGeoResolver").mockResolvedValue(resolved);
});

afterEach(() => {
  resetEnv();
  resetGeminiCircuit();
  jest.restoreAllMocks();
});

describe("Gemini resilience and Cloudflare parity", () => {
  it("retries a 429 response and succeeds with Gemini", async () => {
    jest.mocked(global.fetch)
      .mockResolvedValueOnce(jsonResponse({
        error: {
          code: 429,
          message: "You exceeded your current quota, please check your plan and billing details.",
        },
      }, 429) as never)
      .mockResolvedValueOnce(geminiResponse(0.93) as never);
    const result = await extractRadio({
      source: {station: "VOH3"},
      transcript,
      candidates,
    });
    expect(result.provider).toBe("gemini");
    expect(result.incidents[0].confidence).toBe(0.93);
    expect(result.geminiAttempts).toBe(2);
    expect(result.geminiRetries).toBe(1);
    expect(result.geminiCircuit.state).toBe("closed");
    expect(global.fetch).toHaveBeenCalledTimes(2);
  });

  it("falls back to Cloudflare at parity after 429 retries are exhausted", async () => {
    jest.mocked(global.fetch)
      .mockResolvedValueOnce(jsonResponse({
        error: {code: 429, message: "quota exceeded"},
      }, 429) as never)
      .mockResolvedValueOnce(jsonResponse({
        error: {code: 429, message: "quota exceeded"},
      }, 429) as never)
      .mockResolvedValueOnce(cloudflareResponse(0.94) as never);
    const result = await extractRadio({
      source: {station: "VOH3"},
      transcript,
      candidates,
    });
    expect(result.provider).toBe("cloudflare");
    expect(result.fallbackReason).toBe("provider_error");
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      confidence: 0.94,
      providerConfidence: 0.94,
      fallback: true,
    }));
    expect(result.geminiAttempts).toBe(2);
    expect(result.geminiRetries).toBe(1);
    expect(global.fetch).toHaveBeenCalledTimes(3);
  });

  it("opens the quota circuit and skips Gemini while open", async () => {
    process.env.RADIO_GEMINI_CIRCUIT_FAILURES = "1";
    process.env.RADIO_GEMINI_MAX_ATTEMPTS = "1";
    jest.mocked(global.fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("generativelanguage")) {
        return jsonResponse({
          error: {
            code: 429,
            message: "You exceeded your current quota, please check your plan and billing details.",
          },
        }, 429) as never;
      }
      return cloudflareResponse(0.94) as never;
    });
    const first = await extractRadio({
      source: {station: "VOH3"},
      transcript,
      candidates,
    });
    expect(first.provider).toBe("cloudflare");
    expect(first.geminiCircuit.state).toBe("open");
    expect(geminiCircuitStatus().state).toBe("open");
    expect(global.fetch).toHaveBeenCalledTimes(2);
    jest.mocked(global.fetch).mockClear();
    const second = await extractRadio({
      source: {station: "VOH3"},
      transcript,
      candidates,
    });
    expect(second.provider).toBe("cloudflare");
    expect(second.geminiCircuit.state).toBe("open");
    const calls = jest.mocked(global.fetch).mock.calls.map(([url]) => String(url));
    expect(calls).toHaveLength(1);
    expect(calls[0]).not.toContain("generativelanguage");
  });

  it("closes the circuit after cooldown and a successful probe", async () => {
    process.env.RADIO_GEMINI_CIRCUIT_FAILURES = "1";
    process.env.RADIO_GEMINI_MAX_ATTEMPTS = "1";
    process.env.RADIO_GEMINI_CIRCUIT_COOLDOWN_MS = "200";
    process.env.RADIO_GEMINI_QUOTA_COOLDOWN_MS = "200";
    let mode = "fail";
    jest.mocked(global.fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("generativelanguage")) {
        if (mode === "fail") {
          return jsonResponse({
            error: {code: 429, message: "quota exceeded"},
          }, 429) as never;
        }
        return geminiResponse(0.93) as never;
      }
      return cloudflareResponse(0.94) as never;
    });
    const first = await extractRadio({
      source: {station: "VOH3"},
      transcript,
      candidates,
    });
    expect(first.geminiCircuit.state).toBe("open");
    mode = "ok";
    await new Promise((resolve) => setTimeout(resolve, 250));
    const second = await extractRadio({
      source: {station: "VOH3"},
      transcript,
      candidates,
    });
    expect(second.provider).toBe("gemini");
    expect(second.geminiCircuit.state).toBe("closed");
    expect(second.incidents[0].confidence).toBe(0.93);
  });

  it("does not cap Cloudflare confidence by default", async () => {
    process.env.RADIO_EXTRACT_PROVIDER = "cloudflare";
    jest.mocked(global.fetch).mockResolvedValue(
      cloudflareResponse(0.95) as never,
    );
    const result = await extractRadio({
      source: {station: "VOH3"},
      transcript,
      candidates,
    });
    expect(result.provider).toBe("cloudflare");
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      confidence: 0.95,
      providerConfidence: 0.95,
      fallback: true,
    }));
  });
});
