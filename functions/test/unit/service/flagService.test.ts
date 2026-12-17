import * as flagRepository from "../../../repository/flagRepository";
import * as userRepository from "../../../repository/userRepository";
import * as savedRouteRepository from
  "../../../repository/savedRouteRepository";
import * as savedPlaceRepository from
  "../../../repository/savedPlaceRepository";
import * as taskQueueService from "../../../service/taskQueueService";
import {
  createFlag,
  confirmFlag,
  denyFlag,
  getNear,
  getMine,
  getAllFlags,
  moderateFlag,
  unflagFlag,
  expireFlags,
  archiveExpiredFlags,
  POINTS_PER_CONFIRMED,
  POINTS_PER_DOWNVOTE,
  POINTS_PER_UPVOTE,
  reconcilePoints,
} from "../../../service/flagService";

jest.mock("../../../repository/flagRepository");
jest.mock("../../../repository/userRepository");
jest.mock("../../../repository/savedRouteRepository");
jest.mock("../../../repository/savedPlaceRepository");
jest.mock("../../../service/taskQueueService", () => ({
  enqueueHazardPush: jest.fn(async () => ({enqueued: false})),
}));

beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(savedRouteRepository.listByUserId).mockResolvedValue([]);
  jest.mocked(savedPlaceRepository.listByUserId).mockResolvedValue([]);
});

