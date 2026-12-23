import {extractRadio, resolveIncidents} from "../../../service/radio/radioExtractService";
import {
  callGeoResolver,
  resolverUrl,
} from "../../../service/radio/radioGeoResolver";

const originalEnv = {...process.env};

const resetEnv = () => {
  for (const key of Object.keys(process.env)) {
    if (!(key in originalEnv)) delete process.env[key];
  }
  Object.assign(process.env, originalEnv);
};

beforeEach(() => {
  resetEnv();
  delete process.env.RADIO_GEO_RESOLVER_URL;
  delete process.env.RADIO_GEO_RESOLVER_SECRET;
  delete process.env.RADIO_GEO_RESOLVER_AUTH;
  delete process.env.RADIO_GEO_RESOLVER_TIMEOUT_MS;
  delete process.env.RADIO_GEO_RESOLVER_AUDIENCE;
  global.fetch = jest.fn();
});

afterEach(() => {
  resetEnv();
  jest.restoreAllMocks();
});

const resolverEnvelope = (overrides: Record<string, unknown> = {}) => ({
  ok: true,
  resolver: "spatialite",
  version: "20261218T000000Z",
  result: {
    accepted: true,
    grounded: true,
    reasons: [],
    ambiguity: {ambiguous: false, candidateCount: 1},
    resolved: {
      lat: 10.8,
      lng: 106.65,
      label: "Cộng Hòa",
      kind: "road",
      aliases: ["cong hoa", "duong cong hoa"],
      locationPrecision: "segment",
      segmentId: "cong-hoa-0:10.8:106.65",
    },
    ...overrides,
  },
});

const jsonResponse = (payload: unknown, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  json: async () => payload,
  text: async () => JSON.stringify(payload),
});

const candidates = [{
  name: "Cộng Hòa",
  aliases: ["cong hoa"],
  lat: 10.75,
  lng: 106.68,
  kind: "road",
  points: [[10.75, 106.68], [10.78, 106.66]],
}];

