jest.mock("../../../repository/flagRepository", () => ({
  findSince: jest.fn(),
}));

import * as flagRepository from "../../../repository/flagRepository";
import {
  avoidZones,
  buildHotspots,
  clearHotspotCache,
  routeHotspots,
} from "../../../service/hotspotService";

const findSince = jest.mocked(flagRepository.findSince);

const flag = (overrides: Record<string, unknown> = {}) => ({
  id: "flag",
  type: "CONGESTION",
  status: "2",
  geoHash: "w3gv2z9abcdef",
  lat: 10.801,
  lng: 106.646,
  voteCount: 0,
  createdAt: "2026-12-04T10:00:00.000Z",
  ...overrides,
}) as never;

beforeEach(() => {
  jest.clearAllMocks();
  clearHotspotCache();
});

describe("hotspotService", () => {
  it("groups flags by geohash cell", async () => {
    findSince.mockResolvedValue([
      flag({source: "RADIO"}),
      flag({source: null, status: "2"}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots).toHaveLength(1);
    expect(result.hotspots[0]).toEqual(expect.objectContaining({
      key: "cell:w3gv2z9",
      road: "Unknown cell",
      radio: 1,
      user: 1,
      total: 2,
    }));
  });

  it("counts locked flags and skips rejected or suggested flags", async () => {
    findSince.mockResolvedValue([
      flag({status: "3"}),
      flag({status: "4"}),
      flag({status: "5"}),
      flag({status: "1", voteCount: 10}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots).toHaveLength(1);
    expect(result.totals.counted).toBe(2);
  });

  it("splits separate geohash cells", async () => {
    findSince.mockResolvedValue([
      flag({geoHash: "w3gv2z9aaa"}),
      flag({geoHash: "w3gv2zaaa"}),
    ]);
    const result = await buildHotspots({days: 7});
    expect(result.hotspots).toHaveLength(2);
    expect(result.hotspots.map((item) => item.key).sort()).toEqual([
      "cell:w3gv2z9",
      "cell:w3gv2za",
    ]);
  });

  it("flags blackspots and bottlenecks", async () => {
    findSince.mockResolvedValue([
      flag({type: "ACCIDENT"}),
      flag({type: "ACCIDENT"}),
    ]);
    const blackspot = await buildHotspots({days: 7});
    expect(blackspot.hotspots[0].blackspot).toBe(true);
    expect(blackspot.hotspots[0].kind).toBe("blackspot");
    clearHotspotCache();
    findSince.mockResolvedValue([
      flag({type: "CONGESTION"}),
      flag({type: "CONGESTION"}),
      flag({type: "CONGESTION"}),
    ]);
    const bottleneck = await buildHotspots({days: 7});
    expect(bottleneck.hotspots[0].bottleneck).toBe(true);
    expect(bottleneck.hotspots[0].kind).toBe("bottleneck");
  });

  it("matches hotspots against a route and avoids zones", async () => {
    findSince.mockResolvedValue([
      flag({type: "ACCIDENT"}),
      flag({type: "ACCIDENT"}),
    ]);
    const geometry = {
      type: "LineString",
      coordinates: [[106.646, 10.801], [106.648, 10.801]],
    };
    const matches = await routeHotspots(geometry, {days: 7, minCount: 2});
    expect(matches).toHaveLength(1);
    expect(matches[0].kind).toBe("blackspot");
    const zones = await avoidZones(["cell:w3gv2z9"], {days: 7, minCount: 2});
    expect(zones).toHaveLength(1);
    expect(zones[0].key).toBe("cell:w3gv2z9");
  });
});