describe("flagService.createFlag", () => {
  it("throws 404 for an unknown user", async () => {
    jest.mocked(userRepository.findById).mockResolvedValue(null);
    await expect(
      createFlag({userId: "ghost", type: "FLOOD", lat: 1, lng: 2}),
    ).rejects.toMatchObject({statusCode: 404});
  });

  it.each([
    ["ACCIDENT", 60 * 60 * 1000],
    ["FLOOD", 6 * 60 * 60 * 1000],
    ["OBSTRUCTION", 3 * 60 * 60 * 1000],
    ["CONGESTION", 20 * 60 * 1000],
    ["UNKNOWN", 3 * 60 * 60 * 1000],
  ])("assigns the %s TTL", async (type, ttlMs) => {
    jest.mocked(userRepository.findById).mockResolvedValue({
      id: "u1",
      trustScore: 10,
    } as never);
    jest.mocked(flagRepository.create).mockResolvedValue({id: "f1"} as never);
    await createFlag({userId: "u1", type, lat: 1, lng: 2});
    expect(flagRepository.create).toHaveBeenCalledWith(
      expect.objectContaining({ttlMs, trustScore: 10, reporterUid: "u1"}),
    );
  });

  it("assigns congestion severity and radius", async () => {
    jest.mocked(userRepository.findById).mockResolvedValue({
      id: "u1",
      trustScore: 10,
    } as never);
    jest.mocked(flagRepository.create).mockResolvedValue({id: "f1"} as never);
    await createFlag({
      userId: "u1",
      type: "CONGESTION",
      severity: "HIGH",
      lat: 10.8,
      lng: 106.7,
    });
    expect(flagRepository.create).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "CONGESTION",
        severity: "HIGH",
        radiusMeters: 250,
        ttlMs: 30 * 60 * 1000,
      }),
    );
  });

  it("passes radiusMeters through to the repository", async () => {
    jest.mocked(userRepository.findById).mockResolvedValue({
      id: "u1",
      trustScore: 10,
    } as never);
    jest.mocked(flagRepository.create).mockResolvedValue({id: "f1"} as never);
    await createFlag({userId: "u1", type: "FLOOD", lat: 1, lng: 2,
      radiusMeters: 500});
    expect(flagRepository.create).toHaveBeenCalledWith(
      expect.objectContaining({radiusMeters: 500}),
    );
  });

  it("enqueues a hazard push for the new report", async () => {
    jest.mocked(userRepository.findById).mockResolvedValue({
      id: "u1",
      trustScore: 10,
    } as never);
    jest.mocked(flagRepository.create).mockResolvedValue({
      id: "f9",
      type: "FLOOD",
    } as never);
    await createFlag({userId: "u1", type: "FLOOD", lat: 1, lng: 2});
    expect(taskQueueService.enqueueHazardPush).toHaveBeenCalledWith(
      "f9",
      "FLOOD",
      "1",
    );
  });

  it("rejects a flag covering an own saved route destination", async () => {
    jest.mocked(userRepository.findById).mockResolvedValue({
      id: "u1",
      trustScore: 10,
    } as never);
    jest.mocked(savedRouteRepository.listByUserId).mockResolvedValue([
      {
        id: "r1",
        name: "Home run",
        originLat: 10.0,
        originLng: 106.0,
        destLat: 10.841,
        destLng: 106.809,
      },
    ] as never);
    await expect(
      createFlag({
        userId: "u1",
        type: "ACCIDENT",
        lat: 10.841,
        lng: 106.809,
        radiusMeters: 200,
      }),
    ).rejects.toMatchObject({statusCode: 409});
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("rejects a flag covering an own saved place", async () => {
    jest.mocked(userRepository.findById).mockResolvedValue({
      id: "u1",
      trustScore: 10,
    } as never);
    jest.mocked(savedPlaceRepository.listByUserId).mockResolvedValue([
      {id: "p1", label: "Office", lat: 10.85, lng: 106.78},
    ] as never);
    await expect(
      createFlag({
        userId: "u1",
        type: "FLOOD",
        lat: 10.85,
        lng: 106.78,
      }),
    ).rejects.toMatchObject({
      statusCode: 409,
      message: expect.stringContaining("Office"),
    });
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("uses the congestion severity radius for destination checks", async () => {
    jest.mocked(userRepository.findById).mockResolvedValue({
      id: "u1",
      trustScore: 10,
    } as never);
    jest.mocked(savedPlaceRepository.listByUserId).mockResolvedValue([
      {id: "p1", label: "Office", lat: 10.8018, lng: 106.7},
    ] as never);
    await expect(
      createFlag({
        userId: "u1",
        type: "CONGESTION",
        severity: "HIGH",
        lat: 10.8,
        lng: 106.7,
      }),
    ).rejects.toMatchObject({statusCode: 409});
    expect(flagRepository.create).not.toHaveBeenCalled();
  });

  it("allows a flag far from own destinations", async () => {
    jest.mocked(userRepository.findById).mockResolvedValue({
      id: "u1",
      trustScore: 10,
    } as never);
    jest.mocked(savedRouteRepository.listByUserId).mockResolvedValue([
      {
        id: "r1",
        name: "Home run",
        originLat: 10.0,
        originLng: 106.0,
        destLat: 10.841,
        destLng: 106.809,
      },
    ] as never);
    jest.mocked(flagRepository.create).mockResolvedValue({id: "f1"} as never);
    await createFlag({
      userId: "u1",
      type: "ACCIDENT",
      lat: 11.5,
      lng: 107.5,
      radiusMeters: 200,
    });
    expect(flagRepository.create).toHaveBeenCalled();
  });
});

describe("flagService.confirmFlag", () => {
  it("returns null for an unknown flag", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue(null);
    await expect(confirmFlag("ghost", "u9")).resolves.toBeNull();
    expect(flagRepository.castSignedVote).not.toHaveBeenCalled();
  });

  it("throws 403 when the reporter confirms their own flag", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      status: "1",
      voteCount: 0,
      reporterUid: "u1",
    } as never);
    await expect(confirmFlag("f1", "u1")).rejects.toMatchObject({
      statusCode: 403,
    });
    expect(flagRepository.castSignedVote).not.toHaveBeenCalled();
  });

  it("short-circuits locked flags", async () => {
    const flag = {id: "f1", status: "3", voteCount: 5, reporterUid: "u1"};
    jest.mocked(flagRepository.findById).mockResolvedValue(flag as never);
    await expect(confirmFlag("f1", "u2")).resolves.toMatchObject({
      id: "f1",
      alreadyVoted: false,
    });
    expect(flagRepository.castSignedVote).not.toHaveBeenCalled();
  });

  it("flips to CONFIRMED at the threshold", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      status: "1",
      voteCount: 2,
      reporterTrust: 0,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        status: "1",
        voteCount: 3,
        reporterTrust: 0,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "up",
    } as never);
    await expect(confirmFlag("f1", "u2")).resolves.toMatchObject({
      voteCount: 3,
      status: "2",
      alreadyVoted: false,
      voteDirection: "up",
    });
    expect(flagRepository.castSignedVote).toHaveBeenCalledWith("f1", "u2", 1);
    expect(flagRepository.updateStatus).toHaveBeenCalledWith("f1", "2");
  });

  it("weights trusted voters at 1.5", async () => {
    jest.mocked(userRepository.findById).mockResolvedValueOnce({
      id: "u2",
      trustScore: 60,
    } as never);
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      status: "1",
      voteCount: 1,
      reporterTrust: 10,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        status: "1",
        voteCount: 2.5,
        reporterTrust: 60,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "up",
    } as never);
    await expect(confirmFlag("f1", "u2")).resolves.toMatchObject({
      voteCount: 2.5,
      status: "1",
    });
    expect(flagRepository.castSignedVote).toHaveBeenCalledWith("f1", "u2", 1.5);
    expect(flagRepository.updateStatus).not.toHaveBeenCalled();
  });

  it("enqueues a push when consensus flips a blocking type", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      type: "FLOOD",
      status: "1",
      voteCount: 2,
      reporterTrust: 0,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        type: "FLOOD",
        status: "1",
        voteCount: 3,
        reporterTrust: 0,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "up",
    } as never);
    await confirmFlag("f1", "u2");
    expect(taskQueueService.enqueueHazardPush).toHaveBeenCalledWith(
      "f1",
      "FLOOD",
      "2",
    );
  });

  it("skips the queue below the threshold", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      type: "FLOOD",
      status: "1",
      voteCount: 1,
      reporterTrust: 0,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        type: "FLOOD",
        status: "1",
        voteCount: 2,
        reporterTrust: 0,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "up",
    } as never);
    await confirmFlag("f1", "u2");
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });

  it("returns idempotent alreadyVoted on a repeat vote", async () => {
    const flag = {
      id: "f1",
      status: "1",
      voteCount: 1,
      reporterTrust: 0,
      reporterUid: "u1",
      voters: ["u2"],
    };
    jest.mocked(flagRepository.findById).mockResolvedValue(flag as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag,
      duplicate: true,
      direction: "up",
    } as never);
    await expect(confirmFlag("f1", "u2")).resolves.toMatchObject({
      alreadyVoted: true,
      voteCount: 1,
      voteDirection: "up",
    });
    expect(flagRepository.updateStatus).not.toHaveBeenCalled();
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });

  it("records a fresh vote on a confirmed flag", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      type: "FLOOD",
      status: "2",
      voteCount: 3,
      reporterTrust: 0,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        type: "FLOOD",
        status: "2",
        voteCount: 4,
        reporterTrust: 0,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "up",
    } as never);
    await expect(confirmFlag("f1", "u4")).resolves.toMatchObject({
      voteCount: 4,
      status: "2",
      alreadyVoted: false,
    });
    expect(flagRepository.updateStatus).not.toHaveBeenCalled();
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });
});

