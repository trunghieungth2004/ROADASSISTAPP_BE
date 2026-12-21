import {resolveIncidents} from "../../../service/radio/radioExtractService";
import * as geoResolver from "../../../service/radio/radioGeoResolver";

const originalEnv = {...process.env};

const resetEnv = () => {
  for (const key of Object.keys(process.env)) {
    if (!(key in originalEnv)) delete process.env[key];
  }
  Object.assign(process.env, originalEnv);
};

const candidates = [
  {
    name: "Cầu Sài Gòn",
    aliases: ["cau sai gon"],
    lat: 10.7997,
    lng: 106.7218,
    kind: "bridge",
  },
  {
    name: "Cộng Hòa",
    aliases: ["cong hoa"],
    lat: 10.75,
    lng: 106.68,
    kind: "road",
  },
];

const resolved = (overrides: Record<string, unknown> = {}) => ({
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
    ...overrides,
  },
});

beforeEach(() => {
  resetEnv();
  jest.restoreAllMocks();
});

afterEach(() => {
  resetEnv();
  jest.restoreAllMocks();
});

describe("resolveIncidents with spatialite resolver", () => {
  it("resolves a valid incident through the resolver", async () => {
    const spy = jest.spyOn(geoResolver, "callGeoResolver")
      .mockResolvedValue(resolved());
    const transcript = "Xe đông trên đường Cộng Hòa.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
      checks: [],
      incidents: [{
        type: "CONGESTION",
        roadText: "Cộng Hòa",
        evidenceQuote: transcript,
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(spy).toHaveBeenCalledWith(
      transcript,
      expect.objectContaining({
        roadText: "Cộng Hòa",
        evidenceQuote: transcript,
      }),
    );
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Cộng Hòa",
      locationPrecision: "segment",
      confidence: 0.92,
    }));
  });

  it("rejects quotes not present in the transcript", async () => {
    const spy = jest.spyOn(geoResolver, "callGeoResolver");
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
      checks: [],
      incidents: [{
        type: "CONGESTION",
        roadText: "Cộng Hòa",
        evidenceQuote: "Không có trong bản tin",
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, "Xe đông trên đường Cộng Hòa.");
    expect(spy).not.toHaveBeenCalled();
    expect(result.incidents).toEqual([]);
  });

  it("rejects outside-region quotes", async () => {
    const spy = jest.spyOn(geoResolver, "callGeoResolver");
    const transcript = "Kẹt xe trên cầu Thăng Long hướng về sân bay Nội Bài.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
      checks: [],
      incidents: [{
        type: "CONGESTION",
        roadText: "Thăng Long",
        evidenceQuote: transcript,
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(spy).not.toHaveBeenCalled();
    expect(result.incidents).toEqual([]);
  });

  it("rejects forecast quotes", async () => {
    const transcript = "Dự kiến chiều nay đường Cộng Hòa sẽ ùn tắc.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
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

  it("classifies breakdown wording as obstruction", async () => {
    jest.spyOn(geoResolver, "callGeoResolver").mockResolvedValue(resolved());
    const transcript = "Xe tải gặp sự cố trên đường Cộng Hòa.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
      checks: [],
      incidents: [{
        type: "ACCIDENT",
        roadText: "Cộng Hòa",
        evidenceQuote: transcript,
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(result.incidents[0].type).toBe("OBSTRUCTION");
  });

  it("keeps only hazards when hazard and congestion coexist", async () => {
    jest.spyOn(geoResolver, "callGeoResolver").mockResolvedValue(resolved());
    const transcript = "Va chạm và ùn tắc trên đường Cộng Hòa.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
      checks: [],
      incidents: [
        {
          type: "ACCIDENT",
          roadText: "Cộng Hòa",
          evidenceQuote: transcript,
          confidence: 0.92,
          cleared: false,
        },
        {
          type: "CONGESTION",
          roadText: "Cộng Hòa",
          evidenceQuote: transcript,
          confidence: 0.9,
          cleared: false,
        },
      ],
    }, candidates, transcript);
    expect(result.incidents.map((item) => item.type)).toEqual(["ACCIDENT"]);
  });

  it("rejects a label not supported by the transcript", async () => {
    jest.spyOn(geoResolver, "callGeoResolver").mockResolvedValue(resolved({
      label: "Đường Lạ",
      aliases: ["duong la"],
    }));
    const transcript = "Xe đông trên đường Cộng Hòa.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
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

  it("accepts fuzzy resolver match query grounded in transcript", async () => {
    jest.spyOn(geoResolver, "callGeoResolver").mockResolvedValue(resolved({
      label: "Cộng Hòa",
      aliases: ["cong hoa"],
      matchMethod: "fuzzy",
      matchScore: 91.5,
      matchMargin: 5.0,
      collisionCount: 0,
      matchAlias: "cong hoa",
      matchQuery: "cong ho",
    }));
    const transcript = "Xe đông trên đường Cộng Hò.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
      checks: [],
      incidents: [{
        type: "CONGESTION",
        roadText: "Cộng Hò",
        evidenceQuote: transcript,
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0].matchedLabel).toBe("Cộng Hòa");
    expect(result.incidents[0].matchMethod).toBe("fuzzy");
  });

  it("caps confidence when the quote does not support the label", async () => {
    jest.spyOn(geoResolver, "callGeoResolver").mockResolvedValue(resolved({
      label: "Cầu Sài Gòn",
      aliases: ["cau sai gon"],
      segmentId: "cau-sai-gon-0:10.8:106.65",
    }));
    const transcript = "Xe đông trên đường Cộng Hòa, hướng về Cầu Sài Gòn.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
      checks: [],
      incidents: [{
        type: "CONGESTION",
        roadText: "Cộng Hòa",
        evidenceQuote: "Xe đông trên đường Cộng Hòa",
        confidence: 0.95,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0].confidence).toBe(0.85);
  });

  it("propagates resolver provenance and telemetry", async () => {
    jest.spyOn(geoResolver, "callGeoResolver").mockResolvedValue(resolved({
      matchMethod: "fuzzy",
      matchScore: 91.5,
      matchMargin: 4.2,
      collisionCount: 1,
    }));
    const transcript = "Xe đông trên đường Cộng Hòa.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
      checks: [],
      incidents: [{
        type: "CONGESTION",
        roadText: "Cộng Hòa",
        evidenceQuote: transcript,
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchMethod: "fuzzy",
      matchScore: 91.5,
      matchMargin: 4.2,
      collisionCount: 1,
    }));
    expect(result.telemetry.resolver.calls).toBe(1);
    expect(result.telemetry.resolver.rejections).toBe(0);
    expect(result.telemetry.resolver.totalLatencyMs).toBeGreaterThanOrEqual(0);
  });

  it("records resolver rejection breakdown", async () => {
    jest.spyOn(geoResolver, "callGeoResolver").mockResolvedValue({
      accepted: false,
      resolved: null,
      reasons: ["ambiguous_components"],
      clues: {},
    });
    const transcript = "Xe đông trên đường Cộng Hòa.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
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
    expect(result.telemetry.resolver.calls).toBe(1);
    expect(result.telemetry.resolver.rejections).toBe(1);
    expect(result.telemetry.resolver.rejectionReasons).toEqual({
      ambiguous_components: 1,
    });
  });

  it("returns non-traffic decision directly", async () => {
    const result = await resolveIncidents({
      isTrafficIncident: false,
      reason: "history",
      checks: [],
      incidents: [],
    }, candidates, "Trung đoàn hành quân.");
    expect(result.decision.isTrafficIncident).toBe(false);
    expect(result.decision.reason).toBe("history");
  });

  it("reports incomplete checked labels", async () => {
    jest.spyOn(geoResolver, "callGeoResolver").mockResolvedValue(resolved());
    const transcript = "Xe đông trên đường Cộng Hòa và Cầu Sài Gòn.";
    const result = await resolveIncidents({
      isTrafficIncident: true,
      reason: "ok",
      checks: [
        {roadText: "Cộng Hòa", state: "CONGESTION"},
        {roadText: "Cầu Sài Gòn", state: "CONGESTION"},
      ],
      incidents: [{
        type: "CONGESTION",
        roadText: "Cộng Hòa",
        evidenceQuote: transcript,
        confidence: 0.92,
        cleared: false,
      }],
    }, candidates, transcript);
    expect(result.incidents).toHaveLength(1);
    expect(result.incomplete).toEqual(["Cầu Sài Gòn"]);
  });
});
