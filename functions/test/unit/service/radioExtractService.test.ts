import {extractRadio, resolveIncidents} from "../../../service/radio/radioExtractService";
import * as mapTilerGeocoder from "../../../service/radio/mapTilerGeocoder";

jest.mock("../../../service/radio/mapTilerGeocoder", () => ({
  geocodeLocation: jest.fn(),
}));

const source = {
  station: "VOH3 FM 95.6 - Giao thông đô thị",
  frequency: "FM 95.6 MHz",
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
    name: "Ngã tư Hàng Xanh",
    aliases: ["hang xanh"],
    lat: 10.8014,
    lng: 106.7116,
    kind: "junction",
  },
];

const geminiResponse = (
  incidents: unknown[],
  decision: {isTrafficIncident?: boolean; reason?: string} = {},
  checks: unknown[] = [],
) => ({
  ok: true,
  status: 200,
  json: async () => ({
    candidates: [{
      content: {
        parts: [{
          text: JSON.stringify({
            isTrafficIncident: decision.isTrafficIncident ??
              incidents.length > 0,
            reason: decision.reason ?? "test",
            checks,
            incidents,
          }),
        }],
      },
    }],
  }),
});

beforeEach(() => {
  jest.clearAllMocks();
  process.env.GEMINI_API_KEY = "test-key";
  process.env.GEMINI_MODEL = "gemini-2.5-flash";
  process.env.RADIO_GEOCODE_POLICY = "enforce";
  global.fetch = jest.fn();
  jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue({
    lat: 10.7997,
    lng: 106.7218,
    label: "Cầu Sài Gòn",
    kind: "bridge",
  });
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe("radioExtractService.extractRadio", () => {
  it("resolves a Gemini location through MapTiler", async () => {
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "FLOOD",
        locationText: "Cầu Sài Gòn",
        evidenceQuote: "Ngập nặng ở Cầu Sài Gòn",
        confidence: 0.94,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Ngập nặng ở Cầu Sài Gòn",
      candidates,
    });
    expect(result).toEqual({
      source,
      transcript: "Ngập nặng ở Cầu Sài Gòn",
      incidents: [{
        type: "FLOOD",
        lat: 10.7997,
        lng: 106.7218,
        confidence: 0.94,
        providerConfidence: 0.94,
        fallback: false,
        cleared: false,
        quote: "Ngập nặng ở Cầu Sài Gòn",
        matchedLabel: "Cầu Sài Gòn",
        kind: "bridge",
        locationPrecision: "geocode",
      }],
      decision: {
        isTrafficIncident: true,
        reason: "test",
      },
      provider: "gemini",
    });
    expect(mapTilerGeocoder.geocodeLocation).toHaveBeenCalledWith(
      "Cầu Sài Gòn",
    );
  });

  it("returns no incidents for congestion", async () => {
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([], {
      isTrafficIncident: false,
      reason: "Chỉ là ùn tắc",
    }) as never);
    const result = await extractRadio({
      source,
      transcript: "Ùn ứ kéo dài trên Quốc lộ 1A",
      candidates,
    });
    expect(result.incidents).toEqual([]);
    expect(result.decision).toEqual({
      isTrafficIncident: false,
      reason: "Chỉ là ùn tắc",
    });
  });

  it("falls back to a candidate when MapTiler is unavailable", async () => {
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockRejectedValue(
      new Error("quota"),
    );
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "FLOOD",
        locationText: "Cầu Sài Gòn",
        evidenceQuote: "Ngập nặng ở Cầu Sài Gòn",
        confidence: 0.94,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Ngập nặng ở Cầu Sài Gòn",
      candidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Cầu Sài Gòn",
      lat: 10.7997,
      lng: 106.7218,
    }));
  });

  it("drops an invented label instead of trusting coordinates", async () => {
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue(null);
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "FLOOD",
        locationText: "Một địa điểm không có",
        evidenceQuote: "Ngập ở một nơi khác",
        lat: 10.1,
        lng: 106.1,
        confidence: 0.99,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Ngập ở một nơi khác",
      candidates,
    });
    expect(result.incidents).toEqual([]);
  });

  it("rejects a non-traffic transcript", async () => {
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([], {
      isTrafficIncident: false,
      reason: "Chương trình lịch sử",
    }) as never);
    const result = await extractRadio({
      source,
      transcript: "Trung đoàn hành quân qua suối, chặn đường rút.",
      candidates,
    });
    expect(result.incidents).toEqual([]);
    expect(result.decision.isTrafficIncident).toBe(false);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("rejects evidence that is not in the transcript", async () => {
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "FLOOD",
        locationText: "Cầu Sài Gòn",
        evidenceQuote: "Đoạn này không có trong bản tin",
        confidence: 0.99,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Ngập nặng ở Cầu Sài Gòn",
      candidates,
    });
    expect(result.incidents).toEqual([]);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("uses candidate points between anchors for a long street", async () => {
    const longStreetCandidates = [
      {
        name: "Trường Chinh",
        aliases: ["truong chinh"],
        lat: 10.8202,
        lng: 106.6321,
        kind: "road",
        points: [
          [10.7935, 106.6523],
          [10.8129, 106.6328],
          [10.8234, 106.6299],
          [10.8422, 106.6158],
        ],
      },
      {
        name: "Đường Tây Thạnh",
        aliases: ["tay thanh"],
        lat: 10.8151,
        lng: 106.6248,
        kind: "road",
      },
      {
        name: "Ngã tư An Sương",
        aliases: ["an suong"],
        lat: 10.8427,
        lng: 106.6153,
        kind: "road",
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "ACCIDENT",
        roadText: "Trường Chinh",
        fromText: "Tây Thạnh",
        toText: "An Sương",
        locationText: "Trường Chinh, Tây Thạnh, An Sương",
        evidenceQuote: "va chạm liên hoàn",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Trên tuyến đường Trường Chinh đã xảy ra va chạm liên hoàn.",
      candidates: longStreetCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      type: "ACCIDENT",
      matchedLabel: "Trường Chinh",
      kind: "road",
    }));
    expect(result.incidents[0].lat).toBeGreaterThan(10.80);
    expect(result.incidents[0].lat).toBeLessThan(10.845);
    expect(result.incidents[0].lng).toBeGreaterThan(106.61);
    expect(result.incidents[0].lng).toBeLessThan(106.64);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("resolves a stretch between two named intersections", async () => {
    const pointCandidates = [
      {
        name: "Lũy Bán Bích",
        aliases: ["luy ban bich"],
        lat: 10.783,
        lng: 106.635,
        kind: "road",
        points: [
          [10.7958, 106.6383],
          [10.783, 106.635],
          [10.7703, 106.6318],
        ],
      },
      {
        name: "Âu Cơ",
        aliases: ["au co"],
        lat: 10.7958,
        lng: 106.6383,
        kind: "road",
        points: [[10.7958, 106.6383], [10.79, 106.64]],
      },
      {
        name: "Hòa Bình",
        aliases: ["hoa binh"],
        lat: 10.7703,
        lng: 106.6318,
        kind: "road",
        points: [[10.7703, 106.6318], [10.775, 106.632]],
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Lũy Bán Bích",
        fromText: "Âu Cơ",
        toText: "Hòa Bình",
        locationText: "Lũy Bán Bích, Âu Cơ, Hòa Bình",
        evidenceQuote: "xe đông và di chuyển rất chậm",
        confidence: 0.85,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Trên Lũy Bán Bích từ giao lộ Âu Cơ đến giao lộ Hòa Bình " +
        "xe đông và di chuyển rất chậm.",
      candidates: pointCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Lũy Bán Bích",
      locationPrecision: "segment",
    }));
    expect(result.incidents[0].lat).toBeCloseTo(10.7831, 2);
    expect(result.incidents[0].lng).toBeCloseTo(106.635, 2);
    expect(result.incidents[0].segmentId).toBeDefined();
  });

  it("snaps a named crossing to the exact intersection", async () => {
    const crossingCandidates = [
      {
        name: "Nguyễn Tất Thành",
        aliases: ["nguyen tat thanh"],
        lat: 10.7646,
        lng: 106.7074,
        kind: "road",
        points: [
          [10.7646, 106.7074],
          [10.77, 106.71],
          [10.78, 106.715],
        ],
      },
      {
        name: "Lê Văn Linh",
        aliases: ["le van linh"],
        lat: 10.7646,
        lng: 106.7074,
        kind: "road",
        points: [[10.7646, 106.7074], [10.76, 106.70]],
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Nguyễn Tất Thành",
        fromText: "Lê Văn Linh",
        locationText: "Nguyễn Tất Thành, Lê Văn Linh",
        evidenceQuote: "xe đông di chuyển chậm ở cả hai hướng",
        confidence: 0.85,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Nguyễn Tất Thành đi qua Lê Văn Linh " +
        "xe đông di chuyển chậm ở cả hai hướng.",
      candidates: crossingCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Nguyễn Tất Thành",
      locationPrecision: "intersection",
    }));
    expect(result.incidents[0].lat).toBeCloseTo(10.7646, 2);
    expect(result.incidents[0].lng).toBeCloseTo(106.7074, 2);
  });

  it("resolves a stretch when the second crossing is a landmark", async () => {
    const pointCandidates = [
      {
        name: "Lũy Bán Bích",
        aliases: ["luy ban bich"],
        lat: 10.783,
        lng: 106.635,
        kind: "road",
        points: [
          [10.7958, 106.6383],
          [10.783, 106.635],
          [10.7703, 106.6318],
        ],
      },
      {
        name: "Âu Cơ",
        aliases: ["au co"],
        lat: 10.7958,
        lng: 106.6383,
        kind: "road",
        points: [[10.7958, 106.6383], [10.79, 106.64]],
      },
      {
        name: "Hòa Bình",
        aliases: ["hoa binh"],
        lat: 10.7703,
        lng: 106.6318,
        kind: "road",
        points: [[10.7703, 106.6318], [10.775, 106.632]],
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Lũy Bán Bích",
        fromText: "Âu Cơ",
        landmarkText: "Hòa Bình",
        locationText: "Lũy Bán Bích, Âu Cơ, Hòa Bình",
        evidenceQuote: "xe đông và di chuyển rất chậm",
        confidence: 0.85,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Trên Lũy Bán Bích từ giao lộ Âu Cơ đến giao lộ Hòa Bình " +
        "xe đông và di chuyển rất chậm.",
      candidates: pointCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Lũy Bán Bích",
      locationPrecision: "segment",
    }));
    expect(result.incidents[0].lat).toBeCloseTo(10.7831, 2);
    expect(result.incidents[0].lng).toBeCloseTo(106.635, 2);
  });

  it("snaps a named crossing from the landmark field", async () => {
    const crossingCandidates = [
      {
        name: "Nguyễn Tất Thành",
        aliases: ["nguyen tat thanh"],
        lat: 10.7646,
        lng: 106.7074,
        kind: "road",
        points: [
          [10.7646, 106.7074],
          [10.77, 106.71],
          [10.78, 106.715],
        ],
      },
      {
        name: "Lê Văn Linh",
        aliases: ["le van linh"],
        lat: 10.7646,
        lng: 106.7074,
        kind: "road",
        points: [[10.7646, 106.7074], [10.76, 106.70]],
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Nguyễn Tất Thành",
        landmarkText: "Lê Văn Linh",
        locationText: "Nguyễn Tất Thành, Lê Văn Linh",
        evidenceQuote: "xe đông di chuyển chậm ở cả hai hướng",
        confidence: 0.85,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Nguyễn Tất Thành tại giao lộ với Lê Văn Linh " +
        "xe đông di chuyển chậm ở cả hai hướng.",
      candidates: crossingCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Nguyễn Tất Thành",
      locationPrecision: "intersection",
    }));
    expect(result.incidents[0].lat).toBeCloseTo(10.7646, 2);
    expect(result.incidents[0].lng).toBeCloseTo(106.7074, 2);
  });

  it("ignores a non-road landmark for intersection snapping", async () => {
    const candidates = [
      {
        name: "Lê Lợi",
        aliases: ["le loi"],
        lat: 10.773,
        lng: 106.7,
        kind: "road",
        points: [[10.772, 106.699], [10.774, 106.701]],
      },
      {
        name: "Chợ Bến Thành",
        aliases: ["cho ben thanh"],
        lat: 10.7725,
        lng: 106.698,
        kind: "landmark",
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Lê Lợi",
        landmarkText: "Chợ Bến Thành",
        locationText: "Lê Lợi, Chợ Bến Thành",
        evidenceQuote: "xe đông và di chuyển rất chậm",
        confidence: 0.85,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Lê Lợi gần Chợ Bến Thành xe đông và di chuyển rất chậm.",
      candidates,
    });
    expect(
      result.incidents.every(
        (incident) =>
          incident.locationPrecision !== "intersection" &&
          incident.locationPrecision !== "segment",
      ),
    ).toBe(true);
  });

  it("instructs the model to fill both range endpoints", async () => {
    jest.mocked(global.fetch).mockResolvedValue(
      geminiResponse([]) as never,
    );
    await extractRadio({
      source,
      transcript: "Kẹt xe trên đường Lũy Bán Bích.",
      candidates,
    });
    const init = jest.mocked(global.fetch).mock.calls[0][1] as {
      body?: unknown;
    };
    const body = JSON.parse(String(init.body));
    const prompt = body.contents[0].parts[0].text as string;
    expect(prompt).toContain("Luôn điền cả hai");
    expect(prompt).toContain("Lũy Bán Bích");
  });

  it("treats a vehicle breakdown as obstruction", async () => {
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "ACCIDENT",
        roadText: "Cầu Sài Gòn",
        locationText: "Cầu Sài Gòn",
        evidenceQuote:
          "xe ô tô gặp sự cố gây cản trở giao thông",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Trên cầu Sài Gòn có xe ô tô gặp sự cố gây cản trở giao thông.",
      candidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      type: "OBSTRUCTION",
      matchedLabel: "Cầu Sài Gòn",
    }));
  });

  it("prefers a road over a ward label", async () => {
    const locationCandidates = [
      {
        name: "Hoàng Văn Thụ",
        aliases: ["hoang van thu"],
        lat: 10.8083,
        lng: 106.6867,
        kind: "road",
        points: [
          [10.8001, 106.6761],
          [10.8083, 106.6867],
        ],
      },
      {
        name: "Phường Tân Sơn",
        aliases: ["phuong tan son"],
        lat: 10.8019,
        lng: 106.6475,
        kind: "ward",
      },
    ];
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue(null);
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Phường Tân Sơn",
        locationText: "Hoàng Văn Thụ, Phường Tân Sơn",
        evidenceQuote: "đường Hoàng Văn Thụ di chuyển chậm",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Trên đường Hoàng Văn Thụ di chuyển chậm, khu vực Phường Tân Sơn.",
      candidates: locationCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      type: "CONGESTION",
      matchedLabel: "Hoàng Văn Thụ",
      kind: "road",
    }));
  });

  it("prefers a bridge over a ward label", async () => {
    const locationCandidates = [
      {
        name: "Cầu vượt Hoàng Hoa Thám",
        aliases: ["cau vuot hoang hoa tham"],
        lat: 10.8019,
        lng: 106.6475,
        kind: "bridge",
      },
      {
        name: "Phường Tân Bình",
        aliases: ["phuong tan binh"],
        lat: 10.8011,
        lng: 106.6523,
        kind: "ward",
      },
    ];
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue(null);
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "OBSTRUCTION",
        roadText: "Phường Tân Bình",
        locationText: "Cầu vượt Hoàng Hoa Thám, Phường Tân Bình",
        evidenceQuote: "cầu vượt Hoàng Hoa Thám có xe gặp sự cố",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Cầu vượt Hoàng Hoa Thám có xe gặp sự cố, khu vực Phường Tân Bình.",
      candidates: locationCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      type: "OBSTRUCTION",
      matchedLabel: "Cầu vượt Hoàng Hoa Thám",
      kind: "bridge",
    }));
  });

  it("selects the road component nearest the anchors", async () => {
    const componentCandidates = [
      {
        name: "Nguyễn Văn Linh",
        aliases: ["nguyen van linh"],
        lat: 10.70,
        lng: 106.60,
        kind: "road",
        points: [
          [10.70, 106.60],
          [10.85, 106.80],
        ],
        components: [
          [[10.70, 106.60], [10.71, 106.61]],
          [[10.85, 106.80], [10.86, 106.81]],
        ],
      },
      {
        name: "Nguyễn Hữu Thọ",
        aliases: ["nguyen huu tho"],
        lat: 10.70,
        lng: 106.60,
        kind: "road",
      },
      {
        name: "Bình Thuận",
        aliases: ["binh thuan"],
        lat: 10.71,
        lng: 106.61,
        kind: "junction",
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "ACCIDENT",
        roadText: "Nguyễn Văn Linh",
        fromText: "Nguyễn Hữu Thọ",
        toText: "Bình Thuận",
        locationText: "Nguyễn Văn Linh, Nguyễn Hữu Thọ, Bình Thuận",
        evidenceQuote: "va chạm trên Nguyễn Văn Linh",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Có va chạm trên Nguyễn Văn Linh.",
      candidates: componentCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      type: "ACCIDENT",
      matchedLabel: "Nguyễn Văn Linh",
    }));
    expect(result.incidents[0].lat).toBeGreaterThan(10.69);
    expect(result.incidents[0].lat).toBeLessThan(10.72);
    expect(result.incidents[0].lng).toBeGreaterThan(106.59);
    expect(result.incidents[0].lng).toBeLessThan(106.62);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("rejects a disconnected road whose only anchor is itself", async () => {
    const ambiguousCandidates = [{
      name: "Nguyễn Văn Linh",
      aliases: ["nguyen van linh"],
      lat: 10.70,
      lng: 106.60,
      kind: "road",
      points: [
        [10.70, 106.60],
        [10.85, 106.80],
      ],
      components: [
        [[10.70, 106.60], [10.71, 106.61]],
        [[10.85, 106.80], [10.86, 106.81]],
      ],
    }];
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue(null);
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "ACCIDENT",
        roadText: "Nguyễn Văn Linh",
        toText: "Nguyễn Văn Linh",
        locationText: "Nguyễn Văn Linh",
        evidenceQuote: "va chạm trên Nguyễn Văn Linh",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Có va chạm trên Nguyễn Văn Linh.",
      candidates: ambiguousCandidates,
    });
    expect(result.incidents).toEqual([]);
  });

  it("uses legacy behavior when the policy is unset", async () => {
    delete process.env.RADIO_GEOCODE_POLICY;
    const candidates = [{
      name: "Quang Trung",
      aliases: ["quang trung"],
      lat: 10.83,
      lng: 106.66,
      kind: "road",
      points: [[10.80, 106.65], [10.85, 106.70]],
      components: [
        [[10.80, 106.65], [10.805, 106.655]],
        [[10.85, 106.70], [10.855, 106.705]],
      ],
      ambiguous: true,
      componentCount: 2,
      componentSpanMeters: 7000,
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quang Trung",
        locationText: "Quang Trung",
        evidenceQuote: "kẹt xe trên Quang Trung",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Quang Trung.",
      candidates,
    });
    expect(result.incidents).toHaveLength(1);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("logs ambiguous no-anchor in components policy without rejecting", async () => {
    process.env.RADIO_GEOCODE_POLICY = "components";
    const info = jest.spyOn(console, "info").mockImplementation(() => {});
    const candidates = [{
      name: "Quang Trung",
      aliases: ["quang trung"],
      lat: 10.83,
      lng: 106.66,
      kind: "road",
      points: [[10.83, 106.66], [10.835, 106.665]],
      components: [[[10.83, 106.66], [10.835, 106.665]]],
      ambiguous: true,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quang Trung",
        locationText: "Quang Trung",
        evidenceQuote: "kẹt xe trên Quang Trung",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Quang Trung.",
      candidates,
    });
    expect(result.incidents).toHaveLength(1);
    const rows = info.mock.calls.map((call) => {
      try {
        return JSON.parse(String(call[0]));
      } catch {
        return null;
      }
    });
    expect(rows.some((row) =>
      row?.event === "geocode_shadow" &&
      row?.reason === "ambiguous_no_anchor",
    )).toBe(true);
  });

  it("logs a long anchor in components policy and still resolves", async () => {
    process.env.RADIO_GEOCODE_POLICY = "components";
    const info = jest.spyOn(console, "info").mockImplementation(() => {});
    const candidates = [{
      name: "Quang Trung",
      aliases: ["quang trung"],
      lat: 10.80,
      lng: 106.70,
      kind: "road",
      points: [[10.80, 106.70], [10.805, 106.705]],
      components: [[[10.80, 106.70], [10.805, 106.705]]],
      ambiguous: true,
      componentCount: 1,
      componentSpanMeters: 0,
    }, {
      name: "Cầu Sài Gòn",
      aliases: ["cau sai gon"],
      lat: 10.85,
      lng: 106.75,
      kind: "bridge",
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quang Trung",
        fromText: "Cầu Sài Gòn",
        locationText: "Quang Trung, Cầu Sài Gòn",
        evidenceQuote: "kẹt xe trên Quang Trung gần Cầu Sài Gòn",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Quang Trung gần Cầu Sài Gòn.",
      candidates,
    });
    expect(result.incidents).toHaveLength(1);
    const rows = info.mock.calls.map((call) => {
      try {
        return JSON.parse(String(call[0]));
      } catch {
        return null;
      }
    });
    expect(rows.some((row) =>
      row?.event === "geocode_shadow" &&
      row?.reason === "anchor_distance",
    )).toBe(true);
  });

  it("rejects an ambiguous road with an anchor beyond five kilometers", async () => {
    const candidates = [{
      name: "Quang Trung",
      aliases: ["quang trung"],
      lat: 10.80,
      lng: 106.70,
      kind: "road",
      points: [[10.80, 106.70], [10.805, 106.705]],
      components: [[[10.80, 106.70], [10.805, 106.705]]],
      ambiguous: true,
      componentCount: 1,
      componentSpanMeters: 0,
    }, {
      name: "Cầu Sài Gòn",
      aliases: ["cau sai gon"],
      lat: 10.85,
      lng: 106.75,
      kind: "bridge",
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quang Trung",
        fromText: "Cầu Sài Gòn",
        locationText: "Quang Trung, Cầu Sài Gòn",
        evidenceQuote: "kẹt xe trên Quang Trung gần Cầu Sài Gòn",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Quang Trung gần Cầu Sài Gòn.",
      candidates,
    });
    expect(result.incidents).toEqual([]);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("rejects an ambiguous multi-component road without anchors", async () => {
    const candidates = [{
      name: "Quang Trung",
      aliases: ["quang trung"],
      lat: 10.83,
      lng: 106.66,
      kind: "road",
      points: [
        [10.83, 106.66],
        [10.85, 106.70],
      ],
      components: [
        [[10.83, 106.66], [10.835, 106.665]],
        [[10.85, 106.70], [10.855, 106.705]],
      ],
      ambiguous: true,
      componentCount: 2,
      componentSpanMeters: 5000,
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quang Trung",
        locationText: "Quang Trung",
        evidenceQuote: "kẹt xe trên Quang Trung",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Quang Trung.",
      candidates,
    });
    expect(result.incidents).toEqual([]);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("uses a strong anchor for an ambiguous road", async () => {
    const candidates = [{
      name: "Quang Trung",
      aliases: ["quang trung"],
      lat: 10.83,
      lng: 106.66,
      kind: "road",
      points: [
        [10.83, 106.66],
        [10.85, 106.70],
      ],
      components: [
        [[10.83, 106.66], [10.835, 106.665]],
        [[10.85, 106.70], [10.855, 106.705]],
      ],
      ambiguous: true,
      componentCount: 2,
      componentSpanMeters: 5000,
    }, {
      name: "Ngã tư Bảy Hiền",
      aliases: ["nga tu bay hien", "bay hien"],
      lat: 10.831,
      lng: 106.661,
      kind: "junction",
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quang Trung",
        fromText: "Ngã tư Bảy Hiền",
        locationText: "Quang Trung, Ngã tư Bảy Hiền",
        evidenceQuote: "kẹt xe trên Quang Trung gần Ngã tư Bảy Hiền",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Quang Trung gần Ngã tư Bảy Hiền.",
      candidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Quang Trung",
    }));
    expect(result.incidents[0].lat).toBeLessThan(10.84);
  });

  it("rejects an ambiguous road with only a ward anchor", async () => {
    const candidates = [{
      name: "Quang Trung",
      aliases: ["quang trung"],
      lat: 10.83,
      lng: 106.66,
      kind: "road",
      points: [
        [10.83, 106.66],
        [10.85, 106.70],
      ],
      components: [
        [[10.83, 106.66], [10.835, 106.665]],
        [[10.85, 106.70], [10.855, 106.705]],
      ],
      ambiguous: true,
      componentCount: 2,
      componentSpanMeters: 5000,
    }, {
      name: "Phường Bến Thành",
      aliases: ["phuong ben thanh", "ben thanh"],
      lat: 10.831,
      lng: 106.661,
      kind: "ward",
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quang Trung",
        fromText: "Phường Bến Thành",
        locationText: "Quang Trung, Phường Bến Thành",
        evidenceQuote: "kẹt xe trên Quang Trung khu vực Phường Bến Thành",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Quang Trung khu vực Phường Bến Thành.",
      candidates,
    });
    expect(result.incidents).toEqual([]);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("rejects a generic road without a strong anchor", async () => {
    const candidates = [{
      name: "Đường số 1",
      aliases: ["duong so 1"],
      lat: 10.80,
      lng: 106.70,
      kind: "road",
      points: [[10.80, 106.70], [10.805, 106.705]],
      components: [[[10.80, 106.70], [10.805, 106.705]]],
      ambiguous: true,
      generic: true,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Đường số 1",
        locationText: "Đường số 1",
        evidenceQuote: "kẹt xe trên Đường số 1",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Đường số 1.",
      candidates,
    });
    expect(result.incidents).toEqual([]);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("rejects a generic road with only a landmark anchor", async () => {
    const candidates = [{
      name: "Đường số 1",
      aliases: ["duong so 1"],
      lat: 10.80,
      lng: 106.70,
      kind: "road",
      points: [[10.80, 106.70], [10.805, 106.705]],
      components: [[[10.80, 106.70], [10.805, 106.705]]],
      ambiguous: true,
      generic: true,
      componentCount: 1,
      componentSpanMeters: 0,
    }, {
      name: "Chợ Bến Thành",
      aliases: ["cho ben thanh"],
      lat: 10.801,
      lng: 106.701,
      kind: "landmark",
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Đường số 1",
        landmarkText: "Chợ Bến Thành",
        locationText: "Đường số 1, Chợ Bến Thành",
        evidenceQuote: "kẹt xe trên Đường số 1 gần Chợ Bến Thành",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Đường số 1 gần Chợ Bến Thành.",
      candidates,
    });
    expect(result.incidents).toEqual([]);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("uses a strong road anchor for a generic road", async () => {
    const candidates = [{
      name: "Đường số 1",
      aliases: ["duong so 1"],
      lat: 10.80,
      lng: 106.70,
      kind: "road",
      points: [[10.80, 106.70], [10.805, 106.705]],
      components: [[[10.80, 106.70], [10.805, 106.705]]],
      ambiguous: true,
      generic: true,
      componentCount: 1,
      componentSpanMeters: 0,
    }, {
      name: "Cầu Sài Gòn",
      aliases: ["cau sai gon"],
      lat: 10.801,
      lng: 106.701,
      kind: "bridge",
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Đường số 1",
        fromText: "Cầu Sài Gòn",
        locationText: "Đường số 1, Cầu Sài Gòn",
        evidenceQuote: "kẹt xe trên Đường số 1 gần Cầu Sài Gòn",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Đường số 1 gần Cầu Sài Gòn.",
      candidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Đường số 1",
    }));
  });

  it("rejects an ambiguous road whose anchor is too far away", async () => {
    const candidates = [{
      name: "Quang Trung",
      aliases: ["quang trung"],
      lat: 10.83,
      lng: 106.66,
      kind: "road",
      points: [
        [10.83, 106.66],
        [10.85, 106.70],
      ],
      components: [
        [[10.83, 106.66], [10.835, 106.665]],
        [[10.85, 106.70], [10.855, 106.705]],
      ],
      ambiguous: true,
      componentCount: 2,
      componentSpanMeters: 5000,
    }, {
      name: "Cầu Sài Gòn",
      aliases: ["cau sai gon"],
      lat: 10.95,
      lng: 106.85,
      kind: "bridge",
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quang Trung",
        fromText: "Cầu Sài Gòn",
        locationText: "Quang Trung, Cầu Sài Gòn",
        evidenceQuote: "kẹt xe trên Quang Trung hướng về Cầu Sài Gòn",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Quang Trung hướng về Cầu Sài Gòn.",
      candidates,
    });
    expect(result.incidents).toEqual([]);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("uses an anchor point when the road has no segment points", async () => {
    const congestionCandidates = [
      {
        name: "Cộng Hòa",
        aliases: ["cong hoa"],
        lat: 10.8012,
        lng: 106.6532,
        kind: "road",
      },
      {
        name: "Ngã tư Bảy Hiền",
        aliases: ["bay hien"],
        lat: 10.7935,
        lng: 106.6531,
        kind: "junction",
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Cộng Hòa",
        toText: "Bảy Hiền",
        locationText: "Cộng Hòa, Bảy Hiền",
        evidenceQuote: "kẹt xe kéo dài",
        confidence: 0.94,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe kéo dài trên đường Cộng Hòa.",
      candidates: congestionCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      type: "CONGESTION",
      matchedLabel: "Cộng Hòa",
      lat: 10.7935,
      lng: 106.6531,
    }));
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("snaps a long highway to the nearest named anchor", async () => {
    const highwayCandidates = [
      {
        name: "Cao tốc Trung Lương",
        aliases: ["cao toc trung luong"],
        lat: 10.6,
        lng: 106.45,
        kind: "road",
        points: [
          [10.6, 106.45],
          [10.67, 106.55],
        ],
      },
      {
        name: "Bến Thành",
        aliases: ["ben thanh"],
        lat: 10.7725,
        lng: 106.698,
        kind: "landmark",
      },
      {
        name: "Chợ Đệm",
        aliases: ["cho dem"],
        lat: 10.68399,
        lng: 106.56557,
        kind: "junction",
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "OBSTRUCTION",
        roadText: "Cao tốc Trung Lương",
        fromText: "Bến Thành",
        toText: "Chợ Đệm",
        locationText: "Cao tốc Trung Lương, Chợ Đệm",
        evidenceQuote: "tấm bạc khá lớn rời giữa đường",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: (
        "Trên cao tốc Trung Lương đoạn qua trạm thu phí Chợ Đệm " +
        "hướng từ Bến Thành có tấm bạc khá lớn rời giữa đường."
      ),
      candidates: highwayCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      type: "OBSTRUCTION",
      matchedLabel: "Cao tốc Trung Lương",
      lat: 10.68399,
      lng: 106.56557,
      locationPrecision: "anchor",
    }));
  });

  it("chooses the segment-aligned point for a multi-point landmark", async () => {
    const landmarkCandidates = [
      {
        name: "Bình Triệu",
        aliases: ["binh trieu"],
        lat: 10.779156,
        lng: 106.635649,
        kind: "landmark",
        points: [
          [10.779156, 106.635649],
          [10.827348, 106.715907],
        ],
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        roadText: "Bình Triệu",
        locationText: "Bình Triệu",
        evidenceQuote: "giao lộ bình triệu tỉnh lộ bốn mươi ba sài đồng",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: (
        "Giao lộ Bình Triệu tỉnh lộ bốn mươi ba Sài Đồng " +
        "di chuyển chậm."
      ),
      candidates: landmarkCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      type: "CONGESTION",
      matchedLabel: "Bình Triệu",
      lat: 10.827348,
      lng: 106.715907,
      locationPrecision: "component",
    }));
  });

  it("uses a derived anchor to pick the correct same-name road component", async () => {
    const candidates = [
      {
        name: "Nguyễn Hữu Cảnh",
        aliases: ["nguyen huu canh"],
        lat: 10.79,
        lng: 106.71,
        kind: "road",
        components: [
          [
            [10.788, 106.709],
            [10.792, 106.712],
          ],
          [
            [10.748, 106.872],
            [10.751, 106.876],
          ],
        ],
      },
      {
        name: "Tôn Đức Thắng",
        aliases: ["ton duc thang"],
        lat: 10.7825,
        lng: 106.7062,
        kind: "road",
        points: [
          [10.7825, 106.7062],
          [10.783, 106.7065],
        ],
      },
    ];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        roadText: "Nguyễn Hữu Cảnh",
        locationText: "Nguyễn Hữu Cảnh, Tôn Đức Thắng",
        evidenceQuote: "Nguyễn Hữu Cảnh nút giao với Tôn Đức Thắng",
        confidence: 0.95,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      "Nguyễn Hữu Cảnh nút giao với Tôn Đức Thắng đang kẹt.",
    );
    expect(result.incidents).toHaveLength(1);
    const incident = result.incidents[0];
    expect(incident.matchedLabel).toBe("Nguyễn Hữu Cảnh");
    expect(incident.lat).toBeGreaterThan(10.77);
    expect(incident.lng).toBeLessThan(106.75);
  });

  it("drops a regional incident outside Ho Chi Minh City", async () => {
    const regionalCandidates = [{
      name: "Cầu vượt Tân Vạn",
      aliases: ["cau vuot tan van"],
      lat: 10.943,
      lng: 107.14,
      kind: "bridge",
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "ACCIDENT",
        roadText: "Cầu vượt Tân Vạn",
        locationText: "Cầu vượt Tân Vạn hướng về Suối Tiên",
        evidenceQuote: "tai nạn liên hoàn ở cầu vượt Tân Vạn",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Có tai nạn liên hoàn ở cầu vượt Tân Vạn hướng về Suối Tiên.",
      candidates: regionalCandidates,
    });
    expect(result.incidents).toEqual([]);
    expect(result.decision.isTrafficIncident).toBe(false);
  });

  it("keeps expressways and bridges that overlap merged HCMC", async () => {
    const regionalCandidates = [{
      name: "Cao tốc Long Thành - Dầu Giây",
      aliases: ["cao toc long thanh dau giay"],
      lat: 10.79,
      lng: 106.75,
      kind: "road",
      points: [[10.79, 106.75], [10.791, 106.751]],
    }];
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue(null);
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Cao tốc Long Thành - Dầu Giây",
        locationText: "Cao tốc Long Thành - Dầu Giây",
        evidenceQuote: "xe đông trên cao tốc Long Thành Dầu Giây",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Xe đông trên cao tốc Long Thành Dầu Giây.",
      candidates: regionalCandidates,
    });
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Cao tốc Long Thành - Dầu Giây",
      lat: 10.79,
      lng: 106.75,
    }));
  });

  it("drops a point outside the city boundary", async () => {
    const regionalCandidates = [{
      name: "Nguyễn Thị Định",
      aliases: ["nguyen thi dinh"],
      lat: 10.943,
      lng: 107.14,
      kind: "road",
      points: [[10.943, 107.14], [10.944, 107.141]],
    }];
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue(null);
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "ACCIDENT",
        roadText: "Nguyễn Thị Định",
        locationText: "Nguyễn Thị Định",
        evidenceQuote: "va chạm trên Nguyễn Thị Định",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Có va chạm trên Nguyễn Thị Định.",
      candidates: regionalCandidates,
    });
    expect(result.incidents).toEqual([]);
  });

  it("drops Dau Giay even though it is inside the broad bounding box", async () => {
    const regionalCandidates = [{
      name: "Dầu Giây",
      aliases: ["dau giay"],
      lat: 10.943,
      lng: 107.14,
      kind: "road",
    }];
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue(null);
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "LOW",
        roadText: "Dầu Giây",
        locationText: "Dầu Giây",
        evidenceQuote: "xe di chuyển chậm ở Dầu Giây",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Các phương tiện di chuyển chậm ở Dầu Giây.",
      candidates: regionalCandidates,
    });
    expect(result.incidents).toEqual([]);
    expect(result.decision.isTrafficIncident).toBe(false);
  });

  it("accepts Cau Phu Cuong inside merged HCMC", async () => {
    const regionalCandidates = [{
      name: "Cầu Phú Cường",
      aliases: ["cau phu cuong"],
      lat: 10.981,
      lng: 106.643,
      kind: "bridge",
    }];
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue(null);
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Cầu Phú Cường",
        locationText: "Cầu Phú Cường",
        evidenceQuote: "xe đông ở Cầu Phú Cường",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Ghi nhận xe đông ở Cầu Phú Cường.",
      candidates: regionalCandidates,
    });
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Cầu Phú Cường",
      lat: 10.981,
      lng: 106.643,
    }));
  });

  it("rejects generic place-kind MapTiler matches", async () => {
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue({
      lat: 10.9422076,
      lng: 106.5402563,
      label: "Đình",
      kind: "place",
    });
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        locationText: "Đình",
        evidenceQuote: "đường đình tiên hoàng xe đông",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Đường Đình Tiên Hoàng xe đông.",
      candidates: [],
    });
    expect(result.incidents).toEqual([]);
  });

  it("rejects a Hanoi Cau Thang Long report matched to HCMC Thang Long road", async () => {
    const candidates = [{
      name: "Thăng Long",
      aliases: ["thang long"],
      lat: 10.802452,
      lng: 106.66053,
      kind: "road",
      points: [[10.801, 106.66], [10.805, 106.661]],
      components: [[[10.801, 106.66], [10.805, 106.661]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Thăng Long",
        locationText: "Thăng Long",
        evidenceQuote: "ở ngay gần trên cầu thăng long đoạn đường này cũng khá là tắt",
        confidence: 0.85,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      "Ở ngay gần trên cầu Thăng Long đoạn đường này cũng khá là tắt.",
    );
    expect(result.incidents).toEqual([]);
    expect(result.decision.isTrafficIncident).toBe(false);
  });

  it("rejects Hanoi Pham Van Dong report pointing to Cau Thang Long", async () => {
    const candidates = [{
      name: "Phạm Văn Đồng",
      aliases: ["pham van dong"],
      lat: 10.8153087,
      lng: 106.6803676,
      kind: "road",
      points: [[10.815, 106.68], [10.82, 106.69]],
      components: [[[10.815, 106.68], [10.82, 106.69]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Phạm Văn Đồng",
        locationText: "Phạm Văn Đồng",
        evidenceQuote: [
          "đường phạm văn đồng đoạn có vòng xoay đang ùn tắc khó khăn",
          "hướng đi lên cầu thăng long",
        ].join(" "),
        confidence: 0.9,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      "Đường Phạm Văn Đồng đoạn có vòng xoay đang ùn tắc khó khăn hướng đi lên cầu Thăng Long.",
    );
    expect(result.incidents).toEqual([]);
  });

  it("rejects Hanoi Dam Quang Trung report matching HCMC Quang Trung road", async () => {
    const candidates = [{
      name: "Quang Trung",
      aliases: ["quang trung"],
      lat: 10.8282358,
      lng: 106.6748788,
      kind: "road",
      points: [[10.827, 106.674], [10.829, 106.676]],
      components: [[[10.827, 106.674], [10.829, 106.676]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quang Trung",
        locationText: "Quang Trung",
        evidenceQuote: [
          "tình hình giao thông trên tuyến đường đàm quang trung",
          "khu vực xung quanh cổng vào triển lãm vẫn diễn ra khá phức tạp",
        ].join(" "),
        confidence: 0.9,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      [
        "Tình hình giao thông trên tuyến đường Đàm Quang Trung",
        "khu vực xung quanh cổng vào triển lãm vẫn diễn ra khá phức tạp.",
      ].join(" "),
    );
    expect(result.incidents).toEqual([]);
  });

  it("rejects Hanoi Chuong Duong Ha Noi report matching HCMC Nguyen Van Cu", async () => {
    const candidates = [{
      name: "Nguyễn Văn Cừ",
      aliases: ["nguyen van cu"],
      lat: 10.7603815,
      lng: 106.6836659,
      kind: "road",
      points: [[10.7529, 106.5781], [10.7604, 106.6837]],
      components: [[[10.7529, 106.5781], [10.7604, 106.6837]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Nguyễn Văn Cừ",
        locationText: "Nguyễn Văn Cừ",
        evidenceQuote: [
          "bây giờ sáng trên đường nguyễn văn cừ",
          "hướng về cầu chương dương hà nội dòng phương tiện đông đúc",
        ].join(" "),
        confidence: 0.95,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      [
        "Bây giờ sáng trên đường Nguyễn Văn Cừ",
        "hướng về cầu Chương Dương Hà Nội dòng phương tiện đông đúc.",
      ].join(" "),
    );
    expect(result.incidents).toEqual([]);
  });

  it("rejects Dong Nai reports matched to HCMC Quoc lo 1 and Thong Nhat", async () => {
    const candidates = [{
      name: "Quốc lộ 1",
      aliases: ["quoc lo 1"],
      lat: 10.893445,
      lng: 106.834058,
      kind: "road",
      points: [[10.892, 106.833], [10.894, 106.835]],
      components: [[[10.892, 106.833], [10.894, 106.835]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }, {
      name: "Thống Nhất",
      aliases: ["thong nhat"],
      lat: 10.830714,
      lng: 106.6635761,
      kind: "road",
      points: [[10.83, 106.663], [10.832, 106.664]],
      components: [[[10.83, 106.663], [10.832, 106.664]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Quốc lộ 1",
        locationText: "Quốc lộ 1",
        evidenceQuote: [
          "quốc lộ một đi qua khu vực là ngã tư bồn nước",
          "địa bàn thành phố đồng nai thì xe đông di chuyển chậm",
        ].join(" "),
        confidence: 0.9,
        cleared: false,
      }, {
        type: "ACCIDENT",
        severity: "HIGH",
        roadText: "Thống Nhất",
        locationText: "Thống Nhất",
        evidenceQuote: [
          "tai nạn vừa xảy ra trên quốc lộ hai mươi",
          "đoạn qua khu vực thống nhất đồng nai",
        ].join(" "),
        confidence: 0.9,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      [
        "Quốc lộ một đi qua khu vực là ngã tư Bồn Nước",
        "địa bàn thành phố Đồng Nai thì xe đông di chuyển chậm.",
        "Tai nạn vừa xảy ra trên quốc lộ hai mươi",
        "đoạn qua khu vực Thống Nhất Đồng Nai.",
      ].join(" "),
    );
    expect(result.incidents).toEqual([]);
  });

  it("rejects Hanoi Duong So 23 report at Cau Thuong Dinh", async () => {
    const candidates = [{
      name: "Đường Số 23",
      aliases: ["duong so 23"],
      lat: 10.964834,
      lng: 106.506395,
      kind: "road",
      points: [[10.964, 106.506], [10.965, 106.507]],
      components: [[[10.964, 106.506], [10.965, 106.507]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Đường Số 23",
        locationText: "Đường Số 23",
        evidenceQuote: [
          "đường hai chấm năm đoạn cầu thượng đình",
          "đang ùn tắc di chuyển khó khăn",
        ].join(" "),
        confidence: 0.9,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      [
        "Đường hai chấm năm đoạn cầu Thượng Đình",
        "đang ùn tắc di chuyển khó khăn.",
      ].join(" "),
    );
    expect(result.incidents).toEqual([]);
  });

  it("rejects generic Duong Quan Ly candidate selected from outro", async () => {
    const candidates = [{
      name: "Đường Quản Lý",
      aliases: ["duong quan ly", "quan ly"],
      lat: 10.87023,
      lng: 106.777917,
      kind: "road",
      points: [[10.8702, 106.7777], [10.8703, 106.7781]],
      components: [[[10.8702, 106.7777], [10.8703, 106.7781]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "LOW",
        roadText: "Đường Quản Lý",
        locationText: "Đường Quản Lý",
        evidenceQuote: [
          "cầu vượt linh. mực linh xuân về cầu vượt sóng thần",
          "cũng là một tuyến đường đông chậm",
        ].join(" "),
        confidence: 0.9,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      [
        "Cầu vượt Linh Xuân về cầu vượt Sóng Thần",
        "cũng là một tuyến đường đông chậm.",
      ].join(" "),
    );
    expect(result.incidents).toEqual([]);
  });

  it("rejects directional Di Tay Ninh bridge candidate", async () => {
    const candidates = [{
      name: "Đi Tây Ninh",
      aliases: ["di tay ninh"],
      lat: 10.7164773,
      lng: 106.598959,
      kind: "bridge",
      points: [[10.7164, 106.5989], [10.7166, 106.5994]],
      components: [[[10.7164, 106.5989], [10.7166, 106.5994]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }, {
      name: "Đường Trần Văn Giàu",
      aliases: ["duong tran van giau"],
      lat: 10.749,
      lng: 106.592,
      kind: "road",
      points: [[10.749, 106.592], [10.750, 106.593]],
      components: [[[10.749, 106.592], [10.750, 106.593]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Đi Tây Ninh",
        locationText: "Đi Tây Ninh",
        evidenceQuote: [
          "đường trần văn dầu đoạn qua cầu đuôi hướng đi tây ninh",
          "xã vĩnh lộc ở đây xe đông di chuyển chậm",
        ].join(" "),
        confidence: 0.95,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      [
        "Đường Trần Văn Dầu đoạn qua cầu Đuôi hướng đi Tây Ninh",
        "xã Vĩnh Lộc ở đây xe đông di chuyển chậm.",
      ].join(" "),
    );
    expect(result.incidents).toEqual([]);
  });

  it("caps an incident quote without label support to watch confidence", async () => {
    const candidates = [{
      name: "Phạm Hùng",
      aliases: ["pham hung"],
      lat: 10.740129,
      lng: 106.669149,
      kind: "road",
      points: [[10.74, 106.669], [10.741, 106.67]],
      components: [[[10.74, 106.669], [10.741, 106.67]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Phạm Hùng",
        locationText: "Phạm Hùng",
        evidenceQuote: "xe cũng đông di chuyển chậm",
        confidence: 0.95,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      "Đường Phạm Hùng xe cũng đông di chuyển chậm.",
    );
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Phạm Hùng",
      confidence: 0.85,
      providerConfidence: 0.95,
    }));
  });

  it("keeps HCMC Duong Ha Noi reports", async () => {
    const candidates = [{
      name: "Hà Nội",
      aliases: ["ha noi"],
      lat: 10.8628139,
      lng: 106.6108159,
      kind: "road",
      points: [[10.862, 106.61], [10.864, 106.612]],
      components: [[[10.862, 106.61], [10.864, 106.612]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Hà Nội",
        locationText: "Hà Nội",
        evidenceQuote: "xe đông trên đường hà nội đoạn qua bình chánh",
        confidence: 0.9,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      "Xe đông trên đường Hà Nội đoạn qua Bình Chánh.",
    );
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0].matchedLabel).toBe("Hà Nội");
  });

  it("keeps HCMC Thang Long road and Xa lo Ha Noi reports", async () => {
    const candidates = [{
      name: "Thăng Long",
      aliases: ["thang long"],
      lat: 10.802452,
      lng: 106.66053,
      kind: "road",
      points: [[10.801, 106.66], [10.805, 106.661]],
      components: [[[10.801, 106.66], [10.805, 106.661]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }, {
      name: "Xa lộ Hà Nội",
      aliases: ["xa lo ha noi"],
      lat: 10.85,
      lng: 106.77,
      kind: "road",
      points: [[10.85, 106.77], [10.854, 106.774]],
      components: [[[10.85, 106.77], [10.854, 106.774]]],
      ambiguous: false,
      generic: false,
      componentCount: 1,
      componentSpanMeters: 0,
    }];
    const raw = {
      isTrafficIncident: true,
      reason: "test",
      incidents: [{
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Thăng Long",
        locationText: "Thăng Long",
        evidenceQuote: "đường thăng long giao với phan trúc duyện xe đông chuyển động chậm",
        confidence: 0.9,
        cleared: false,
      }, {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Xa lộ Hà Nội",
        locationText: "Xa lộ Hà Nội",
        evidenceQuote: "xe đông trên xa lộ hà nội đoạn qua thủ đức",
        confidence: 0.9,
        cleared: false,
      }],
    };
    const result = await resolveIncidents(
      raw,
      candidates,
      [
        "Đường Thăng Long giao với Phan Trúc Duyện xe đông chuyển động chậm.",
        "Xe đông trên Xa lộ Hà Nội đoạn qua Thủ Đức.",
      ].join(" "),
    );
    expect(result.incidents).toHaveLength(2);
    expect(result.incidents[0].matchedLabel).toBe("Thăng Long");
    expect(result.incidents[1].matchedLabel).toBe("Xa lộ Hà Nội");
  });

  it("drops a single-point road when MapTiler contradicts it", async () => {
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue({
      lat: 10.724,
      lng: 106.698,
      label: "Nguyễn Hữu Thọ",
      kind: "road",
    });
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Hẻm 563 Nguyễn An Ninh",
        locationText: "Hẻm 563 Nguyễn An Ninh",
        evidenceQuote: "xe di chuyển chậm trên hẻm 563 nguyễn an ninh",
        confidence: 0.92,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Xe di chuyển chậm trên hẻm 563 Nguyễn An Ninh.",
      candidates: [{
        name: "Hẻm 563 Nguyễn An Ninh",
        aliases: ["hem 563 nguyen an ninh"],
        lat: 10.3654535,
        lng: 107.0931336,
        kind: "road",
      }],
    });
    expect(result.incidents).toEqual([]);
  });

  it("snaps a long road without anchors to the nearest component", async () => {
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue({
      lat: 10.855,
      lng: 106.805,
      label: "Nguyễn Văn Linh",
      kind: "road",
    });
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Nguyễn Văn Linh",
        locationText: "Nguyễn Văn Linh",
        evidenceQuote: "kẹt xe trên Nguyễn Văn Linh",
        confidence: 0.9,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe trên Nguyễn Văn Linh.",
      candidates: [{
        name: "Nguyễn Văn Linh",
        aliases: ["nguyen van linh"],
        lat: 10.70,
        lng: 106.60,
        kind: "road",
        points: [[10.70, 106.60], [10.85, 106.80]],
        components: [
          [[10.70, 106.60], [10.705, 106.605]],
          [[10.85, 106.80], [10.855, 106.805]],
        ],
      }],
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Nguyễn Văn Linh",
      lat: 10.855,
      lng: 106.805,
    }));
  });

  it("rejects a road point that is far from its anchors", async () => {
    const farCandidates = [
      {
        name: "Nguyễn Văn Linh",
        aliases: ["nguyen van linh"],
        lat: 10.70,
        lng: 106.60,
        kind: "road",
        points: [[10.70, 106.60], [10.705, 106.605]],
      },
      {
        name: "Bình Thuận",
        aliases: ["binh thuan"],
        lat: 10.85,
        lng: 106.80,
        kind: "junction",
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "ACCIDENT",
        roadText: "Nguyễn Văn Linh",
        toText: "Bình Thuận",
        locationText: "Nguyễn Văn Linh, Bình Thuận",
        evidenceQuote: "va chạm trên Nguyễn Văn Linh",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Có va chạm trên Nguyễn Văn Linh hướng về Bình Thuận.",
      candidates: farCandidates,
    });
    expect(result.incidents).toEqual([]);
    expect(mapTilerGeocoder.geocodeLocation).not.toHaveBeenCalled();
  });

  it("accepts congestion with severity", async () => {
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "HIGH",
        roadText: "Cầu Sài Gòn",
        locationText: "Cầu Sài Gòn",
        evidenceQuote: "Kẹt xe kéo dài ở Cầu Sài Gòn",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe kéo dài ở Cầu Sài Gòn.",
      candidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      type: "CONGESTION",
      severity: "HIGH",
      matchedLabel: "Cầu Sài Gòn",
    }));
  });

  it("drops congestion when a hazard is present", async () => {
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "ACCIDENT",
        roadText: "Cầu Sài Gòn",
        locationText: "Cầu Sài Gòn",
        evidenceQuote: "Va chạm ở Cầu Sài Gòn",
        confidence: 0.95,
        cleared: false,
      },
      {
        type: "CONGESTION",
        severity: "HIGH",
        roadText: "Cầu Sài Gòn",
        locationText: "Cầu Sài Gòn",
        evidenceQuote: "gây kẹt xe kéo dài",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Va chạm ở Cầu Sài Gòn gây kẹt xe kéo dài.",
      candidates,
    });
    expect(result.incidents).toHaveLength(1);
    expect(result.incidents[0].type).toBe("ACCIDENT");
  });

  it("falls back to Cloudflare when Gemini is rate limited", async () => {
    process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
    process.env.CLOUDFLARE_ACCOUNT_ID = "account";
    process.env.CLOUDFLARE_API_TOKEN = "token";
    process.env.CLOUDFLARE_MODEL =
      "@cf/mistralai/mistral-small-3.1-24b-instruct";
    try {
      const fetchMock = jest.mocked(global.fetch)
        .mockResolvedValueOnce({
          ok: false,
          status: 429,
        } as never)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({
            choices: [{
              message: {
                content: JSON.stringify({
                  isTrafficIncident: true,
                  reason: "fallback",
                  type: "ACCIDENT",
                  roadText: "Cầu Sài Gòn",
                  locationText: "Cầu Sài Gòn",
                  evidenceQuote: "Va chạm ở Cầu Sài Gòn",
                  confidence: 0.95,
                  cleared: false,
                }),
              },
            }],
          }),
        } as never);
      const result = await extractRadio({
        source,
        transcript: "Va chạm ở Cầu Sài Gòn",
        candidates,
      });
      expect(result.provider).toBe("cloudflare");
      expect(result.fallbackReason).toBe("provider_error");
      expect(result.incidents[0].confidence).toBe(0.85);
      expect(result.incidents[0].providerConfidence).toBe(0.95);
      expect(result.incidents[0].fallback).toBe(true);
      expect(fetchMock).toHaveBeenCalledTimes(2);
    } finally {
      delete process.env.RADIO_EXTRACT_FALLBACK;
      delete process.env.CLOUDFLARE_ACCOUNT_ID;
      delete process.env.CLOUDFLARE_API_TOKEN;
      delete process.env.CLOUDFLARE_MODEL;
    }
  });

  it("returns multiple Cloudflare fallback incidents", async () => {
    process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
    process.env.CLOUDFLARE_ACCOUNT_ID = "account";
    process.env.CLOUDFLARE_API_TOKEN = "token";
    process.env.CLOUDFLARE_MODEL =
      "@cf/mistralai/mistral-small-3.1-24b-instruct";
    try {
      jest.mocked(global.fetch)
        .mockResolvedValueOnce({
          ok: false,
          status: 429,
        } as never)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({
            choices: [{
              message: {
                content: JSON.stringify({
                  isTrafficIncident: true,
                  reason: "two congested locations",
                  incidents: [
                    {
                      type: "CONGESTION",
                      roadText: "Cầu Sài Gòn",
                      locationText: "Cầu Sài Gòn",
                      evidenceQuote: "kẹt xe ở Cầu Sài Gòn",
                      confidence: 0.95,
                      cleared: false,
                    },
                    {
                      type: "CONGESTION",
                      roadText: "Ngã tư Hàng Xanh",
                      locationText: "Ngã tư Hàng Xanh",
                      evidenceQuote: "Ngã tư Hàng Xanh",
                      confidence: 0.95,
                      cleared: false,
                    },
                  ],
                }),
              },
            }],
          }),
        } as never);
      const result = await extractRadio({
        source,
        transcript: "Kẹt xe ở Cầu Sài Gòn và Ngã tư Hàng Xanh.",
        candidates,
      });
      expect(result.provider).toBe("cloudflare");
      expect(result.incidents).toHaveLength(2);
      expect(result.incidents.every(
        (incident) => incident.confidence === 0.85 &&
          incident.fallback === true,
      )).toBe(true);
    } finally {
      delete process.env.RADIO_EXTRACT_FALLBACK;
      delete process.env.CLOUDFLARE_ACCOUNT_ID;
      delete process.env.CLOUDFLARE_API_TOKEN;
      delete process.env.CLOUDFLARE_MODEL;
    }
  });

  it("falls back when Gemini checks omit a congested location", async () => {
    process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
    process.env.RADIO_INCOMPLETE_FALLBACK = "cloudflare";
    process.env.CLOUDFLARE_ACCOUNT_ID = "account";
    process.env.CLOUDFLARE_API_TOKEN = "token";
    process.env.CLOUDFLARE_MODEL =
      "@cf/mistralai/mistral-small-3.1-24b-instruct";
    try {
      jest.mocked(global.fetch)
        .mockResolvedValueOnce(geminiResponse(
          [{
            type: "CONGESTION",
            roadText: "Cầu Sài Gòn",
            locationText: "Cầu Sài Gòn",
            evidenceQuote: "Kẹt xe ở Cầu Sài Gòn",
            confidence: 0.85,
            cleared: false,
          }],
          {},
          [
            {roadText: "Cầu Sài Gòn", state: "CONGESTION"},
            {roadText: "Ngã tư Hàng Xanh", state: "CONGESTION"},
          ],
        ) as never)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({
            choices: [{
              message: {
                content: JSON.stringify({
                  isTrafficIncident: true,
                  reason: "two congested locations",
                  incidents: [
                    {
                      type: "CONGESTION",
                      roadText: "Cầu Sài Gòn",
                      locationText: "Cầu Sài Gòn",
                      evidenceQuote: "Kẹt xe ở Cầu Sài Gòn",
                      confidence: 0.95,
                      cleared: false,
                    },
                    {
                      type: "CONGESTION",
                      roadText: "Ngã tư Hàng Xanh",
                      locationText: "Ngã tư Hàng Xanh",
                      evidenceQuote: "Ngã tư Hàng Xanh",
                      confidence: 0.95,
                      cleared: false,
                    },
                  ],
                }),
              },
            }],
          }),
        } as never);
      const result = await extractRadio({
        source,
        transcript: "Kẹt xe ở Cầu Sài Gòn và Ngã tư Hàng Xanh.",
        candidates,
      });
      expect(result.provider).toBe("cloudflare");
      expect(result.fallbackReason).toBe("incomplete");
      expect(result.incidents).toHaveLength(2);
      expect(result.incidents.every(
        (incident) => incident.fallback === true,
      )).toBe(true);
    } finally {
      delete process.env.RADIO_EXTRACT_FALLBACK;
      delete process.env.RADIO_INCOMPLETE_FALLBACK;
      delete process.env.CLOUDFLARE_ACCOUNT_ID;
      delete process.env.CLOUDFLARE_API_TOKEN;
      delete process.env.CLOUDFLARE_MODEL;
    }
  });

  it("returns partial Gemini result by default when incomplete fallback is off", async () => {
    process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
    process.env.CLOUDFLARE_ACCOUNT_ID = "account";
    process.env.CLOUDFLARE_API_TOKEN = "token";
    process.env.CLOUDFLARE_MODEL =
      "@cf/mistralai/mistral-small-3.1-24b-instruct";
    delete process.env.RADIO_INCOMPLETE_FALLBACK;
    try {
      const fetchMock = jest.mocked(global.fetch).mockResolvedValueOnce(
        geminiResponse(
          [{
            type: "CONGESTION",
            roadText: "Cầu Sài Gòn",
            locationText: "Cầu Sài Gòn",
            evidenceQuote: "Kẹt xe ở Cầu Sài Gòn",
            confidence: 0.85,
            cleared: false,
          }],
          {reason: "partial"},
          [
            {roadText: "Cầu Sài Gòn", state: "CONGESTION"},
            {roadText: "Ngã tư Hàng Xanh", state: "CONGESTION"},
          ],
        ) as never,
      );
      const result = await extractRadio({
        source,
        transcript: "Kẹt xe ở Cầu Sài Gòn và Ngã tư Hàng Xanh.",
        candidates,
      });
      expect(result.provider).toBe("gemini");
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(result.decision.reason).toContain("Thiếu địa điểm");
    } finally {
      delete process.env.RADIO_EXTRACT_FALLBACK;
      delete process.env.CLOUDFLARE_ACCOUNT_ID;
      delete process.env.CLOUDFLARE_API_TOKEN;
      delete process.env.CLOUDFLARE_MODEL;
    }
  });

  it("caps fallback confidence at 0.85 by default", async () => {
    process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
    process.env.CLOUDFLARE_ACCOUNT_ID = "account";
    process.env.CLOUDFLARE_API_TOKEN = "token";
    process.env.CLOUDFLARE_MODEL =
      "@cf/mistralai/mistral-small-3.1-24b-instruct";
    delete process.env.RADIO_FALLBACK_CONFIDENCE;
    try {
      jest.mocked(global.fetch)
        .mockResolvedValueOnce({ok: false, status: 429} as never)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({
            choices: [{
              message: {
                content: JSON.stringify({
                  isTrafficIncident: true,
                  reason: "fallback",
                  type: "FLOOD",
                  roadText: "Cầu Sài Gòn",
                  locationText: "Cầu Sài Gòn",
                  evidenceQuote: "Ngập nặng ở Cầu Sài Gòn",
                  confidence: 0.99,
                  cleared: false,
                }),
              },
            }],
          }),
        } as never);
      const result = await extractRadio({
        source,
        transcript: "Ngập nặng ở Cầu Sài Gòn",
        candidates,
      });
      expect(result.incidents[0].confidence).toBe(0.85);
      expect(result.incidents[0].providerConfidence).toBe(0.99);
    } finally {
      delete process.env.RADIO_EXTRACT_FALLBACK;
      delete process.env.CLOUDFLARE_ACCOUNT_ID;
      delete process.env.CLOUDFLARE_API_TOKEN;
      delete process.env.CLOUDFLARE_MODEL;
    }
  });

  it("drops a ward-only resolution from extraction", async () => {
    const wardCandidates = [{
      name: "Phường Bến Thành",
      aliases: ["phuong ben thanh", "ben thanh"],
      lat: 10.7725,
      lng: 106.698,
      kind: "ward",
    }];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        roadText: "Phường Bến Thành",
        locationText: "Phường Bến Thành",
        evidenceQuote: "kẹt xe ở phường bến thành",
        confidence: 0.95,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe ở Phường Bến Thành.",
      candidates: wardCandidates,
    });
    expect(result.incidents).toEqual([]);
  });

  it("keeps Gemini when checks match returned incidents", async () => {
    const fetchMock = jest.mocked(global.fetch).mockResolvedValue(
      geminiResponse(
        [{
          type: "CONGESTION",
          roadText: "Cầu Sài Gòn",
          locationText: "Cầu Sài Gòn",
          evidenceQuote: "Kẹt xe ở Cầu Sài Gòn",
          confidence: 0.85,
          cleared: false,
        }],
        {},
        [{roadText: "Cầu Sài Gòn", state: "CONGESTION"}],
      ) as never,
    );
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe ở Cầu Sài Gòn.",
      candidates,
    });
    expect(result.provider).toBe("gemini");
    expect(result.incidents).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("returns the partial Gemini result when fallback is disabled", async () => {
    jest.mocked(global.fetch).mockResolvedValue(
      geminiResponse(
        [{
          type: "CONGESTION",
          roadText: "Cầu Sài Gòn",
          locationText: "Cầu Sài Gòn",
          evidenceQuote: "Kẹt xe ở Cầu Sài Gòn",
          confidence: 0.85,
          cleared: false,
        }],
        {reason: "Một địa điểm đông chậm"},
        [
          {roadText: "Cầu Sài Gòn", state: "CONGESTION"},
          {roadText: "Ngã tư Hàng Xanh", state: "CONGESTION"},
        ],
      ) as never,
    );
    const result = await extractRadio({
      source,
      transcript: "Kẹt xe ở Cầu Sài Gòn và Ngã tư Hàng Xanh.",
      candidates,
    });
    expect(result.provider).toBe("gemini");
    expect(result.incidents).toHaveLength(1);
    expect(result.decision.reason).toContain("Thiếu địa điểm");
    expect(result.decision.reason).toContain("Ngã tư Hàng Xanh");
  });

  it("falls back when Gemini checks conflict with isTrafficIncident=false", async () => {
    process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
    process.env.RADIO_INCOMPLETE_FALLBACK = "cloudflare";
    process.env.CLOUDFLARE_ACCOUNT_ID = "account";
    process.env.CLOUDFLARE_API_TOKEN = "token";
    process.env.CLOUDFLARE_MODEL =
      "@cf/mistralai/mistral-small-3.1-24b-instruct";
    try {
      jest.mocked(global.fetch)
        .mockResolvedValueOnce(geminiResponse(
          [],
          {isTrafficIncident: false, reason: "multiple locations"},
          [{roadText: "Cầu Sài Gòn", state: "CONGESTION"}],
        ) as never)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({
            choices: [{
              message: {
                content: JSON.stringify({
                  isTrafficIncident: true,
                  reason: "fallback",
                  incidents: [{
                    type: "CONGESTION",
                    roadText: "Cầu Sài Gòn",
                    locationText: "Cầu Sài Gòn",
                    evidenceQuote: "Kẹt xe ở Cầu Sài Gòn",
                    confidence: 0.95,
                    cleared: false,
                  }],
                }),
              },
            }],
          }),
        } as never);
      const result = await extractRadio({
        source,
        transcript: "Kẹt xe ở Cầu Sài Gòn.",
        candidates,
      });
      expect(result.provider).toBe("cloudflare");
      expect(result.incidents).toHaveLength(1);
      expect(result.incidents[0].fallback).toBe(true);
    } finally {
      delete process.env.RADIO_EXTRACT_FALLBACK;
      delete process.env.RADIO_INCOMPLETE_FALLBACK;
      delete process.env.CLOUDFLARE_ACCOUNT_ID;
      delete process.env.CLOUDFLARE_API_TOKEN;
      delete process.env.CLOUDFLARE_MODEL;
    }
  });

  it("keeps a hazard when checks also list congestion", async () => {
    jest.mocked(mapTilerGeocoder.geocodeLocation).mockResolvedValue({
      lat: 10.8014,
      lng: 106.7116,
      label: "Ngã tư Hàng Xanh",
      kind: "junction",
    });
    const result = await resolveIncidents(
      {
        isTrafficIncident: true,
        reason: "hazard",
        checks: [
          {roadText: "Cầu Sài Gòn", state: "CONGESTION"},
          {roadText: "Ngã tư Hàng Xanh", state: "HAZARD"},
        ],
        incidents: [{
          type: "ACCIDENT",
          roadText: "Ngã tư Hàng Xanh",
          locationText: "Ngã tư Hàng Xanh",
          evidenceQuote: "va chạm ở Ngã tư Hàng Xanh",
          confidence: 0.95,
          cleared: false,
        }],
      },
      candidates,
      "va chạm ở Ngã tư Hàng Xanh",
    );
    expect(result.incomplete).toEqual([]);
    expect(result.incidents).toHaveLength(1);
  });

  it("drops a Cloudflare forecast that is not a current incident", async () => {
    process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
    process.env.CLOUDFLARE_ACCOUNT_ID = "account";
    process.env.CLOUDFLARE_API_TOKEN = "token";
    process.env.CLOUDFLARE_MODEL =
      "@cf/mistralai/mistral-small-3.1-24b-instruct";
    try {
      jest.mocked(global.fetch)
        .mockResolvedValueOnce({
          ok: false,
          status: 429,
        } as never)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({
            choices: [{
              message: {
                content: JSON.stringify({
                  isTrafficIncident: true,
                  reason: "forecast",
                  type: "CONGESTION",
                  severity: "MEDIUM",
                  roadText: "Ngã Tư Công Nghệ",
                  locationText: "Ngã Tư Công Nghệ",
                  evidenceQuote:
                    "ùn tắc sẽ còn tăng ở công viên công nghệ quốc tế",
                  confidence: 0.85,
                  cleared: false,
                }),
              },
            }],
          }),
        } as never);
      const result = await extractRadio({
        source,
        transcript:
          "Ùn tắc sẽ còn tăng ở công viên công nghệ quốc tế.",
        candidates: [{
          name: "Ngã Tư Công Nghệ",
          aliases: ["nga tu cong nghe"],
          lat: 10.8389551,
          lng: 106.8114806,
          kind: "road",
          points: [
            [10.8389551, 106.8114806],
            [10.839, 106.8115],
          ],
        }],
      });
      expect(result.provider).toBe("cloudflare");
      expect(result.incidents).toEqual([]);
    } finally {
      delete process.env.RADIO_EXTRACT_FALLBACK;
      delete process.env.CLOUDFLARE_ACCOUNT_ID;
      delete process.env.CLOUDFLARE_API_TOKEN;
      delete process.env.CLOUDFLARE_MODEL;
    }
  });

  it("drops a junction label that is not in the transcript", async () => {
    process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
    process.env.CLOUDFLARE_ACCOUNT_ID = "account";
    process.env.CLOUDFLARE_API_TOKEN = "token";
    process.env.CLOUDFLARE_MODEL =
      "@cf/mistralai/mistral-small-3.1-24b-instruct";
    try {
      jest.mocked(global.fetch)
        .mockResolvedValueOnce({
          ok: false,
          status: 429,
        } as never)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({
            choices: [{
              message: {
                content: JSON.stringify({
                  isTrafficIncident: true,
                  reason: "congestion",
                  type: "CONGESTION",
                  severity: "MEDIUM",
                  roadText: "Ngã Tư Công Nghệ",
                  locationText: "Ngã Tư Công Nghệ",
                  evidenceQuote: "xe đông và di chuyển rất chậm",
                  confidence: 0.85,
                  cleared: false,
                }),
              },
            }],
          }),
        } as never);
      const result = await extractRadio({
        source,
        transcript: "Khu công nghệ xe đông và di chuyển rất chậm.",
        candidates: [{
          name: "Ngã Tư Công Nghệ",
          aliases: ["nga tu cong nghe"],
          lat: 10.8389551,
          lng: 106.8114806,
          kind: "road",
          points: [
            [10.8389551, 106.8114806],
            [10.839, 106.8115],
          ],
        }],
      });
      expect(result.incidents).toEqual([]);
    } finally {
      delete process.env.RADIO_EXTRACT_FALLBACK;
      delete process.env.CLOUDFLARE_ACCOUNT_ID;
      delete process.env.CLOUDFLARE_API_TOKEN;
      delete process.env.CLOUDFLARE_MODEL;
    }
  });

  it("derives range anchors from the transcript when the model omits them", async () => {
    const pointCandidates = [
      {
        name: "Lũy Bán Bích",
        aliases: ["luy ban bich"],
        lat: 10.783,
        lng: 106.635,
        kind: "road",
        points: [
          [10.7958, 106.6383],
          [10.783, 106.635],
          [10.7703, 106.6318],
        ],
      },
      {
        name: "Âu Cơ",
        aliases: ["au co"],
        lat: 10.7958,
        lng: 106.6383,
        kind: "road",
        points: [[10.7958, 106.6383], [10.79, 106.64]],
      },
      {
        name: "Hòa Bình",
        aliases: ["hoa binh"],
        lat: 10.7703,
        lng: 106.6318,
        kind: "road",
        points: [[10.7703, 106.6318], [10.775, 106.632]],
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Lũy Bán Bích",
        locationText: "Lũy Bán Bích",
        evidenceQuote: "xe đông và di chuyển rất chậm",
        confidence: 0.85,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Trên Lũy Bán Bích từ giao lộ Âu Cơ đến giao lộ Hòa Bình " +
        "xe đông và di chuyển rất chậm.",
      candidates: pointCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Lũy Bán Bích",
      locationPrecision: "segment",
    }));
    expect(result.incidents[0].lat).toBeCloseTo(10.7831, 2);
    expect(result.incidents[0].lng).toBeCloseTo(106.635, 2);
  });

  it("derives a single crossing from the transcript when the model omits it", async () => {
    const crossingCandidates = [
      {
        name: "Nguyễn Tất Thành",
        aliases: ["nguyen tat thanh"],
        lat: 10.7646,
        lng: 106.7074,
        kind: "road",
        points: [
          [10.7646, 106.7074],
          [10.77, 106.71],
          [10.78, 106.715],
        ],
      },
      {
        name: "Lê Văn Linh",
        aliases: ["le van linh"],
        lat: 10.7646,
        lng: 106.7074,
        kind: "road",
        points: [[10.7646, 106.7074], [10.76, 106.70]],
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Nguyễn Tất Thành",
        locationText: "Nguyễn Tất Thành",
        evidenceQuote: "xe đông di chuyển chậm ở cả hai hướng",
        confidence: 0.85,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Nguyễn Tất Thành tại giao lộ với Lê Văn Linh " +
        "xe đông di chuyển chậm ở cả hai hướng.",
      candidates: crossingCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Nguyễn Tất Thành",
      locationPrecision: "intersection",
    }));
    expect(result.incidents[0].lat).toBeCloseTo(10.7646, 2);
    expect(result.incidents[0].lng).toBeCloseTo(106.7074, 2);
  });

  it("tops up one explicit anchor from the transcript", async () => {
    const pointCandidates = [
      {
        name: "Lũy Bán Bích",
        aliases: ["luy ban bich"],
        lat: 10.783,
        lng: 106.635,
        kind: "road",
        points: [
          [10.7958, 106.6383],
          [10.783, 106.635],
          [10.7703, 106.6318],
        ],
      },
      {
        name: "Âu Cơ",
        aliases: ["au co"],
        lat: 10.7958,
        lng: 106.6383,
        kind: "road",
        points: [[10.7958, 106.6383], [10.79, 106.64]],
      },
      {
        name: "Hòa Bình",
        aliases: ["hoa binh"],
        lat: 10.7703,
        lng: 106.6318,
        kind: "road",
        points: [[10.7703, 106.6318], [10.775, 106.632]],
      },
    ];
    jest.mocked(global.fetch).mockResolvedValue(geminiResponse([
      {
        type: "CONGESTION",
        severity: "MEDIUM",
        roadText: "Lũy Bán Bích",
        toText: "Hòa Bình",
        locationText: "Lũy Bán Bích, Hòa Bình",
        evidenceQuote: "xe đông và di chuyển rất chậm",
        confidence: 0.85,
        cleared: false,
      },
    ]) as never);
    const result = await extractRadio({
      source,
      transcript:
        "Trên Lũy Bán Bích từ giao lộ Âu Cơ đến giao lộ Hòa Bình " +
        "xe đông và di chuyển rất chậm.",
      candidates: pointCandidates,
    });
    expect(result.incidents[0]).toEqual(expect.objectContaining({
      matchedLabel: "Lũy Bán Bích",
      locationPrecision: "segment",
    }));
    expect(result.incidents[0].lat).toBeCloseTo(10.7831, 2);
    expect(result.incidents[0].lng).toBeCloseTo(106.635, 2);
  });

  it("resolves a Cloudflare range through the segment index", async () => {
    process.env.RADIO_EXTRACT_FALLBACK = "cloudflare";
    process.env.CLOUDFLARE_ACCOUNT_ID = "account";
    process.env.CLOUDFLARE_API_TOKEN = "token";
    process.env.CLOUDFLARE_MODEL =
      "@cf/mistralai/mistral-small-3.1-24b-instruct";
    try {
      jest.mocked(global.fetch)
        .mockResolvedValueOnce({
          ok: false,
          status: 429,
        } as never)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({
            choices: [{
              message: {
                content: JSON.stringify({
                  isTrafficIncident: true,
                  reason: "fallback",
                  type: "CONGESTION",
                  roadText: "Lũy Bán Bích",
                  fromText: "Âu Cơ",
                  toText: "Hòa Bình",
                  locationText: "Lũy Bán Bích, Âu Cơ, Hòa Bình",
                  evidenceQuote: "xe đông và di chuyển rất chậm",
                  confidence: 0.95,
                  cleared: false,
                }),
              },
            }],
          }),
        } as never);
      const result = await extractRadio({
        source,
        transcript:
          "Trên Lũy Bán Bích từ giao lộ Âu Cơ đến giao lộ Hòa Bình " +
          "xe đông và di chuyển rất chậm.",
        candidates: [{
          name: "Lũy Bán Bích",
          aliases: ["luy ban bich"],
          lat: 10.783,
          lng: 106.635,
          kind: "road",
          points: [
            [10.7958, 106.6383],
            [10.783, 106.635],
            [10.7703, 106.6318],
          ],
        }, {
          name: "Âu Cơ",
          aliases: ["au co"],
          lat: 10.7958,
          lng: 106.6383,
          kind: "road",
          points: [[10.7958, 106.6383], [10.79, 106.64]],
        }, {
          name: "Hòa Bình",
          aliases: ["hoa binh"],
          lat: 10.7703,
          lng: 106.6318,
          kind: "road",
          points: [[10.7703, 106.6318], [10.775, 106.632]],
        }],
      });
      expect(result.provider).toBe("cloudflare");
      expect(result.incidents[0]).toEqual(expect.objectContaining({
        matchedLabel: "Lũy Bán Bích",
        locationPrecision: "segment",
      }));
      expect(result.incidents[0].confidence).toBeLessThanOrEqual(0.9);
      expect(result.incidents[0].lat).toBeCloseTo(10.7831, 2);
    } finally {
      delete process.env.RADIO_EXTRACT_FALLBACK;
      delete process.env.CLOUDFLARE_ACCOUNT_ID;
      delete process.env.CLOUDFLARE_API_TOKEN;
      delete process.env.CLOUDFLARE_MODEL;
    }
  });

  it("keeps same-label incidents at different points", async () => {
    const longRoadCandidates = [
      {
        name: "Road",
        aliases: ["road"],
        lat: 10.8,
        lng: 106.7,
        kind: "road",
        points: [
          [10.8, 106.7],
          [10.81, 106.7],
        ],
      },
      {
        name: "West",
        aliases: ["west"],
        lat: 10.8,
        lng: 106.7,
        kind: "junction",
      },
      {
        name: "East",
        aliases: ["east"],
        lat: 10.81,
        lng: 106.7,
        kind: "junction",
      },
    ];
    const raw = {
      isTrafficIncident: true,
      reason: "two accidents",
      incidents: [
        {
          type: "ACCIDENT",
          roadText: "Road",
          fromText: "West",
          locationText: "Road, West",
          evidenceQuote: "va chạm tại Road West",
          confidence: 0.95,
          cleared: false,
        },
        {
          type: "ACCIDENT",
          roadText: "Road",
          fromText: "East",
          locationText: "Road, East",
          evidenceQuote: "va chạm tại Road East",
          confidence: 0.95,
          cleared: false,
        },
      ],
    };
    const result = await resolveIncidents(
      raw,
      longRoadCandidates,
      "va chạm tại Road West và va chạm tại Road East",
    );
    expect(result.incidents).toHaveLength(2);
    expect(result.incidents[0].matchedLabel).toBe("Road");
    expect(result.incidents[1].matchedLabel).toBe("Road");
    expect(result.incidents[0].lat).not.toBe(result.incidents[1].lat);
  });

  it("does not retry a Gemini 429", async () => {
    const fetchMock = jest.mocked(global.fetch).mockResolvedValue({
      ok: false,
      status: 429,
    } as never);
    await expect(extractRadio({
      source,
      transcript: "Ngập nặng",
      candidates,
    })).rejects.toMatchObject({statusCode: 429});
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("rejects malformed Gemini JSON", async () => {
    jest.mocked(global.fetch).mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        candidates: [{
          content: {parts: [{text: "not json"}]},
        }],
      }),
    } as never);
    await expect(extractRadio({
      source,
      transcript: "Ngập nặng",
      candidates,
    })).rejects.toMatchObject({statusCode: 502});
  });

  it("fails when Gemini is not configured", async () => {
    delete process.env.GEMINI_API_KEY;
    await expect(extractRadio({
      source,
      transcript: "Ngập nặng",
      candidates,
    })).rejects.toMatchObject({statusCode: 503});
  });
});