describe("flagService.denyFlag", () => {
  it("returns null for an unknown flag", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue(null);
    await expect(denyFlag("ghost", "u9")).resolves.toBeNull();
    expect(flagRepository.castSignedVote).not.toHaveBeenCalled();
  });

  it("throws 403 when the reporter denies their own flag", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      status: "1",
      voteCount: 0,
      reporterUid: "u1",
    } as never);
    await expect(denyFlag("f1", "u1")).rejects.toMatchObject({
      statusCode: 403,
    });
    expect(flagRepository.castSignedVote).not.toHaveBeenCalled();
  });

  it("short-circuits locked flags", async () => {
    const flag = {id: "f1", status: "3", voteCount: 0, reporterUid: "u1"};
    jest.mocked(flagRepository.findById).mockResolvedValue(flag as never);
    await expect(denyFlag("f1", "u2")).resolves.toMatchObject({
      id: "f1",
      alreadyVoted: false,
      voteDirection: null,
    });
    expect(flagRepository.castSignedVote).not.toHaveBeenCalled();
  });

  it("records a fresh deny below the threshold", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      status: "1",
      voteCount: 0,
      reporterTrust: 0,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        status: "1",
        voteCount: -1,
        reporterTrust: 0,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "down",
    } as never);
    await expect(denyFlag("f1", "u2")).resolves.toMatchObject({
      voteCount: -1,
      status: "1",
      alreadyVoted: false,
      voteDirection: "down",
    });
    expect(flagRepository.castSignedVote).toHaveBeenCalledWith("f1", "u2", -1);
    expect(flagRepository.updateStatus).not.toHaveBeenCalled();
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });

  it("weights trusted voters at -1.5", async () => {
    jest.mocked(userRepository.findById).mockResolvedValueOnce({
      id: "u2",
      trustScore: 60,
    } as never);
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      status: "1",
      voteCount: 0,
      reporterTrust: 10,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        status: "1",
        voteCount: -1.5,
        reporterTrust: 60,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "down",
    } as never);
    await expect(denyFlag("f1", "u2")).resolves.toMatchObject({
      voteCount: -1.5,
      status: "1",
      voteDirection: "down",
    });
    expect(flagRepository.castSignedVote).toHaveBeenCalledWith(
      "f1",
      "u2",
      -1.5,
    );
    expect(flagRepository.updateStatus).not.toHaveBeenCalled();
  });

  it("rejects a suggested flag at the negative threshold", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      status: "1",
      voteCount: -2,
      reporterTrust: 0,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        status: "1",
        voteCount: -3,
        reporterTrust: 0,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "down",
    } as never);
    await expect(denyFlag("f1", "u4")).resolves.toMatchObject({
      voteCount: -3,
      status: "5",
      alreadyVoted: false,
      voteDirection: "down",
    });
    expect(flagRepository.updateStatus).toHaveBeenCalledWith("f1", "5");
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });

  it("demotes a confirmed flag at the threshold", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      type: "FLOOD",
      status: "2",
      voteCount: -2,
      reporterTrust: 0,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        type: "FLOOD",
        status: "2",
        voteCount: -3,
        reporterTrust: 0,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "down",
    } as never);
    await expect(denyFlag("f1", "u4")).resolves.toMatchObject({
      voteCount: -3,
      status: "1",
      alreadyVoted: false,
      voteDirection: "down",
    });
    expect(flagRepository.updateStatus).toHaveBeenCalledWith("f1", "1");
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });

  it("keeps a confirmed flag above the threshold", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      type: "FLOOD",
      status: "2",
      voteCount: 3,
      reporterTrust: 0,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag: {
        id: "f1",
        type: "FLOOD",
        status: "2",
        voteCount: 2,
        reporterTrust: 0,
        reporterUid: "u1",
      },
      duplicate: false,
      direction: "down",
    } as never);
    await expect(denyFlag("f1", "u4")).resolves.toMatchObject({
      voteCount: 2,
      status: "2",
      voteDirection: "down",
    });
    expect(flagRepository.updateStatus).not.toHaveBeenCalled();
  });

  it("returns idempotent alreadyVoted on a repeat deny", async () => {
    const flag = {
      id: "f1",
      status: "1",
      voteCount: -1,
      reporterTrust: 0,
      reporterUid: "u1",
      votes: {u2: -1},
    };
    jest.mocked(flagRepository.findById).mockResolvedValue(flag as never);
    jest.mocked(flagRepository.castSignedVote).mockResolvedValue({
      flag,
      duplicate: true,
      direction: "down",
    } as never);
    await expect(denyFlag("f1", "u2")).resolves.toMatchObject({
      alreadyVoted: true,
      voteCount: -1,
      voteDirection: "down",
    });
    expect(flagRepository.updateStatus).not.toHaveBeenCalled();
  });
});

