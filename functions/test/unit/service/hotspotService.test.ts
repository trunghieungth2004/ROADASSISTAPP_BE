jest.mock("../../../repository/flagRepository", () => ({
  findSince: jest.fn(),
}));
jest.mock("../../../service/radio/segmentIndex", () => ({
  nearestSegmentAnywhere: jest.fn(),
}));

import * as flagRepository from "../../../repository/flagRepository";
import {nearestSegmentAnywhere} from "../../../service/radio/segmentIndex";
import {
  avoidZones,
  buildHotspots,
  clearHotspotCache,
  routeHotspots,
} from "../../../service/hotspotService";

const findSince = jest.mocked(flagRepository.findSince);
const nearest = jest.mocked(nearestSegmentAnywhere);

const segment = {
  segmentId: "cong-hoa#0",
  road: "Cộng Hòa",
  lat: 10.801,
  lng: 106.646,
  distance: 10,
};

const flag = (overrides: Record<string, unknown> = {}) => ({
  id: "flag",
  type: "CONGESTION",
  status: "2",
  geoHash: "w3gv2z9",
  lat: 10.801,
  lng: 106.646,
  voteCount: 0,
  createdAt: "2026-12-04T10:00:00.000Z",
  ...overrides,
}) as never;

beforeEach(() => {
  jest.clearAllMocks();
  nearest.mockReturnValue(segment);
  clearHotspotCache();
});

describe("hotspotService.buildHotspots", () => {
  it("combines radio and confirmed user flags on one segment", async () => {
    findSince.mockResolvedValue([
      flag({source: "RADIO"}),
      flag({source: null, status: "2"}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots).toHaveLength(1);
    expect(result.hotspots[0]).toEqual(expect.objectContaining({
      segmentId: "cong-hoa#0",
      road: "Cộng Hòa",
      radio: 1,
      user: 1,
      total: 2,
    }));
    expect(result.totals).toEqual(expect.objectContaining({
      radio: 1,
      user: 1,
    }));
  });

  it("counts locked flags", async () => {
    findSince.mockResolvedValue([
      flag({status: "3"}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots).toHaveLength(1);
    expect(result.hotspots[0].user).toBe(1);
  });

  it("skips suggested flags even with votes", async () => {
    findSince.mockResolvedValue([
      flag({status: "1", voteCount: 3}),
      flag({status: "1", voteCount: 10}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots).toHaveLength(0);
    expect(result.totals.counted).toBe(0);
  });

  it("counts expired flags for historical hotspots but skips rejected", async () => {
    findSince.mockResolvedValue([
      flag({status: "4"}),
      flag({status: "5"}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots).toHaveLength(1);
    expect(result.hotspots[0].statuses).toMatchObject({"4": 1});
    expect(result.totals.counted).toBe(1);
  });

  it("falls back to a geohash cell when no segment is near", async () => {
    nearest.mockReturnValue(null);
    findSince.mockResolvedValue([
      flag({geoHash: "w3gv2z9abcdef", lat: 10.9, lng: 106.9}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots).toHaveLength(1);
    expect(result.hotspots[0].key).toBe("cell:w3gv2z9");
    expect(result.hotspots[0].road).toBe("Unknown cell");
  });

  it("flags a blackspot from confirmed accidents", async () => {
    findSince.mockResolvedValue([
      flag({type: "ACCIDENT"}),
      flag({type: "ACCIDENT"}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots[0].blackspot).toBe(true);
    expect(result.hotspots[0].kind).toBe("blackspot");
    expect(result.hotspots[0].radiusMeters).toBe(100);
    expect(result.hotspots[0].confirmedAccidents).toBe(2);
  });

  it("does not count suggested accidents at all", async () => {
    findSince.mockResolvedValue([
      flag({type: "ACCIDENT", status: "1", voteCount: 3}),
      flag({type: "ACCIDENT", status: "1", voteCount: 3}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots).toHaveLength(0);
  });

  it("flags a bottleneck from confirmed congested peak hours", async () => {
    findSince.mockResolvedValue([
      flag({type: "CONGESTION"}),
      flag({type: "CONGESTION"}),
      flag({type: "CONGESTION"}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots[0].bottleneck).toBe(true);
    expect(result.hotspots[0].kind).toBe("bottleneck");
    expect(result.hotspots[0].radiusMeters).toBe(120);
    expect(result.hotspots[0].peakShare).toBe(1);
    expect(result.hotspots[0].confirmedCongestion).toBe(3);
  });

  it("applies the minimum count filter", async () => {
    findSince.mockResolvedValue([flag()]);
    const result = await buildHotspots({days: 7, minCount: 2});
    expect(result.hotspots).toHaveLength(0);
  });

  it("matches hotspots to a route with distance along the route", async () => {
    findSince.mockResolvedValue([
      flag({type: "ACCIDENT"}),
      flag({type: "ACCIDENT"}),
    ]);
    const geometry = {
      type: "LineString",
      coordinates: [
        [106.646, 10.801],
        [106.648, 10.801],
      ],
    };
    const result = await routeHotspots(geometry, {days: 7, minCount: 2});
    expect(result).toHaveLength(1);
    expect(result[0]).toMatchObject({
      key: "seg:cong-hoa#0",
      kind: "blackspot",
      confirmedAccidents: 2,
    });
    expect(result[0].distanceMeters).toBeGreaterThanOrEqual(0);
  });

  it("returns selected avoid zones by key", async () => {
    findSince.mockResolvedValue([
      flag({type: "ACCIDENT"}),
      flag({type: "ACCIDENT"}),
    ]);
    const zones = await avoidZones(["seg:cong-hoa#0"], {
      days: 7,
      minCount: 2,
    });
    expect(zones).toHaveLength(1);
    expect(zones[0].radiusMeters).toBe(100);
  });
});