describe("radioGeoResolver", () => {
  it("requires a configured resolver URL", async () => {
    expect(resolverUrl()).toBe("");
    await expect(callGeoResolver("test", {})).rejects.toThrow(
      "RADIO_GEO_RESOLVER_URL is not configured",
    );
  });

  it("uses a 15 second resolver timeout by default", async () => {
    process.env.RADIO_GEO_RESOLVER_URL = "https://resolver.example.test";
    process.env.RADIO_GEO_RESOLVER_SECRET = "secret-value";
    const timeout = jest.spyOn(AbortSignal, "timeout").mockImplementation(
      () => new AbortController().signal,
    );
    jest.mocked(global.fetch).mockResolvedValue(
      jsonResponse(resolverEnvelope()) as never,
    );
    await callGeoResolver("test", {});
    expect(timeout).toHaveBeenCalledWith(15000);
  });

  it("honors the resolver timeout override", async () => {
    process.env.RADIO_GEO_RESOLVER_URL = "https://resolver.example.test";
    process.env.RADIO_GEO_RESOLVER_SECRET = "secret-value";
    process.env.RADIO_GEO_RESOLVER_TIMEOUT_MS = "25000";
    const timeout = jest.spyOn(AbortSignal, "timeout").mockImplementation(
      () => new AbortController().signal,
    );
    jest.mocked(global.fetch).mockResolvedValue(
      jsonResponse(resolverEnvelope()) as never,
    );
    await callGeoResolver("test", {});
    expect(timeout).toHaveBeenCalledWith(25000);
  });

  it("calls the resolver with shared-secret auth", async () => {
    process.env.RADIO_GEO_RESOLVER_URL = "https://resolver.example.test/";
    process.env.RADIO_GEO_RESOLVER_SECRET = "secret-value";
    jest.mocked(global.fetch).mockResolvedValue(
      jsonResponse(resolverEnvelope()) as never,
    );
    const result = await callGeoResolver(
      "Xe đông trên đường Cộng Hòa.",
      {roadText: "Cộng Hòa", evidenceQuote: "Xe đông trên đường Cộng Hòa."},
    );
    expect(result.accepted).toBe(true);
    expect(result.resolved?.label).toBe("Cộng Hòa");
    const [url, init] = jest.mocked(global.fetch).mock.calls[0];
    expect(url).toBe("https://resolver.example.test/resolve");
    expect((init as RequestInit).headers).toEqual(expect.objectContaining({
      "X-Radio-Resolver-Secret": "secret-value",
    }));
  });

  it("throws when the resolver responds with an error", async () => {
    process.env.RADIO_GEO_RESOLVER_URL = "https://resolver.example.test";
    process.env.RADIO_GEO_RESOLVER_SECRET = "secret-value";
    jest.mocked(global.fetch).mockResolvedValue(
      jsonResponse({detail: "unavailable"}, 503) as never,
    );
    await expect(callGeoResolver("test", {})).rejects.toThrow(
      "geo resolver returned 503",
    );
  });

  it("uses the spatialite resolver location for incidents", async () => {
    process.env.RADIO_GEO_RESOLVER_URL = "https://resolver.example.test";
    process.env.RADIO_GEO_RESOLVER_SECRET = "secret-value";
    jest.mocked(global.fetch).mockResolvedValue(
      jsonResponse(resolverEnvelope()) as never,
    );
    const transcript = "Xe đông trên đường Cộng Hòa.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "test",
      checks: [],
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Cộng Hòa",
        evidenceQuote: transcript,
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Cộng Hòa",
      lat: 10.8,
      lng: 106.65,
      locationPrecision: "segment",
      segmentId: "cong-hoa-0:10.8:106.65",
      confidence: 0.92,
    }));
  });

  it("rejects when the resolver rejects", async () => {
    process.env.RADIO_GEO_RESOLVER_URL = "https://resolver.example.test";
    process.env.RADIO_GEO_RESOLVER_SECRET = "secret-value";
    jest.mocked(global.fetch).mockResolvedValue(
      jsonResponse(resolverEnvelope({
        accepted: false,
        resolved: null,
        reasons: ["ambiguous_components"],
        ambiguity: {ambiguous: true, reason: "ambiguous_components"},
      })) as never,
    );
    const transcript = "Xe đông trên đường Cộng Hòa.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "test",
      checks: [],
      incidents: [{
        type: "CONGESTION",
        roadText: "Cộng Hòa",
        evidenceQuote: transcript,
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(result.incidents).toEqual([]);
  });

  it("fails closed when the resolver is unavailable", async () => {
    process.env.RADIO_GEO_RESOLVER_URL = "https://resolver.example.test";
    process.env.RADIO_GEO_RESOLVER_SECRET = "secret-value";
    jest.mocked(global.fetch).mockRejectedValue(new Error("offline"));
    const transcript = "Xe đông trên đường Cộng Hòa.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "test",
      checks: [],
      incidents: [{
        type: "CONGESTION",
        roadText: "Cộng Hòa",
        evidenceQuote: transcript,
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(result.incidents).toEqual([]);
  });

  it("extractRadio calls Gemini then the spatialite resolver", async () => {
    process.env.GEMINI_API_KEY = "test-key";
    process.env.GEMINI_MODEL = "gemini-2.5-flash";
    process.env.RADIO_EXTRACT_PROVIDER = "gemini";
    process.env.RADIO_GEO_RESOLVER_URL = "https://resolver.example.test";
    process.env.RADIO_GEO_RESOLVER_SECRET = "secret-value";
    jest.mocked(global.fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("generativelanguage")) {
        return jsonResponse({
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
                    evidenceQuote: "Xe đông trên đường Cộng Hòa.",
                    confidence: 0.92,
                    cleared: false,
                  }],
                }),
              }],
            },
          }],
        }) as never;
      }
      return jsonResponse(resolverEnvelope()) as never;
    });
    const result = await extractRadio({
      source: {station: "VOH3", frequency: "FM 95.6"},
      transcript: "Xe đông trên đường Cộng Hòa.",
      candidates,
    });
    expect(result.incidents).toHaveLength(1);
    expect(result.resolverEngine).toBe("spatialite");
    expect(result.provider).toBe("gemini");
  });

  it("adds new clue fields to the Gemini schema and prompt", async () => {
    process.env.GEMINI_API_KEY = "test-key";
    process.env.GEMINI_MODEL = "gemini-2.5-flash";
    process.env.RADIO_EXTRACT_PROVIDER = "gemini";
    jest.mocked(global.fetch).mockResolvedValue(jsonResponse({
      candidates: [{
        content: {
          parts: [{
            text: JSON.stringify({
              isTrafficIncident: false,
              reason: "test",
              checks: [],
              incidents: [],
            }),
          }],
        },
      }],
    }) as never);
    await extractRadio({
      source: {station: "VOH3", frequency: "FM 95.6"},
      transcript: "Ghi nhận thông tin giao thông.",
      candidates,
    });
    const request = jest.mocked(global.fetch).mock.calls[0][1] as RequestInit;
    const body = JSON.parse(String(request.body));
    const schema = body.generationConfig.responseSchema;
    expect(schema.properties.incidents.items.properties).toEqual(
      expect.objectContaining({
        nearText: {type: "STRING"},
        directionText: {type: "STRING"},
        localityText: {type: "STRING"},
      }),
    );
    expect(body.contents[0].parts[0].text).toContain("directionText");
    expect(body.contents[0].parts[0].text).toContain("nearText");
    expect(body.contents[0].parts[0].text).toContain("localityText");
  });
});