describe("flagService.getNear", () => {
  it("excludes expired and rejected flags", async () => {
    jest.mocked(flagRepository.findByGeohashPrefixes).mockResolvedValue([
      {id: "a", status: "1"},
      {id: "b", status: "4"},
      {id: "c", status: "5"},
      {id: "d", status: "2"},
    ] as never);
    const result = await getNear({lat: 10.7, lng: 106.6});
    expect(result.map((f) => (f as {id: string}).id).sort()).toEqual([
      "a",
      "d",
    ]);
  });
  it("drops flags past their TTL even when still marked active", async () => {
    const future = {toMillis: () => Date.now() + 60000};
    const past = {toMillis: () => Date.now() - 1000};
    jest.mocked(flagRepository.findByGeohashPrefixes).mockResolvedValue([
      {id: "a", status: "1", ttlExpiresAt: future},
      {id: "b", status: "1", ttlExpiresAt: past},
      {id: "c", status: "2"},
    ] as never);
    const result = await getNear({lat: 10.7, lng: 106.6});
    expect(result.map((f) => (f as {id: string}).id).sort()).toEqual([
      "a",
      "c",
    ]);
  });
  it("returns the requester's vote direction and confirmer count", async () => {
    jest.mocked(flagRepository.findByGeohashPrefixes).mockResolvedValue([
      {
        id: "a",
        status: "1",
        votes: {u1: 1, u2: -1, u3: 1},
        voters: ["u1", "u3"],
        reporterUid: "reporter",
      },
    ] as never);
    const up = await getNear({
      lat: 10.72,
      lng: 106.62,
      requesterUid: "u1",
    });
    expect(up[0]).toMatchObject({
      voteDirection: "up",
      confirmerCount: 2,
    });
    const down = await getNear({
      lat: 10.72,
      lng: 106.62,
      requesterUid: "u2",
    });
    expect(down[0]).toMatchObject({
      voteDirection: "down",
      confirmerCount: 2,
    });
    const none = await getNear({
      lat: 10.72,
      lng: 106.62,
      requesterUid: "u4",
    });
    expect(none[0]).toMatchObject({
      voteDirection: null,
      confirmerCount: 2,
    });
  });
  it("keeps reporterUid for the requester and handles others", async () => {
    jest.mocked(flagRepository.findByGeohashPrefixes).mockResolvedValue([
      {id: "a", status: "1", reporterUid: "u1"},
      {id: "b", status: "1", reporterUid: "u2"},
    ] as never);
    const result = await getNear({
      lat: 10.71,
      lng: 106.61,
      requesterUid: "u1",
    });
    const own = result.find((f) => (f as {id: string}).id === "a") as {
      reporterUid?: string;
      reporterHandle?: string;
    };
    expect(own.reporterUid).toBe("u1");
    expect(own.reporterHandle).toBeUndefined();
    const other = result.find((f) => (f as {id: string}).id === "b") as {
      reporterUid?: string;
      reporterHandle?: string;
    };
    expect(other.reporterUid).toBeUndefined();
    expect(other.reporterHandle).toBe("rider-u2");
  });
  it("keeps radio provenance without a rider handle", async () => {
    jest.mocked(flagRepository.findByGeohashPrefixes).mockResolvedValue([
      {
        id: "radio",
        status: "2",
        source: "RADIO",
        reporterUid: "system-radio",
        severity: "HIGH",
        confidence: 0.94,
        mentionCount: 3,
        sourceDetail: {
          station: "VOH3 FM 95.6",
          frequency: "FM 95.6",
          heardAt: "2026-12-13T14:00:00Z",
          segment: "segment.mp3",
          transcript: "raw transcript should stay internal",
          mentions: [{
            quote: "Kẹt xe nặng",
            confidence: 0.94,
            severity: "HIGH",
          }],
        },
      },
    ] as never);
    const [radio] = await getNear({
      lat: 10.72,
      lng: 106.62,
      requesterUid: "u1",
    }) as Array<Record<string, unknown>>;
    expect(radio).toMatchObject({
      source: "RADIO",
      severity: "HIGH",
      confidence: 0.94,
      mentionCount: 3,
      sourceDetail: {
        station: "VOH3 FM 95.6",
        frequency: "FM 95.6",
        quote: "Kẹt xe nặng",
      },
    });
    expect(radio.reporterUid).toBeUndefined();
    expect(radio.reporterHandle).toBeUndefined();
    const detail = radio.sourceDetail as Record<string, unknown>;
    expect(detail.transcript).toBeUndefined();
    expect(detail.segment).toBeUndefined();
  });
});

