import {mergeEntries} from "../../../repository/routingActivityRepository";

jest.mock("../../../config/firebase", () => ({db: {}}));

const route = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  origin: {lat: 10.7626, lng: 106.6602},
  destination: {lat: 10.7758, lng: 106.7019},
  stops: [],
  width: 0.9,
  costing: "motor_scooter",
  cached: false,
  routeCount: 5,
  primary: {distanceMeters: 6177, durationSeconds: 548},
  ...overrides,
});

describe("routingActivityRepository.mergeEntries", () => {
  it("prepends fresh routes", () => {
    const items = [{
      ...route(),
      id: "old",
      signature: JSON.stringify({
        origin: {lat: 1, lng: 2},
        destination: {lat: 3, lng: 4},
        stops: [],
        width: null,
        costing: "auto",
      }),
      createdAt: "2026-12-13T10:00:00.000Z",
      lastSeenAt: "2026-12-13T10:00:00.000Z",
      hits: 1,
    }];
    const next = mergeEntries(items, route(), "2026-12-13T11:00:00.000Z");
    expect(next).toHaveLength(2);
    expect(next[0]).toMatchObject({
      cached: false,
      hits: 1,
      createdAt: "2026-12-13T11:00:00.000Z",
    });
    expect(next[1].id).toBe("old");
  });

  it("collapses a cached hit into the matching route", () => {
    const first = mergeEntries([], route(), "2026-12-13T10:00:00.000Z");
    const next = mergeEntries(
      first,
      route({cached: true}),
      "2026-12-13T10:05:00.000Z",
    );
    expect(next).toHaveLength(1);
    expect(next[0]).toMatchObject({
      cached: true,
      hits: 2,
      lastSeenAt: "2026-12-13T10:05:00.000Z",
    });
  });

  it("caps the route list", () => {
    let items: Record<string, unknown>[] = [];
    for (let i = 0; i < 35; i += 1) {
      items = mergeEntries(
        items,
        route({costing: `costing-${i}`}),
        `2026-12-13T10:00:${String(i).padStart(2, "0")}.000Z`,
      );
    }
    expect(items).toHaveLength(30);
  });
});
