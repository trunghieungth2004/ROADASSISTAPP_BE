import * as flagRepository from "../../../repository/flagRepository";
import * as taskQueueService from "../../../service/taskQueueService";
import {publishRadio} from "../../../service/radio/radioService";

jest.mock("../../../repository/flagRepository");
jest.mock("../../../service/taskQueueService", () => ({
  enqueueHazardPush: jest.fn(async () => ({enqueued: true})),
}));

const source = {
  station: "VOH3 FM 95.6 - Giao thông đô thị",
  frequency: "FM 95.6 MHz",
  heardAt: "2026-11-25T02:00:00.000Z",
  segment: "segment.mp3",
};

const incident = {
  type: "FLOOD",
  lat: 10.7997,
  lng: 106.7218,
  confidence: 0.94,
  quote: "Ngập nặng ở Cầu Sài Gòn",
  matchedLabel: "Cầu Sài Gòn",
  kind: "bridge",
  locationPrecision: "segment",
  entityId: "bridge:fixture",
  componentId: "bridge:fixture:c0",
  trafficRelevant: true,
  resolverVersion: 2,
};

beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(flagRepository.findActiveNear).mockResolvedValue([]);
  jest.mocked(flagRepository.countRadioSince).mockResolvedValue(0);
  jest.mocked(flagRepository.findIngest).mockResolvedValue(null);
  jest.mocked(flagRepository.create).mockResolvedValue({
    id: "f1",
    type: "FLOOD",
    lat: incident.lat,
    lng: incident.lng,
    status: "2",
    createdAt: new Date().toISOString(),
  } as never);
  jest.mocked(flagRepository.mergeRadioMention).mockResolvedValue({
    id: "old",
    type: "FLOOD",
    lat: incident.lat,
    lng: incident.lng,
    status: "2",
    createdAt: new Date().toISOString(),
  } as never);
  delete process.env.RADIO_MAX_PER_HOUR;
  delete process.env.RADIO_MAX_CONGESTION_PER_HOUR;
  delete process.env.RADIO_MIN_CONFIDENCE;
});