describe("flagService.reconcilePoints", () => {
  it("awards one point per upvote weight", () => {
    expect(
      reconcilePoints({u2: 1, u3: 1.5}, "1", 0),
    ).toEqual({earned: 2 * POINTS_PER_UPVOTE, delta: 2});
  });
  it("adds the confirmed bonus", () => {
    expect(
      reconcilePoints({u2: 1}, "2", 1),
    ).toEqual({
      earned: POINTS_PER_UPVOTE + POINTS_PER_CONFIRMED,
      delta: POINTS_PER_CONFIRMED,
    });
  });
  it("claws back changed votes through a negative delta", () => {
    expect(
      reconcilePoints({u2: -1}, "1", 1),
    ).toEqual({earned: -POINTS_PER_DOWNVOTE, delta: -2});
  });
  it("deducts each deny symmetrically", () => {
    expect(
      reconcilePoints({u2: -1, u3: -1}, "1", 0),
    ).toEqual({earned: -2 * POINTS_PER_DOWNVOTE, delta: -2});
  });
  it("nets mixed votes to zero", () => {
    expect(
      reconcilePoints({u2: 1, u3: -1}, "1", 0),
    ).toEqual({earned: 0, delta: 0});
  });
  it("withholds the bonus on a net-zero confirmed flag", () => {
    expect(
      reconcilePoints({u2: 1, u3: -1}, "2", 0),
    ).toEqual({earned: 0, delta: 0});
  });
  it("pays the net on an overvoted confirmed flag", () => {
    const votes = {a: 1, b: 1, c: 1, d: -1, e: -1};
    expect(reconcilePoints(votes, "2", 0)).toEqual({
      earned: POINTS_PER_UPVOTE + POINTS_PER_CONFIRMED,
      delta: POINTS_PER_UPVOTE + POINTS_PER_CONFIRMED,
    });
  });
  it("ignores missing maps", () => {
    expect(reconcilePoints(undefined, "1", 0)).toEqual({
      earned: 0,
      delta: 0,
    });
  });
});

