import {jest} from "@jest/globals";

jest.mock("../../../../repository/tollCacheRepository", () => ({
  find: jest.fn(),
  save: jest.fn(),
}));

jest.mock("../../../../service/toll/vietmapProvider", () => ({
  vietmapProvider: {
    quoteByOd: jest.fn(),
    quoteByGeometry: jest.fn(),
  },
}));

import * as tollCacheRepository from "../../../../repository/tollCacheRepository";
import {vietmapProvider} from "../../../../service/toll/vietmapProvider";
import {
  AVOID_TOLLS_WARNING,
  isTollApplicable,
  policyQuote,
  quoteForRoute,
} from "../../../../service/toll/tollService";

const find = jest.mocked(tollCacheRepository.find);
const save = jest.mocked(tollCacheRepository.save);
const quoteByOd = jest.mocked(vietmapProvider.quoteByOd);

const points = [
  {lat: 10.776, lng: 106.7},
  {lat: 10.97, lng: 107.18},
];

const quote = {
  applicable: true,
  currency: "VND" as const,
  total: 113000,
  estimated: true,
  source: "vietmap" as const,
  fetchedAt: "2026-12-15T00:00:00.000Z",
  stations: [{
    id: "222",
    name: "Dau Giay",
    type: "exit" as const,
    price: 113000,
    lat: 10.918171,
    lng: 107.164082,
  }],
};

beforeEach(() => {
  jest.clearAllMocks();
  process.env.TOLL_ENABLED = "true";
  process.env.TOLL_PROVIDER = "vietmap";
  process.env.TOLL_CACHE_SECONDS = "86400";
  find.mockResolvedValue(null);
  save.mockResolvedValue();
  quoteByOd.mockResolvedValue(quote);
});

afterEach(() => {
  delete process.env.TOLL_ENABLED;
  delete process.env.TOLL_PROVIDER;
  delete process.env.TOLL_CACHE_SECONDS;
});

describe("tollService policy", () => {
  it("marks bikes exempt without a provider call", async () => {
    const result = await quoteForRoute({
      points,
      mode: "scooter",
      vehicleType: "BIKE",
    });
    expect(result).toEqual(expect.objectContaining({
      applicable: false,
      total: 0,
      reason: "motorbikes_exempt",
    }));
    expect(quoteByOd).not.toHaveBeenCalled();
  });

  it("treats car routes as toll applicable", () => {
    expect(isTollApplicable("car", "CAR")).toBe(true);
    expect(isTollApplicable("scooter", "BIKE")).toBe(false);
    expect(isTollApplicable("foot")).toBe(false);
  });

  it("returns a policy quote with the foot reason", () => {
    expect(policyQuote("foot")).toEqual(expect.objectContaining({
      applicable: false,
      reason: "not_applicable",
    }));
  });
});

describe("tollService.quoteForRoute", () => {
  it("fetches and caches a car quote", async () => {
    const result = await quoteForRoute({
      points,
      mode: "car",
      vehicleType: "CAR",
    });
    expect(result?.total).toBe(113000);
    expect(quoteByOd).toHaveBeenCalledTimes(1);
    expect(save).toHaveBeenCalledTimes(1);
  });

  it("serves a cached quote without calling the provider", async () => {
    find.mockResolvedValue(quote);
    const result = await quoteForRoute({
      points,
      mode: "car",
      vehicleType: "CAR",
    });
    expect(result?.total).toBe(113000);
    expect(quoteByOd).not.toHaveBeenCalled();
  });

  it("adds the soft-avoid warning when tolls remain", async () => {
    const result = await quoteForRoute({
      points,
      mode: "car",
      vehicleType: "CAR",
      avoidTolls: true,
    });
    expect(result?.warning).toBe(AVOID_TOLLS_WARNING);
  });

  it("returns null when toll pricing is disabled", async () => {
    process.env.TOLL_ENABLED = "false";
    const result = await quoteForRoute({
      points,
      mode: "car",
      vehicleType: "CAR",
    });
    expect(result).toBeNull();
    expect(quoteByOd).not.toHaveBeenCalled();
  });
});
