import {haversineMeters} from "../../../utils/geo";
import {
  circleToRing,
  clearTilesStatusCache,
  costingForMode,
  costingForVehicle,
  decodePolyline6,
  dedupeRoutes,
  isCarVehicle,
  postRoute,
  postRoutes,
  ServiceError,
  tilesLastModified,
} from "../../../utils/valhalla";
import {encodePolyline} from "../../utils/valhalla";

const SHAPE_A = "ou{oSou_mjEomMote@oiJwwi@";
const COORDS_A: Array<[number, number]> = [
  [106.6602, 10.7626],
  [106.68, 10.77],
  [106.7019, 10.7758],
];
const SHAPE_B = "_svoS_i_mjE_ry@_ry@~oR_pR";

const tripBody = (
  shapes: string[],
  length = 2.45,
  time = 512,
  maneuvers: unknown[][] = [],
): Record<string, unknown> => ({
  trip: {
    legs: shapes.map((shape, i) => ({
      shape,
      ...(maneuvers[i] === undefined ? {} : {maneuvers: maneuvers[i]}),
    })),
    summary: {length, time},
  },
});

const okResponse = (body: unknown): Response =>
  ({
    ok: true,
    status: 200,
    json: async () => body,
  }) as unknown as Response;

describe("decodePolyline6", () => {
  it("decodes an empty string to no coordinates", () => {
    expect(decodePolyline6("")).toEqual([]);
  });

  it("decodes a multi-point shape", () => {
    const coords = decodePolyline6(SHAPE_A);
    expect(coords).toHaveLength(COORDS_A.length);
    for (let i = 0; i < COORDS_A.length; i++) {
      expect(coords[i][0]).toBeCloseTo(COORDS_A[i][0], 6);
      expect(coords[i][1]).toBeCloseTo(COORDS_A[i][1], 6);
    }
  });

  it("decodes delta-encoded segments", () => {
    const coords = decodePolyline6(SHAPE_B);
    expect(coords).toHaveLength(3);
    expect(coords[0][0]).toBeCloseTo(106.66, 6);
    expect(coords[2][1]).toBeCloseTo(10.78, 6);
  });
});

describe("circleToRing", () => {
  it("returns a closed ring with steps + 1 points", () => {
    const ring = circleToRing(10.77, 106.68, 200);
    expect(ring).toHaveLength(33);
    expect(ring[0]).toEqual(ring[ring.length - 1]);
  });

  it("approximates the requested radius", () => {
    const ring = circleToRing(10.77, 106.68, 200);
    for (const [lng, lat] of ring) {
      expect(haversineMeters(10.77, 106.68, lat, lng)).toBeCloseTo(200, -1);
    }
  });

  it("returns no ring for invalid input", () => {
    expect(circleToRing(NaN, 106.68, 200)).toEqual([]);
    expect(circleToRing(10.77, 106.68, 0)).toEqual([]);
    expect(circleToRing(10.77, 106.68, -5)).toEqual([]);
  });
});