describe("flagService.getMine", () => {
  it("returns only the reporter's active flags", async () => {
    jest.mocked(flagRepository.findByReporterUid).mockResolvedValue([
      {id: "a", status: "1"},
      {id: "b", status: "2"},
      {id: "c", status: "4"},
      {id: "d", status: "5"},
    ] as never);
    const result = await getMine("u1");
    expect(flagRepository.findByReporterUid).toHaveBeenCalledWith("u1");
    expect(result.map((f) => (f as {id: string}).id).sort()).toEqual([
      "a",
      "b",
    ]);
  });
  it("drops flags past their TTL even when still marked active", async () => {
    const future = {toMillis: () => Date.now() + 60000};
    const past = {toMillis: () => Date.now() - 1000};
    jest.mocked(flagRepository.findByReporterUid).mockResolvedValue([
      {id: "a", status: "1", ttlExpiresAt: future},
      {id: "b", status: "2", ttlExpiresAt: past},
      {id: "c", status: "1"},
    ] as never);
    const result = await getMine("u1");
    expect(result.map((f) => (f as {id: string}).id).sort()).toEqual([
      "a",
      "c",
    ]);
  });
});

describe("flagService.getAllFlags", () => {
  it("returns every flag including expired and rejected", async () => {
    jest.mocked(flagRepository.findAll).mockResolvedValue([
      {id: "a", status: "1"},
      {id: "b", status: "4"},
      {id: "c", status: "5"},
    ] as never);
    const result = await getAllFlags();
    expect(result.map((f) => (f as {id: string}).id).sort()).toEqual([
      "a",
      "b",
      "c",
    ]);
  });
});

