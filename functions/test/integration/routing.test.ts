import request from "supertest";
import {buildIntegrationApp} from "../utils/app";
import {
  cleanAll,
  seedUser,
  seedFlag,
  db,
  PREFIX,
  BASE_LAT,
  BASE_LNG,
} from "../utils/seed";
import {valhallaRoute} from "../utils/valhalla";
import {clearTilesStatusCache} from "../../utils/valhalla";

const app = buildIntegrationApp();
const bearer = (uid: string) => `Bearer ${uid}`;

const USER = `${PREFIX}-user-1`;
const USER2 = `${PREFIX}-user-2`;

const geometry = {
  type: "LineString",
  coordinates: [
    [106.66, 10.76],
    [106.7, 10.78],
  ],
};

beforeAll(async () => {
  await cleanAll();
  await seedUser(USER, "2");
  await seedUser(USER2, "2");
});

afterAll(async () => {
  await cleanAll();
  jest.restoreAllMocks();
});

describe("routing endpoints", () => {
  const body = {
    originLat: BASE_LAT,
    originLng: BASE_LNG,
    destLat: 10.7758,
    destLng: 106.7019,
  };

  beforeEach(() => {
    jest.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      json: async () => valhallaRoute(geometry, 2450, 512),
    } as unknown as Response);
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("POST /routes misses then serves from cache", async () => {
    const miss = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send(body);
    expect(miss.status).toBe(200);
    expect(miss.body.data).toMatchObject({cached: false});
    expect(miss.body.data.routes[0]).toMatchObject({
      source: "valhalla",
      distanceMeters: 2450,
    });
    const hit = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send(body);
    expect(hit.status).toBe(200);
    expect(hit.body.data).toMatchObject({cached: true});
    expect(hit.body.data.routes[0]).toMatchObject({
      source: "cache",
      distanceMeters: 2450,
      durationSeconds: 512,
    });
    expect(hit.body.data.routes[0].geometry).toEqual(geometry);
  });

  it("POST /routes invalidates cached routes after a tile update", async () => {
    clearTilesStatusCache();
    const cachedBody = {...body, destLat: 10.781};
    let routeCalls = 0;
    let tileTimestamp = Math.floor(Date.now() / 1000) - 60;
    jest.mocked(global.fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/status")) {
        return {
          ok: true,
          json: async () => ({tileset_last_modified: tileTimestamp}),
        } as unknown as Response;
      }
      routeCalls++;
      return {
        ok: true,
        json: async () => valhallaRoute(geometry, 2450, 512),
      } as unknown as Response;
    });
    const first = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send(cachedBody);
    expect(first.body.data).toMatchObject({cached: false});
    expect(routeCalls).toBe(1);
    const beforeEachTileUpdate = Math.floor((Date.now() + 60000) / 1000);
    tileTimestamp = beforeEachTileUpdate;
    clearTilesStatusCache();
    const stale = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send(cachedBody);
    expect(stale.body.data).toMatchObject({cached: false});
    expect(routeCalls).toBe(2);
    tileTimestamp = Math.floor(Date.now() / 1000) - 1;
    clearTilesStatusCache();
    const hit = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send(cachedBody);
    expect(hit.body.data).toMatchObject({cached: true});
    expect(routeCalls).toBe(2);
    clearTilesStatusCache();
  });

  it("POST /routes returns the flooded cached route with hazards", async () => {
    const floodId = await seedFlag({
      type: "FLOOD",
      status: "2",
      lat: 10.76,
      lng: 106.66,
      radiusMeters: 100,
    });
    const res = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send(body);
    expect(res.status).toBe(200);
    expect(res.body.data.routes).toHaveLength(1);
    expect(res.body.data.routes[0]).toMatchObject({source: "cache"});
    expect(res.body.data.routes[0].hazards[0]).toMatchObject({
      flagId: floodId,
      type: "FLOOD",
    });
    await db.collection("flags").doc(floodId).delete();
  });

  it("POST /routes unblocks after the flood is gone", async () => {
    const res = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send(body);
    expect(res.status).toBe(200);
    expect(res.body.data).toMatchObject({cached: true});
    expect(res.body.data.routes[0]).toMatchObject({source: "cache"});
  });

  it("POST /routes routes through stops in order", async () => {
    const res = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send({...body, stops: [{lat: 10.77, lng: 106.68}]});
    expect(res.status).toBe(200);
    expect(res.body.data).toMatchObject({cached: false});
    expect(res.body.data.routes[0]).toMatchObject({source: "valhalla"});
    expect(res.body.data.routes).toHaveLength(1);
    const [, init] = jest.mocked(global.fetch).mock.calls[0] as [
      string,
      RequestInit,
    ];
    const sent = JSON.parse(init.body as string) as {
      locations: Array<{lat: number; lon: number}>;
      costing: string;
      alternates?: number;
    };
    expect(sent.costing).toBe("motor_scooter");
    expect(sent.locations).toEqual([
      {lat: BASE_LAT, lon: BASE_LNG},
      {lat: 10.77, lon: 106.68},
      {lat: 10.7758, lon: 106.7019},
    ]);
    expect(sent.alternates).toBeUndefined();
  });

  it("POST /routes rejects too many stops", async () => {
    const res = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send({
        ...body,
        stops: Array.from({length: 11}, () => ({lat: 10.77, lng: 106.68})),
      });
    expect(res.status).toBe(400);
  });

  it("POST /routes returns 500 when Valhalla is down", async () => {
    jest.restoreAllMocks();
    jest.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 503,
      json: async () => ({}),
    } as unknown as Response);
    const res = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER))
      .send({...body, destLat: 10.79});
    expect(res.status).toBe(500);
  });
});

describe("routing vehicle costing", () => {
  beforeEach(() => {
    jest.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      json: async () => valhallaRoute(geometry, 2450, 512),
    } as unknown as Response);
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("POST /routes solves car vehicles with auto", async () => {
    const fetchSpy = jest.spyOn(global, "fetch");
    const res = await request(app)
      .post("/routes")
      .set("Authorization", bearer(USER2))
      .send({
        originLat: 10.8,
        originLng: 106.7,
        destLat: 10.81,
        destLng: 106.71,
        vehicleType: "CAR",
        width: 1.9,
      });
    expect(res.status).toBe(200);
    expect(res.body.data).toMatchObject({cached: false});
    const [, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    const sent = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(sent.costing).toBe("auto");
  });
});