describe("postRoute", () => {
  beforeEach(() => {
    jest.restoreAllMocks();
  });

  it("normalizes a single-leg trip", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(okResponse(tripBody([SHAPE_A], 2.45, 512)));
    const res = await postRoute([
      {lat: 10.7626, lng: 106.6602},
      {lat: 10.7758, lng: 106.7019},
    ]);
    expect(res.geometry.type).toBe("LineString");
    expect(res.geometry.coordinates).toHaveLength(3);
    expect(res.geometry.coordinates[0][0]).toBeCloseTo(106.6602, 6);
    expect(res.distanceMeters).toBeCloseTo(2450, 6);
    expect(res.durationSeconds).toBe(512);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [url, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/route");
    const sent = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(sent.costing).toBe("motor_scooter");
    expect(sent.locations).toEqual([
      {lat: 10.7626, lon: 106.6602},
      {lat: 10.7758, lon: 106.7019},
    ]);
    expect(sent.exclude_polygons).toBeUndefined();
  });

  it("merges legs without duplicating the junction", async () => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(
        okResponse(tripBody([SHAPE_A, "onupSwcqojEoeGgjb@"], 4.9, 900)),
      );
    const res = await postRoute([
      {lat: 10.7626, lng: 106.6602},
      {lat: 10.77, lng: 106.68},
      {lat: 10.7758, lng: 106.7019},
    ]);
    expect(res.geometry.coordinates).toHaveLength(4);
    expect(res.geometry.coordinates[3][0]).toBeCloseTo(106.72, 6);
    expect(res.distanceMeters).toBeCloseTo(4900, 6);
  });

  it("sends exclusion rings when provided", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(okResponse(tripBody([SHAPE_A])));
    const ring = circleToRing(10.77, 106.68, 200);
    await postRoute([{lat: 10.7626, lng: 106.6602}], [ring]);
    const [, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    const sent = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(sent.exclude_polygons).toEqual([ring]);
  });

  it("sends toll avoidance costing options for cars", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(okResponse(tripBody([SHAPE_A])));
    await postRoute(
      [{lat: 10.7626, lng: 106.6602}],
      [],
      "auto",
      {avoidTolls: true},
    );
    const [, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    const sent = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(sent.costing_options).toEqual({
      auto: {use_tolls: 0, toll_booth_penalty: 1800},
    });
  });

  it("throws 404 when no path exists", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({
        error_code: 442,
        error: "No path could be found for input",
      }),
    } as unknown as Response);
    await expect(
      postRoute([{lat: 10.7626, lng: 106.6602}]),
    ).rejects.toMatchObject({statusCode: 404});
  });

  it("maps engine 400 limits to a client error", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({
        error_code: 120,
        error: "Exceeded max_exclude_polygons_length",
      }),
    } as unknown as Response);
    const err = await postRoute([{lat: 10.7626, lng: 106.6602}]).catch(
      (e: unknown) => e,
    );
    expect(err).toBeInstanceOf(ServiceError);
    expect(err).toMatchObject({statusCode: 400});
    expect((err as Error).message).toContain("max_exclude_polygons_length");
  });

  it("throws 500 with the engine status otherwise", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 503,
      json: async () => ({}),
    } as unknown as Response);
    const err = await postRoute([{lat: 10.7626, lng: 106.6602}]).catch(
      (e: unknown) => e,
    );
    expect(err).toBeInstanceOf(ServiceError);
    expect(err).toMatchObject({statusCode: 500});
  });

  it("throws 404 when the trip has no legs", async () => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(okResponse({trip: {legs: []}}));
    await expect(
      postRoute([{lat: 10.7626, lng: 106.6602}]),
    ).rejects.toMatchObject({statusCode: 404});
  });

  it("throws 404 when the shape collapses to a single point", async () => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(
        okResponse(tripBody([encodePolyline([[106.66, 10.76]])])),
      );
    await expect(
      postRoute([
        {lat: 10.76, lng: 106.66},
        {lat: 10.76, lng: 106.66},
      ]),
    ).rejects.toMatchObject({
      statusCode: 404,
      message: "No route found",
    });
  });

  it("throws 404 when the shape repeats the same point", async () => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(
        okResponse(
          tripBody([
            encodePolyline([
              [106.66, 10.76],
              [106.66, 10.76],
            ]),
          ]),
        ),
      );
    await expect(
      postRoute([{lat: 10.76, lng: 106.66}]),
    ).rejects.toMatchObject({statusCode: 404});
  });

  it("retries once when the connection drops", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockRejectedValueOnce(new TypeError("fetch failed"))
      .mockResolvedValueOnce(okResponse(tripBody([SHAPE_A])));
    const res = await postRoute([{lat: 10.7626, lng: 106.6602}]);
    expect(res.geometry.coordinates).toHaveLength(3);
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  it("throws 500 when the engine stays unreachable", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockRejectedValue(new TypeError("down"));
    await expect(
      postRoute([{lat: 10.7626, lng: 106.6602}]),
    ).rejects.toMatchObject({
      statusCode: 500,
      message: "Routing service unreachable",
    });
    expect(fetchSpy).toHaveBeenCalledTimes(3);
  });
});