describe("flagService.moderateFlag", () => {
  it("throws 404 for an unknown flag", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue(null);
    await expect(
      moderateFlag({flagId: "ghost", status: "3"}),
    ).rejects.toMatchObject({statusCode: 404});
  });

  it("writes the status", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
    } as never);
    jest.mocked(flagRepository.updateStatus).mockResolvedValue(undefined);
    await expect(
      moderateFlag({flagId: "f1", status: "3"}),
    ).resolves.toEqual({updated: 1});
  });

  it("enqueues a push on admin confirm", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      type: "OBSTRUCTION",
    } as never);
    jest.mocked(flagRepository.updateStatus).mockResolvedValue(undefined);
    await moderateFlag({flagId: "f1", status: "2"});
    expect(taskQueueService.enqueueHazardPush).toHaveBeenCalledWith(
      "f1",
      "OBSTRUCTION",
      "2",
    );
  });

  it("skips the queue on reject", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      type: "OBSTRUCTION",
    } as never);
    jest.mocked(flagRepository.updateStatus).mockResolvedValue(undefined);
    await moderateFlag({flagId: "f1", status: "5"});
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });
});

describe("flagService.unflagFlag", () => {
  it("returns null for an unknown flag", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue(null);
    await expect(
      unflagFlag({flagId: "ghost", userId: "u1"}),
    ).resolves.toBeNull();
    expect(flagRepository.deleteById).not.toHaveBeenCalled();
  });

  it.each([["4"], ["5"]])(
    "returns null for status %s without deleting",
    async (status) => {
      jest.mocked(flagRepository.findById).mockResolvedValue({
        id: "f1",
        status,
        reporterUid: "u1",
      } as never);
      await expect(
        unflagFlag({flagId: "f1", userId: "u1"}),
      ).resolves.toBeNull();
      expect(flagRepository.deleteById).not.toHaveBeenCalled();
    },
  );

  it("throws 400 for a locked flag", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      status: "3",
      reporterUid: "u1",
    } as never);
    await expect(
      unflagFlag({flagId: "f1", userId: "u1"}),
    ).rejects.toMatchObject({statusCode: 400});
    expect(flagRepository.deleteById).not.toHaveBeenCalled();
  });

  it("throws 403 for a non-reporter", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      status: "1",
      reporterUid: "u1",
    } as never);
    await expect(
      unflagFlag({flagId: "f1", userId: "u2"}),
    ).rejects.toMatchObject({statusCode: 403});
    expect(flagRepository.deleteById).not.toHaveBeenCalled();
  });

  it.each([["1"], ["2"]])(
    "deletes the reporter's own flag with status %s",
    async (status) => {
      jest.mocked(flagRepository.findById).mockResolvedValue({
        id: "f1",
        status,
        reporterUid: "u1",
      } as never);
      jest.mocked(flagRepository.deleteById).mockResolvedValue(undefined);
      await expect(
        unflagFlag({flagId: "f1", userId: "u1"}),
      ).resolves.toEqual({unflagged: 1});
      expect(flagRepository.deleteById).toHaveBeenCalledWith("f1");
    },
  );

  it("enqueues a removal push carrying task coords", async () => {
    jest.mocked(flagRepository.findById).mockResolvedValue({
      id: "f1",
      type: "FLOOD",
      status: "2",
      lat: 10.77,
      lng: 106.68,
      radiusMeters: 100,
      reporterUid: "u1",
    } as never);
    jest.mocked(flagRepository.deleteById).mockResolvedValue(undefined);
    await expect(
      unflagFlag({flagId: "f1", userId: "u1"}),
    ).resolves.toEqual({unflagged: 1});
    expect(taskQueueService.enqueueHazardPush).toHaveBeenCalledWith(
      "f1",
      "FLOOD",
      "REMOVED",
      expect.objectContaining({lat: 10.77, lng: 106.68, removed: true}),
    );
  });
});

