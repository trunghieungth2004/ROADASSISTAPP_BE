import {jest} from "@jest/globals";
import {vietmapProvider} from "../../../../service/toll/vietmapProvider";
import {TollProviderError} from "../../../../service/toll/errors";

const originalFetch = global.fetch;
const originalKey = process.env.VIETMAP_API_KEY;
const originalBase = process.env.VIETMAP_BASE_URL;

const jsonResponse = (body: unknown, status = 200): Response =>
  ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  }) as Response;

beforeEach(() => {
  process.env.VIETMAP_API_KEY = "test-key";
  process.env.VIETMAP_BASE_URL = "https://maps.vietmap.vn";
});

afterEach(() => {
  global.fetch = originalFetch;
  process.env.VIETMAP_API_KEY = originalKey;
  process.env.VIETMAP_BASE_URL = originalBase;
  jest.restoreAllMocks();
});

describe("vietmapProvider.quoteByOd", () => {
  it("returns the total and station positions from Route v4", async () => {
    global.fetch = jest.fn(async () =>
      jsonResponse({
        code: "OK",
        paths: [{
          toll_cost: 113000,
          tolls: [{
            id: 222,
            name: "Dau Giay",
            address: "CT01",
            type: "exit",
            price: 113000,
            lat: 10.918171,
            lng: 107.164082,
          }],
        }],
      })) as unknown as typeof fetch;
    const quote = await vietmapProvider.quoteByOd(
      [
        {lat: 10.776, lng: 106.7},
        {lat: 10.97, lng: 107.18},
      ],
      {kind: "car"},
    );
    expect(quote.total).toBe(113000);
    expect(quote.stations[0]).toEqual(expect.objectContaining({
      id: "222",
      name: "Dau Giay",
      type: "exit",
      price: 113000,
      lat: 10.918171,
      lng: 107.164082,
    }));
    const [url] = (global.fetch as jest.Mock).mock.calls[0];
    expect(String(url)).toContain("annotations=toll");
    expect(String(url)).toContain("vehicle=car");
  });

  it("returns zero stations for a toll-free route", async () => {
    global.fetch = jest.fn(async () =>
      jsonResponse({code: "OK", paths: [{toll_cost: 0, tolls: []}]})) as unknown as typeof fetch;
    const quote = await vietmapProvider.quoteByOd(
      [
        {lat: 10.776, lng: 106.7},
        {lat: 10.78, lng: 106.71},
      ],
      {kind: "car"},
    );
    expect(quote.total).toBe(0);
    expect(quote.stations).toEqual([]);
  });

  it("throws when the provider rejects the key", async () => {
    global.fetch = jest.fn(async () => jsonResponse({}, 401)) as unknown as typeof fetch;
    await expect(
      vietmapProvider.quoteByOd(
        [
          {lat: 10.776, lng: 106.7},
          {lat: 10.97, lng: 107.18},
        ],
        {kind: "car"},
      ),
    ).rejects.toBeInstanceOf(TollProviderError);
  });
});

describe("vietmapProvider.quoteByGeometry", () => {
  it("sums exit prices and keeps station metadata", async () => {
    global.fetch = jest.fn(async () =>
      jsonResponse({
        path: [],
        distance: 74.49,
        tolls: [
          {id: 232, name: "Long Phuoc", address: "CT01", type: "entry", price: 0},
          {id: 222, name: "Dau Giay", address: "CT01", type: "exit", price: 113000},
        ],
      })) as unknown as typeof fetch;
    const quote = await vietmapProvider.quoteByGeometry!(
      {
        type: "LineString",
        coordinates: [[106.7, 10.776], [107.18, 10.97]],
      },
      {kind: "car"},
    );
    expect(quote.total).toBe(113000);
    expect(quote.stations).toHaveLength(2);
    expect(quote.stations[0].lat).toBeUndefined();
    const [url, init] = (global.fetch as jest.Mock).mock.calls[0];
    expect(String(url)).toContain("match-tolls");
    expect(String(url)).toContain("vehicle=1");
    expect(init).toEqual(expect.objectContaining({method: "POST"}));
  });
});