describe("postRoutes", () => {
  beforeEach(() => {
    jest.restoreAllMocks();
  });

  it("requests and parses up to 3 routes for two locations", async () => {
    const fetchSpy = jest.spyOn(global, "fetch").mockResolvedValue(
      okResponse({
        ...tripBody([SHAPE_A], 2.45, 512),
        alternates: [
          {trip: tripBody([SHAPE_B], 2.6, 560).trip},
          {trip: tripBody([SHAPE_A, SHAPE_B], 2.8, 610).trip},
        ],
      }),
    );
    const res = await postRoutes(
      [
        {lat: 10.7626, lng: 106.6602},
        {lat: 10.7758, lng: 106.7019},
      ],
      [],
      3,
    );
    expect(res).toHaveLength(3);
    expect(res[0].distanceMeters).toBeCloseTo(2450, 6);
    expect(res[1].distanceMeters).toBeCloseTo(2600, 6);
    expect(res[2].durationSeconds).toBe(610);
    const [, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    const sent = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(sent.alternates).toBe(2);
  });

  it("sends the configured bearer token", async () => {
    process.env.VALHALLA_AUTH_TOKEN = "test-routing-token";
    const fetchSpy = jest.spyOn(global, "fetch").mockResolvedValue(
      okResponse(tripBody([SHAPE_A])),
    );
    try {
      await postRoutes(
        [
          {lat: 10.7626, lng: 106.6602},
          {lat: 10.7758, lng: 106.7019},
        ],
        [],
        1,
      );
      const [, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
      expect(init.headers).toEqual(expect.objectContaining({
        Authorization: "Bearer test-routing-token",
      }));
    } finally {
      delete process.env.VALHALLA_AUTH_TOKEN;
    }
  });

  it("omits alternates for multi-point requests", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(okResponse(tripBody([SHAPE_A])));
    const res = await postRoutes(
      [
        {lat: 10.7626, lng: 106.6602},
        {lat: 10.77, lng: 106.68},
        {lat: 10.7758, lng: 106.7019},
      ],
      [],
      3,
    );
    expect(res).toHaveLength(1);
    const [, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    const sent = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(sent.alternates).toBeUndefined();
  });

  it("skips alternates without a usable shape", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(
      okResponse({
        ...tripBody([SHAPE_A], 2.45, 512),
        alternates: [{trip: {legs: [], summary: {length: 1, time: 1}}}],
      }),
    );
    const res = await postRoutes(
      [
        {lat: 10.7626, lng: 106.6602},
        {lat: 10.7758, lng: 106.7019},
      ],
      [],
      3,
    );
    expect(res).toHaveLength(1);
  });

  it("defaults to the scooter costing", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(okResponse(tripBody([SHAPE_A])));
    await postRoutes(
      [
        {lat: 10.7626, lng: 106.6602},
        {lat: 10.7758, lng: 106.7019},
      ],
      [],
      1,
    );
    const [, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    const sent = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(sent.costing).toBe("motor_scooter");
  });

  it("sends the auto costing when requested", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(okResponse(tripBody([SHAPE_A])));
    await postRoutes(
      [
        {lat: 10.7626, lng: 106.6602},
        {lat: 10.7758, lng: 106.7019},
      ],
      [],
      1,
      "auto",
    );
    const [, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    const sent = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(sent.costing).toBe("auto");
  });

  it("rejects auto routes beyond the configured distance", async () => {
    process.env.VALHALLA_AUTO_MAX_DISTANCE = "1000";
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(okResponse(tripBody([SHAPE_A])));
    await expect(
      postRoutes(
        [
          {lat: 10.7626, lng: 106.6602},
          {lat: 10.7758, lng: 106.7019},
        ],
        [],
        1,
        "auto",
      ),
    ).rejects.toMatchObject({statusCode: 400});
    expect(fetchSpy).not.toHaveBeenCalled();
    delete process.env.VALHALLA_AUTO_MAX_DISTANCE;
  });

  it("maps vehicle types to costings", () => {
    expect(costingForVehicle("CAR")).toBe("auto");
    expect(costingForVehicle("VAN")).toBe("auto");
    expect(costingForVehicle("TRUCK")).toBe("auto");
    expect(costingForVehicle("SCOOTER")).toBe("motor_scooter");
    expect(costingForVehicle(undefined)).toBe("motor_scooter");
    expect(isCarVehicle("CAR")).toBe(true);
    expect(isCarVehicle("CUB")).toBe(false);
  });

  it("prefers the foot mode over the vehicle type", () => {
    expect(costingForMode("foot", "SCOOTER")).toBe("pedestrian");
    expect(costingForMode("foot", "CAR")).toBe("pedestrian");
    expect(costingForMode("foot", undefined)).toBe("pedestrian");
    expect(costingForMode(undefined, "CAR")).toBe("auto");
    expect(costingForMode("scooter", "CAR")).toBe("auto");
    expect(costingForMode(undefined, undefined)).toBe("motor_scooter");
  });

  it("drops alternates with geometry identical to the primary", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(
      okResponse({
        ...tripBody([SHAPE_A], 2.45, 512),
        alternates: [
          {trip: tripBody([SHAPE_A], 2.5, 520).trip},
          {trip: tripBody([SHAPE_B], 2.6, 560).trip},
        ],
      }),
    );
    const res = await postRoutes(
      [
        {lat: 10.7626, lng: 106.6602},
        {lat: 10.7758, lng: 106.7019},
      ],
      [],
      3,
    );
    expect(res).toHaveLength(2);
    expect(res[0].distanceMeters).toBeCloseTo(2450, 6);
    expect(res[1].distanceMeters).toBeCloseTo(2600, 6);
  });
});

