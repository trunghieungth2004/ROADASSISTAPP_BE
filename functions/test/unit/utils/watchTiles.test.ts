import {
  WatchTilesError,
  fetchWatchTile,
  fetchWatchTilesManifest,
  parseTileRequest,
  watchTilesAuthToken,
  watchTilesBaseUrl,
  watchTilesHeaders,
} from "../../../utils/watchTiles";

const binaryResponse = (
  data: Uint8Array,
  status = 200,
  headers: Record<string, string> = {"content-type": "image/webp"},
): Response =>
  ({
    ok: status >= 200 && status < 300,
    status,
    arrayBuffer: async () => data.buffer.slice(
      data.byteOffset,
      data.byteOffset + data.byteLength,
    ),
    headers: {get: (name: string) => headers[name.toLowerCase()] ?? null},
    json: async () => ({}),
  }) as unknown as Response;

describe("watchTiles", () => {
  const saved = {...process.env};

  beforeEach(() => {
    jest.restoreAllMocks();
    delete process.env.WATCH_TILES_URL;
    delete process.env.WATCH_TILES_AUTH_TOKEN;
    process.env.VALHALLA_URL = "https://pi.example/";
    process.env.VALHALLA_AUTH_TOKEN = "routing-token";
  });

  afterAll(() => {
    process.env = saved;
  });

  it("requires explicit watch-tiles configuration", () => {
    expect(watchTilesBaseUrl()).toBe("");
    expect(watchTilesAuthToken()).toBe("");
    expect(watchTilesHeaders("image/webp")).toEqual({
      Accept: "image/webp",
    });
  });

  it("uses dedicated watch-tiles URL and token", () => {
    process.env.WATCH_TILES_URL = "https://tiles.example/base/";
    process.env.WATCH_TILES_AUTH_TOKEN = "tile-token";
    expect(watchTilesBaseUrl()).toBe("https://tiles.example/base");
    expect(watchTilesAuthToken()).toBe("tile-token");
    expect(watchTilesHeaders("image/webp")).toEqual({
      Accept: "image/webp",
      Authorization: "Bearer tile-token",
    });
  });

  it("does not fall back to routing credentials", async () => {
    jest.spyOn(global, "fetch");
    await expect(fetchWatchTilesManifest()).rejects.toMatchObject({
      statusCode: 502,
    });
    await expect(fetchWatchTile("light", 16, 10, 20)).rejects.toMatchObject({
      statusCode: 502,
    });
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it("validates themes and coordinates", () => {
    expect(parseTileRequest("light", "16", "52000", "35000")).toEqual({
      theme: "light",
      z: 16,
      x: 52000,
      y: 35000,
    });
    expect(parseTileRequest("dark", "0", "0", "0")).not.toBeNull();
    expect(parseTileRequest("blue", "16", "1", "1")).toBeNull();
    expect(parseTileRequest("light", "16", "65536", "1")).toBeNull();
    expect(parseTileRequest("light", "-1", "1", "1")).toBeNull();
    expect(parseTileRequest("light", "23", "1", "1")).toBeNull();
    expect(parseTileRequest("light", "1", "2", "0")).toBeNull();
  });

  it("fetches tile bytes over the gateway line", async () => {
    process.env.WATCH_TILES_URL = "https://pi.example/watch-tiles/current";
    process.env.WATCH_TILES_AUTH_TOKEN = "tile-token";
    const fetchSpy = jest.spyOn(global, "fetch").mockResolvedValue(
      binaryResponse(new Uint8Array([1, 2, 3])),
    );
    const tile = await fetchWatchTile("dark", 16, 10, 20);
    expect(tile?.data).toEqual(Buffer.from([1, 2, 3]));
    expect(tile?.contentType).toBe("image/webp");
    const [url, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(
      "https://pi.example/watch-tiles/current/dark/16/10/20.webp",
    );
    expect(init.headers).toEqual(expect.objectContaining({
      Authorization: "Bearer tile-token",
    }));
  });

  it("returns null for a missing tile", async () => {
    process.env.WATCH_TILES_URL = "https://pi.example/watch-tiles/current";
    process.env.WATCH_TILES_AUTH_TOKEN = "tile-token";
    jest.spyOn(global, "fetch").mockResolvedValue(
      binaryResponse(new Uint8Array(), 404),
    );
    await expect(fetchWatchTile("light", 16, 10, 20)).resolves.toBeNull();
  });

  it("maps upstream failures to 502", async () => {
    process.env.WATCH_TILES_URL = "https://pi.example/watch-tiles/current";
    process.env.WATCH_TILES_AUTH_TOKEN = "tile-token";
    jest.spyOn(global, "fetch").mockResolvedValue(
      binaryResponse(new Uint8Array(), 500),
    );
    await expect(fetchWatchTile("light", 16, 10, 20)).rejects.toMatchObject({
      statusCode: 502,
    });
  });

  it("maps aborts to 504", async () => {
    process.env.WATCH_TILES_URL = "https://pi.example/watch-tiles/current";
    process.env.WATCH_TILES_AUTH_TOKEN = "tile-token";
    const abort = new Error("aborted");
    abort.name = "AbortError";
    jest.spyOn(global, "fetch").mockRejectedValue(abort);
    await expect(fetchWatchTile("light", 16, 10, 20)).rejects.toBeInstanceOf(
      WatchTilesError,
    );
    await expect(fetchWatchTile("light", 16, 10, 20)).rejects.toMatchObject({
      statusCode: 504,
    });
  });

  it("retries once after a transient upstream failure", async () => {
    process.env.WATCH_TILES_URL = "https://pi.example/watch-tiles/current";
    process.env.WATCH_TILES_AUTH_TOKEN = "tile-token";
    const abort = new Error("aborted");
    abort.name = "AbortError";
    const fetchSpy = jest.spyOn(global, "fetch")
      .mockRejectedValueOnce(abort)
      .mockResolvedValueOnce(binaryResponse(new Uint8Array([9, 8, 7])));
    const tile = await fetchWatchTile("light", 16, 10, 20);
    expect(tile?.data).toEqual(Buffer.from([9, 8, 7]));
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  it("loads and validates the manifest", async () => {
    process.env.WATCH_TILES_URL = "https://pi.example/watch-tiles/current";
    process.env.WATCH_TILES_AUTH_TOKEN = "tile-token";
    jest.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({version: "20261218T000000Z", themes: ["light", "dark"]}),
    } as unknown as Response);
    const manifest = await fetchWatchTilesManifest();
    expect(manifest).toEqual({
      version: "20261218T000000Z",
      themes: ["light", "dark"],
    });
  });

  it("rejects a non-object manifest", async () => {
    process.env.WATCH_TILES_URL = "https://pi.example/watch-tiles/current";
    process.env.WATCH_TILES_AUTH_TOKEN = "tile-token";
    jest.spyOn(global, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ["bad"],
    } as unknown as Response);
    await expect(fetchWatchTilesManifest()).rejects.toMatchObject({
      statusCode: 502,
    });
  });
});
