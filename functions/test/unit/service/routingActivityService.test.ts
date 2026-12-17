import * as routingActivityRepository from
  "../../../repository/routingActivityRepository";
import * as routingActivityService from
  "../../../service/routingActivityService";

jest.mock("../../../repository/routingActivityRepository");

describe("routingActivityService.recent", () => {
  beforeEach(() => {
    jest.resetAllMocks();
    process.env.ROUTING_TUI_SECRET = "test-routing-tui-secret";
  });

  it("rejects a missing or wrong secret", async () => {
    await expect(routingActivityService.recent("")).rejects.toThrow(
      "Invalid routing TUI secret",
    );
    await expect(routingActivityService.recent("wrong")).rejects.toThrow(
      "Invalid routing TUI secret",
    );
  });

  it("returns recent routes with the right secret", async () => {
    const routes = [{origin: {lat: 10.7, lng: 106.6}}];
    jest.mocked(routingActivityRepository.listRecent).mockResolvedValue(routes);
    await expect(
      routingActivityService.recent("test-routing-tui-secret"),
    ).resolves.toEqual({routes});
  });
});