describe("flagService.expireFlags", () => {
  it("expires every lapsed flag and returns the count", async () => {
    jest.mocked(flagRepository.findExpired).mockResolvedValue([
      {
        id: "f1",
        type: "FLOOD",
        lat: 10.8,
        lng: 106.7,
        clearRequestedAt: new Date().toISOString(),
      },
      {
        id: "f2",
        type: "OBSTRUCTION",
        lat: 10.7,
        lng: 106.6,
        clearRequestedAt: new Date().toISOString(),
      },
    ] as never);
    jest.mocked(flagRepository.updateStatus).mockResolvedValue(undefined);
    await expect(expireFlags()).resolves.toBe(2);
    expect(flagRepository.updateStatus).toHaveBeenCalledWith("f1", "4");
    expect(flagRepository.updateStatus).toHaveBeenCalledWith("f2", "4");
    expect(taskQueueService.enqueueHazardPush).toHaveBeenCalledWith(
      "f1",
      "FLOOD",
      "REMOVED",
      expect.objectContaining({removed: true}),
    );
  });

  it("returns zero when nothing lapsed", async () => {
    jest.mocked(flagRepository.findExpired).mockResolvedValue([]);
    await expect(expireFlags()).resolves.toBe(0);
    expect(flagRepository.updateStatus).not.toHaveBeenCalled();
  });

  it("does not push for a natural expiration without a clear request", async () => {
    jest.mocked(flagRepository.findExpired).mockResolvedValue([
      {id: "f1", type: "FLOOD", lat: 10.8, lng: 106.7},
    ] as never);
    await expireFlags();
    expect(taskQueueService.enqueueHazardPush).not.toHaveBeenCalled();
  });
});

describe("flagService.archiveExpiredFlags", () => {
  it("archives and deletes stale expired flags", async () => {
    jest.mocked(flagRepository.findStaleFlags).mockResolvedValue([
      {id: "f1", type: "FLOOD", photoUrls: []},
    ] as never);
    jest.mocked(flagRepository.archiveAndDelete).mockResolvedValue(undefined);
    await expect(archiveExpiredFlags(90)).resolves.toBe(1);
    expect(flagRepository.findStaleFlags).toHaveBeenCalledWith(
      expect.any(String),
      200,
    );
    expect(flagRepository.archiveAndDelete).toHaveBeenCalledWith(
      expect.objectContaining({id: "f1"}),
    );
  });

  it("returns zero when there is nothing stale", async () => {
    jest.mocked(flagRepository.findStaleFlags).mockResolvedValue([]);
    await expect(archiveExpiredFlags(90)).resolves.toBe(0);
    expect(flagRepository.archiveAndDelete).not.toHaveBeenCalled();
  });
});