describe("dedupeRoutes", () => {
  const line = (coords: Array<[number, number]>) => ({
    geometry: {type: "LineString" as const, coordinates: coords},
    distanceMeters: 100,
    durationSeconds: 50,
  });

  it("keeps the first of identical routes and preserves order", () => {
    const a = line(COORDS_A);
    const b = line([
      [106.66, 10.7626],
      [106.68, 10.77],
    ]);
    const dup = line(COORDS_A.map(([lng, lat]) => [lng, lat] as [
      number,
      number,
    ]));
    expect(dedupeRoutes([a, b, dup])).toEqual([a, b]);
  });

  it("keeps routes with unparseable geometry", () => {
    const weird = [{geometry: null, distanceMeters: 1, durationSeconds: 1}];
    expect(dedupeRoutes(weird)).toEqual(weird);
  });
});

describe("route steps", () => {
  beforeEach(() => {
    jest.restoreAllMocks();
  });

  it("extracts maneuver kinds, streets and positions", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(
      okResponse(
        tripBody([SHAPE_A], 2.45, 512, [
          [
            {
              type: 10,
              street_names: ["Le Loi"],
              begin_shape_index: 1,
              length: 1.2,
              time: 300,
            },
            {
              type: 4,
              street_names: [],
              begin_shape_index: 2,
              length: 0,
              time: 0,
            },
            {type: "left"},
            {type: 8},
          ],
        ]),
      ),
    );
    const res = await postRoute([
      {lat: 10.7626, lng: 106.6602},
      {lat: 10.7758, lng: 106.7019},
    ]);
    expect(res.steps).toEqual([
      {
        at: [106.68, 10.77],
        kind: "turn-right",
        street: "Le Loi",
        distMeters: 1200,
        durationSec: 300,
      },
      {
        at: [106.7019, 10.7758],
        kind: "destination",
        distMeters: 0,
        durationSec: 0,
      },
    ]);
  });

  it("maps second-leg maneuvers across the merged junction", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(
      okResponse(
        tripBody([SHAPE_A, "onupSwcqojEoeGgjb@"], 4.9, 900, [
          [],
          [
            {
              type: 15,
              street_names: ["Nguyen Hue"],
              begin_shape_index: 0,
              length: 0.5,
              time: 60,
            },
          ],
        ]),
      ),
    );
    const res = await postRoute([
      {lat: 10.7626, lng: 106.6602},
      {lat: 10.77, lng: 106.68},
      {lat: 10.7758, lng: 106.7019},
    ]);
    expect(res.geometry.coordinates).toHaveLength(4);
    expect(res.steps).toEqual([
      {
        at: [106.7019, 10.7758],
        kind: "turn-left",
        street: "Nguyen Hue",
        distMeters: 500,
        durationSec: 60,
      },
    ]);
  });

  it("returns no steps when the trip has none", async () => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(okResponse(tripBody([SHAPE_A], 2.45, 512)));
    const res = await postRoute([
      {lat: 10.7626, lng: 106.6602},
      {lat: 10.7758, lng: 106.7019},
    ]);
    expect(res.steps).toEqual([]);
  });
});


describe("tilesLastModified", () => {
  beforeEach(() => {
    clearTilesStatusCache();
    jest.restoreAllMocks();
  });

  afterEach(() => {
    clearTilesStatusCache();
    jest.restoreAllMocks();
  });

  it("reads tileset_last_modified from status", async () => {
    const fetchSpy = jest.spyOn(global, "fetch").mockResolvedValue(
      okResponse({version: "3.9.3", tileset_last_modified: 1797712320}),
    );
    expect(await tilesLastModified()).toBe(1797712320);
    const [url, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/status");
    expect(init.method).toBeUndefined();
  });

  it("caches the status value within the ttl", async () => {
    const fetchSpy = jest.spyOn(global, "fetch").mockResolvedValue(
      okResponse({tileset_last_modified: 1797712320}),
    );
    expect(await tilesLastModified()).toBe(1797712320);
    expect(await tilesLastModified()).toBe(1797712320);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    clearTilesStatusCache();
    await tilesLastModified();
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  it("returns null for missing or invalid status fields", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(
      okResponse({tileset_last_modified: "soon"}),
    );
    expect(await tilesLastModified()).toBeNull();
    clearTilesStatusCache();
    jest.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 502,
      json: async () => ({}),
    } as unknown as Response);
    expect(await tilesLastModified()).toBeNull();
    clearTilesStatusCache();
    jest.spyOn(global, "fetch").mockRejectedValue(new Error("down"));
    expect(await tilesLastModified()).toBeNull();
  });
});
