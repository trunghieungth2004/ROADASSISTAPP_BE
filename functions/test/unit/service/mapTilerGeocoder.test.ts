import {
  clearGeocodeCache,
  geocodeLocation,
} from "../../../service/radio/mapTilerGeocoder";

const response = (features: unknown[]) => ({
  ok: true,
  status: 200,
  json: async () => ({features}),
});

const feature = (
  text: string,
  lng: number,
  lat: number,
  ref: string,
  relevance = 1,
) => ({
  text,
  center: [lng, lat],
  place_name: `${text}, Việt Nam`,
  relevance,
  properties: {ref, kind: "street"},
});

beforeEach(() => {
  clearGeocodeCache();
  process.env.MAPTILER_KEY = "test-key";
  process.env.MAPTILER_GEOCODE_BBOX = "106.3,10.3,107.2,11.2";
  process.env.MAPTILER_GEOCODE_PROXIMITY = "106.7,10.776";
  global.fetch = jest.fn();
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe("mapTilerGeocoder.geocodeLocation", () => {
  it("returns the first relevant feature inside the metro bounds", async () => {
    jest.mocked(global.fetch).mockResolvedValue(response([
      feature("Cầu Đồng Nai", 106.8411763, 10.9022984, "osm:w32899365"),
      feature("Cầu Đồng Nai", 107.0250836, 11.1002144, "osm:w260630000", 0.96),
    ]) as never);
    const result = await geocodeLocation("Cầu Đồng Nai");
    expect(result).toEqual(expect.objectContaining({
      lat: 10.9022984,
      lng: 106.8411763,
      label: "Cầu Đồng Nai",
      osmRef: "osm:w32899365",
      kind: "street",
    }));
    expect(global.fetch).toHaveBeenCalledWith(
      expect.stringContaining("/geocoding/"),
      expect.anything(),
    );
    const url = jest.mocked(global.fetch).mock.calls[0][0] as string;
    expect(url).toContain("bbox=");
    expect(url).toContain("proximity=");
    expect(url).toContain("country=vn");
  });

  it("returns null when no feature is in bounds", async () => {
    jest.mocked(global.fetch).mockResolvedValue(response([
      feature("Cầu Đồng Nai", 108, 12, "osm:w1"),
    ]) as never);
    await expect(geocodeLocation("Cầu Đồng Nai")).resolves.toBeNull();
  });

  it("returns null for an empty result", async () => {
    jest.mocked(global.fetch).mockResolvedValue(response([]) as never);
    await expect(geocodeLocation("Không có")).resolves.toBeNull();
  });

  it("fails when MapTiler is not configured", async () => {
    delete process.env.MAPTILER_KEY;
    await expect(geocodeLocation("Cầu Sài Gòn"))
      .rejects.toMatchObject({statusCode: 503});
  });

  it("converts a network error into a 502", async () => {
    jest.mocked(global.fetch).mockRejectedValue(new Error("offline"));
    await expect(geocodeLocation("Cầu Sài Gòn"))
      .rejects.toMatchObject({statusCode: 502});
  });
});
