import crypto from "crypto";
import * as engineRepository from "../../../repository/engineRepository";
import * as auditService from "../../../service/auditService";
import {
  approveNode,
  claimCommand,
  createAdminCommand,
  deregisterEngine,
  deregisterNode,
  registerEngine,
  registerNode,
} from "../../../service/engineService";

jest.mock("../../../repository/engineRepository");
jest.mock("../../../service/auditService", () => ({
  record: jest.fn(async () => undefined),
}));

const secret = "a".repeat(64);
const hash = crypto.createHash("sha256").update(secret).digest("hex");

beforeEach(() => {
  jest.clearAllMocks();
  process.env.ENGINE_REGISTRY_SECRET = "engine-secret";
  jest.mocked(engineRepository.listEngines).mockResolvedValue([]);
  jest.mocked(engineRepository.listNodes).mockResolvedValue([]);
  jest.mocked(engineRepository.listPendingNodes).mockResolvedValue([]);
});

describe("engineService", () => {
  it("registers a Cloud Run engine with the registry secret", async () => {
    jest.mocked(engineRepository.upsertEngine).mockResolvedValue({
      id: "routing-cloud",
      kind: "ROUTING",
      status: "ONLINE",
    } as never);
    await registerEngine({
      secret: "engine-secret",
      engine: {
        engineId: "routing-cloud",
        kind: "ROUTING",
        hosting: "CLOUD_RUN",
        control: "GCP",
        service: "valhalla",
        region: "asia-southeast1",
        url: "https://example.run.app",
      },
    });
    expect(engineRepository.upsertEngine).toHaveBeenCalledWith(
      "routing-cloud",
      expect.objectContaining({
        kind: "ROUTING",
        hosting: "CLOUD_RUN",
        control: "GCP",
        status: "ONLINE",
      }),
    );
  });

  it("rejects an engine registration with the wrong secret", async () => {
    await expect(registerEngine({
      secret: "wrong",
      engine: {
        engineId: "routing-cloud",
        kind: "ROUTING",
        hosting: "CLOUD_RUN",
        control: "GCP",
      },
    })).rejects.toMatchObject({statusCode: 403});
  });

  it("deregisters an engine with the registry secret", async () => {
    jest.mocked(engineRepository.getEngine).mockResolvedValue({
      id: "routing-cloud",
      kind: "ROUTING",
    } as never);
    const result = await deregisterEngine({
      secret: "engine-secret",
      engineId: "routing-cloud",
    });
    expect(result).toEqual({engineId: "routing-cloud", removed: true});
    expect(engineRepository.deleteEngine).toHaveBeenCalledWith("routing-cloud");
  });

  it("deregisters a node and its engines with the node secret", async () => {
    jest.mocked(engineRepository.getNode).mockResolvedValue({
      id: "node-dev",
      status: "ONLINE",
      secretHash: hash,
    } as never);
    jest.mocked(engineRepository.deleteEnginesByNode).mockResolvedValue(1);
    const result = await deregisterNode({nodeId: "node-dev", secret});
    expect(result).toEqual({
      nodeId: "node-dev",
      removed: true,
      engines: 1,
    });
    expect(engineRepository.deleteNode).toHaveBeenCalledWith("node-dev");
  });

  it("registers a new node as PENDING and its engines", async () => {
    jest.mocked(engineRepository.getNode).mockResolvedValue(null);
    jest.mocked(engineRepository.upsertNode).mockResolvedValue({
      id: "node-dev",
      status: "PENDING",
      hosting: "LOCAL_DEV",
    } as never);
    const result = await registerNode({
      nodeId: "node-dev",
      secret,
      hosting: "LOCAL_DEV",
      engines: [{engineId: "radio-dev", kind: "RADIO"}],
    });
    expect(result).toEqual({
      nodeId: "node-dev",
      status: "PENDING",
      approved: false,
    });
    expect(engineRepository.upsertNode).toHaveBeenCalledWith(
      "node-dev",
      expect.objectContaining({
        secretHash: hash,
        status: "PENDING",
      }),
    );
    expect(engineRepository.upsertEngine).toHaveBeenCalledWith(
      "radio-dev",
      expect.objectContaining({
        nodeId: "node-dev",
        status: "PENDING",
        control: "AGENT",
      }),
    );
  });

  it("approves a pending node and its engines", async () => {
    jest.mocked(engineRepository.getNode).mockResolvedValue({
      id: "node-dev",
      label: "Dev",
      status: "PENDING",
    } as never);
    jest.mocked(engineRepository.listEngines).mockResolvedValue([
      {id: "radio-dev", nodeId: "node-dev"},
    ] as never);
    await approveNode({adminUid: "admin1", nodeId: "node-dev"});
    expect(engineRepository.upsertNode).toHaveBeenCalledWith(
      "node-dev",
      expect.objectContaining({status: "ONLINE", approvedBy: "admin1"}),
    );
    expect(engineRepository.touchEngine).toHaveBeenCalledWith(
      "radio-dev",
      {status: "ONLINE"},
    );
    expect(auditService.record).toHaveBeenCalled();
  });

  it("queues an admin command only for an online agent node", async () => {
    jest.mocked(engineRepository.getEngine).mockResolvedValue({
      id: "radio-dev",
      kind: "RADIO",
      control: "AGENT",
      nodeId: "node-dev",
    } as never);
    jest.mocked(engineRepository.getNode).mockResolvedValue({
      id: "node-dev",
      status: "ONLINE",
    } as never);
    jest.mocked(engineRepository.createCommand).mockResolvedValue({
      id: "cmd1",
      status: "PENDING",
    } as never);
    const result = await createAdminCommand({
      adminUid: "admin1",
      engineId: "radio-dev",
      action: "RADIO_RESTART",
    });
    expect(result).toEqual(expect.objectContaining({id: "cmd1"}));
    expect(engineRepository.createCommand).toHaveBeenCalledWith(
      expect.objectContaining({
        nodeId: "node-dev",
        action: "RADIO_RESTART",
        requestedBy: "admin1",
      }),
    );
  });

  it("queues a routing tile sync command for an agent engine", async () => {
    jest.mocked(engineRepository.getEngine).mockResolvedValue({
      id: "routing-pi",
      kind: "ROUTING",
      control: "AGENT",
      nodeId: "node-pi",
    } as never);
    jest.mocked(engineRepository.getNode).mockResolvedValue({
      id: "node-pi",
      status: "ONLINE",
    } as never);
    jest.mocked(engineRepository.createCommand).mockResolvedValue({
      id: "cmd-sync",
      status: "PENDING",
    } as never);
    const result = await createAdminCommand({
      adminUid: "admin1",
      engineId: "routing-pi",
      action: "VALHALLA_SYNC",
    });
    expect(result).toEqual(expect.objectContaining({id: "cmd-sync"}));
    expect(engineRepository.createCommand).toHaveBeenCalledWith(
      expect.objectContaining({
        nodeId: "node-pi",
        action: "VALHALLA_SYNC",
      }),
    );
  });

  it("does not claim commands until the node is approved", async () => {
    jest.mocked(engineRepository.getNode).mockResolvedValue({
      id: "node-dev",
      status: "PENDING",
      secretHash: hash,
    } as never);
    const result = await claimCommand({nodeId: "node-dev", secret});
    expect(result).toEqual({command: null, approved: false});
    expect(engineRepository.claimCommand).not.toHaveBeenCalled();
  });
});