describe("radioService.publishRadio", () => {
  it("creates a confirmed radio flag and enqueues a hazard push", async () => {
    const result = await publishRadio({
      source,
      transcript: incident.quote,
      incidents: [incident],
    });
    expect(result).toEqual({
      published: 1,
      duplicates: 0,
      cleared: 0,
      skipped: 0,
      touched: 0,
      quarantined: 0,
    });
    expect(flagRepository.create).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "FLOOD",
        status: "2",
        source: "RADIO",
        sourceDetail: expect.objectContaining({
          station: source.station,
          segment: source.segment,
        }),
        confidence: 0.94,
        reporterUid: "system-radio",
        mentionCount: 1,
      }),
    );
    expect(taskQueueService.enqueueHazardPush).toHaveBeenCalledWith(
      "f1",
      "FLOOD",
      "2",
      expect.objectContaining({radiusMeters: 200}),
    );
  });

  it("skips incidents outside HCMC or below confidence", async () => {
    const result = await publishRadio({
      source,
      incidents: [
        {...incident, lat: 21.0278, lng: 105.8342},
        {...incident, confidence: 0.5},
      ],
    });
    expect(result.published).toBe(0);
    expect(result.skipped).toBe(2);
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("skips an external-region quote inside HCMC coordinates", async () => {
    const result = await publishRadio({
      source,
      incidents: [{
        ...incident,
        quote: "Kẹt xe trên cầu Thăng Long hướng về sân bay Nội Bài",
        matchedLabel: "Thăng Long",
        kind: "road",
        lat: 10.8041079,
        lng: 106.6610209,
      }],
    });
    expect(result.published).toBe(0);
    expect(result.skipped).toBe(1);
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("skips generic and directional labels on publish", async () => {
    const result = await publishRadio({
      source,
      incidents: [{
        ...incident,
        quote: "Kẹt xe trên đường Phạm Văn Đồng",
        matchedLabel: "Đường Quản Lý",
        kind: "road",
        lat: 10.87023,
        lng: 106.777917,
      }, {
        ...incident,
        quote: "Xe đông trên đường trần văn dầu hướng đi tây ninh",
        matchedLabel: "Đi Tây Ninh",
        kind: "bridge",
        lat: 10.7164773,
        lng: 106.598959,
      }],
    });
    expect(result.published).toBe(0);
    expect(result.skipped).toBe(2);
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("merges a duplicate instead of creating another flag", async () => {
    jest.mocked(flagRepository.findActiveNear).mockResolvedValue([
      {
        id: "old",
        type: "FLOOD",
        status: "2",
        lat: incident.lat,
        lng: incident.lng,
        createdAt: new Date().toISOString(),
        mentionCount: 1,
        confidence: 0.9,
        sourceDetail: {
          station: "VOH3",
          matchedLabel: "Cầu Sài Gòn",
          mentions: [],
        },
      } as never,
    ]);
    const result = await publishRadio({
      source,
      incidents: [incident],
    });
    expect(result.duplicates).toBe(1);
    expect(flagRepository.mergeRadioMention).toHaveBeenCalledWith(
      "old",
      expect.objectContaining({
        ttlMs: 6 * 60 * 60 * 1000,
        type: "FLOOD",
      }),
    );
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("merges radio evidence into a user suggested hazard and promotes it", async () => {
    jest.mocked(flagRepository.findActiveNear).mockResolvedValue([
      {
        id: "user-flag",
        type: "FLOOD",
        status: "1",
        lat: incident.lat,
        lng: incident.lng,
        createdAt: new Date().toISOString(),
        mentionCount: 0,
        sourceDetail: {mentions: []},
      } as never,
    ]);
    const result = await publishRadio({
      source,
      incidents: [incident],
    });
    expect(result.duplicates).toBe(1);
    expect(flagRepository.mergeRadioMention).toHaveBeenCalledWith(
      "user-flag",
      expect.objectContaining({
        type: "FLOOD",
        status: "2",
      }),
    );
    expect(flagRepository.create).not.toHaveBeenCalled();
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });

  it("does not change a locked user flag", async () => {
    jest.mocked(flagRepository.findActiveNear).mockResolvedValue([
      {
        id: "locked-flag",
        type: "FLOOD",
        status: "3",
        lat: incident.lat,
        lng: incident.lng,
        createdAt: new Date().toISOString(),
        mentionCount: 0,
        sourceDetail: {mentions: []},
      } as never,
    ]);
    await publishRadio({
      source,
      incidents: [incident],
    });
    const [, payload] = jest.mocked(
      flagRepository.mergeRadioMention,
    ).mock.calls[0];
    expect(payload.status).toBeUndefined();
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("requests admin clear for a user flag instead of expiring it", async () => {
    jest.mocked(flagRepository.findActiveNear).mockResolvedValue([
      {
        id: "user-flag",
        type: "FLOOD",
        status: "2",
        lat: incident.lat,
        lng: incident.lng,
        createdAt: new Date().toISOString(),
        radiusMeters: 200,
        sourceDetail: {mentions: []},
      } as never,
    ]);
    const result = await publishRadio({
      source,
      incidents: [{...incident, cleared: true}],
    });
    expect(result.cleared).toBe(0);
    expect(result.skipped).toBe(1);
    expect(flagRepository.requestRadioClear).toHaveBeenCalledWith(
      "user-flag",
      source.station,
      5 * 60 * 1000,
    );
    expect(flagRepository.updateStatus).not.toHaveBeenCalled();
  });

  it("expires matching radio flags when the report is cleared", async () => {
    jest.mocked(flagRepository.findActiveNear).mockResolvedValue([
      {
        id: "old",
        type: "FLOOD",
        status: "2",
        lat: incident.lat,
        lng: incident.lng,
        createdAt: new Date().toISOString(),
        radiusMeters: 200,
        source: "RADIO",
        sourceDetail: {
          station: "VOH3",
          mentions: [],
        },
      } as never,
    ]);
    const result = await publishRadio({
      source,
      incidents: [{...incident, cleared: true}],
    });
    expect(result.cleared).toBe(1);
    expect(flagRepository.updateStatus).toHaveBeenCalledWith("old", "4");
    expect(taskQueueService.enqueueHazardPush).toHaveBeenCalledWith(
      "old",
      "FLOOD",
      "REMOVED",
      expect.objectContaining({removed: true}),
    );
  });

  it("rate-limits new radio flags per hour", async () => {
    process.env.RADIO_MAX_PER_HOUR = "1";
    jest.mocked(flagRepository.countRadioSince)
      .mockResolvedValueOnce(1)
      .mockResolvedValueOnce(0);
    const result = await publishRadio({
      source,
      incidents: [incident],
    });
    expect(result.skipped).toBe(1);
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("creates a congestion flag with severity radius", async () => {
    jest.mocked(flagRepository.create).mockResolvedValue({
      id: "c1",
      type: "CONGESTION",
      lat: 10.7997,
      lng: 106.7218,
      status: "2",
      createdAt: new Date().toISOString(),
    } as never);
    const result = await publishRadio({
      source,
      incidents: [{
        ...incident,
        type: "CONGESTION",
        severity: "HIGH",
        quote: "Kẹt xe kéo dài ở Cầu Sài Gòn",
      }],
    });
    expect(result.published).toBe(1);
    expect(flagRepository.create).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "CONGESTION",
        severity: "HIGH",
        radiusMeters: 250,
      }),
    );
  });

  it("links congestion to a nearby hazard without a second push", async () => {
    jest.mocked(flagRepository.findActiveNear).mockResolvedValue([
      {
        id: "accident",
        type: "ACCIDENT",
        status: "2",
        lat: incident.lat,
        lng: incident.lng,
        createdAt: new Date().toISOString(),
        mentionCount: 1,
        confidence: 0.9,
        sourceDetail: {station: "VOH3", mentions: []},
      } as never,
    ]);
    const result = await publishRadio({
      source,
      incidents: [{
        ...incident,
        type: "CONGESTION",
        severity: "MEDIUM",
        quote: "Ùn tắc ở Cầu Sài Gòn",
      }],
    });
    expect(result.duplicates).toBe(1);
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
    expect(flagRepository.mergeRadioMention).toHaveBeenCalledWith(
      "accident",
      expect.objectContaining({type: "ACCIDENT"}),
    );
  });

  it("touches an existing flag for a reminder without creating or pushing", async () => {
    jest.mocked(flagRepository.findActiveNear).mockResolvedValue([
      {
        id: "old",
        type: "FLOOD",
        status: "2",
        lat: incident.lat,
        lng: incident.lng,
        createdAt: new Date().toISOString(),
        mentionCount: 1,
        confidence: 0.9,
        sourceDetail: {station: "VOH3", mentions: []},
      } as never,
    ]);
    const result = await publishRadio({
      source,
      incidents: [incident],
      repeat: true,
    });
    expect(result).toEqual(expect.objectContaining({
      published: 0,
      touched: 1,
    }));
    expect(flagRepository.mergeRadioMention).toHaveBeenCalled();
    expect(flagRepository.create).not.toHaveBeenCalled();
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });

  it("drops a reminder when no active flag matches", async () => {
    const result = await publishRadio({
      source,
      incidents: [incident],
      repeat: true,
    });
    expect(result.touched).toBe(0);
    expect(result.skipped).toBe(1);
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("skips a ward kind and a generic label", async () => {
    const result = await publishRadio({
      source,
      incidents: [
        {...incident, kind: "ward"},
        {...incident, matchedLabel: "Phường Bến Thành", kind: "road"},
        {...incident, matchedLabel: "vòng xoay", kind: "junction"},
      ],
    });
    expect(result.published).toBe(0);
    expect(result.skipped).toBe(3);
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("accepts locationPrecision on a publish payload", async () => {
    const result = await publishRadio({
      source,
      incidents: [{...incident, locationPrecision: "intersection"}],
    });
    expect(result.published).toBe(1);
    expect(flagRepository.create).toHaveBeenCalledWith(
      expect.objectContaining({
        sourceDetail: expect.objectContaining({
          locationPrecision: "intersection",
        }),
      }),
    );
  });

  it("quarantines an incident with missing structural metadata", async () => {
    const result = await publishRadio({
      source,
      incidents: [{
        ...incident,
        componentId: null,
      }],
    });
    expect(result.published).toBe(0);
    expect(result.skipped).toBe(1);
    expect(result.quarantined).toBe(1);
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("uses entity identity rather than label strings for dedupe", async () => {
    jest.mocked(flagRepository.findActiveNear).mockResolvedValue([
      {
        id: "old",
        type: "FLOOD",
        status: "2",
        lat: incident.lat,
        lng: incident.lng,
        createdAt: new Date().toISOString(),
        mentionCount: 1,
        confidence: 0.9,
        sourceDetail: {
          station: "VOH3",
          matchedLabel: "Tên cũ",
          entityId: "bridge:fixture",
          componentId: "bridge:fixture:c0",
          mentions: [],
        },
      } as never,
    ]);
    const merged = await publishRadio({
      source,
      incidents: [incident],
    });
    expect(merged.duplicates).toBe(1);
    expect(flagRepository.mergeRadioMention).toHaveBeenCalled();

    jest.clearAllMocks();
    jest.mocked(flagRepository.findActiveNear).mockResolvedValue([
      {
        id: "other-road",
        type: "FLOOD",
        status: "2",
        lat: incident.lat,
        lng: incident.lng,
        createdAt: new Date().toISOString(),
        mentionCount: 1,
        confidence: 0.9,
        sourceDetail: {
          station: "VOH3",
          matchedLabel: incident.matchedLabel,
          entityId: "bridge:other",
          componentId: "bridge:other:c0",
          mentions: [],
        },
      } as never,
    ]);
    jest.mocked(flagRepository.findIngest).mockResolvedValue(null);
    jest.mocked(flagRepository.countRadioSince).mockResolvedValue(0);
    jest.mocked(flagRepository.create).mockResolvedValue({
      id: "f2",
      type: "FLOOD",
      lat: incident.lat,
      lng: incident.lng,
      status: "2",
      createdAt: new Date().toISOString(),
    } as never);
    const created = await publishRadio({
      source,
      incidents: [incident],
    });
    expect(created.published).toBe(1);
    expect(flagRepository.create).toHaveBeenCalled();
  });

  it("is idempotent for the same source segment", async () => {
    jest.mocked(flagRepository.findIngest).mockResolvedValue("f1");
    const result = await publishRadio({
      source,
      incidents: [incident],
    });
    expect(result.duplicates).toBe(1);
    expect(flagRepository.create).not.toHaveBeenCalled();
  });
});
