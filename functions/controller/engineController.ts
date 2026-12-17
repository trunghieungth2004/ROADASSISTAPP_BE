import {Request, Response} from "express";
import * as engineService from "../service/engineService";
import * as routingAdminService from "../service/routingAdminService";
import * as routingActivityService from "../service/routingActivityService";
import * as auditService from "../service/auditService";
import {AuthedRequest} from "../middleware/auth";
import {handleServiceError, sendSuccess} from "../utils/response";

const registerEngine = async (req: Request, res: Response) => {
  try {
    const secret = req.header("X-Engine-Secret") ?? "";
    const result = await engineService.registerEngine({
      secret,
      engine: req.body,
    });
    sendSuccess(res, result, {message: "Engine registered", statusCode: 201});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const deregisterEngine = async (req: Request, res: Response) => {
  try {
    const secret = req.header("X-Engine-Secret") ?? "";
    const result = await engineService.deregisterEngine({
      secret,
      engineId: req.body.engineId,
    });
    sendSuccess(res, result, {message: "Engine deregistered"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const registerNode = async (req: Request, res: Response) => {
  try {
    const result = await engineService.registerNode(req.body);
    sendSuccess(res, result, {message: "Node registered", statusCode: 201});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const deregisterNode = async (req: Request, res: Response) => {
  try {
    const result = await engineService.deregisterNode(req.body);
    sendSuccess(res, result, {message: "Node deregistered"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const heartbeat = async (req: Request, res: Response) => {
  try {
    const result = await engineService.heartbeat(req.body);
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const claimCommand = async (req: Request, res: Response) => {
  try {
    const result = await engineService.claimCommand(req.body);
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const completeCommand = async (req: Request, res: Response) => {
  try {
    const result = await engineService.completeCommand(req.body);
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const overview = async (_req: Request, res: Response) => {
  try {
    sendSuccess(res, await engineService.overview());
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const approveNode = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await engineService.approveNode({
      adminUid: uid,
      nodeId: req.body.nodeId,
    });
    sendSuccess(res, result, {message: "Node approved"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const revokeNode = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await engineService.revokeNode({
      adminUid: uid,
      nodeId: req.body.nodeId,
    });
    sendSuccess(res, result, {message: "Node revoked"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const command = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await engineService.createAdminCommand({
      adminUid: uid,
      engineId: req.body.engineId,
      action: req.body.action,
      payload: req.body.payload,
    });
    sendSuccess(res, result, {message: "Engine command queued"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const commands = async (req: Request, res: Response) => {
  try {
    sendSuccess(res, await engineService.listCommands(req.body.engineId));
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const logs = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await engineService.requestLogs({
      adminUid: uid,
      engineId: req.body.engineId,
      service: req.body.service,
      lines: req.body.lines,
      since: req.body.since,
      severity: req.body.severity,
    });
    sendSuccess(res, result, {message: "Log request queued"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const downloadLog = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await engineService.downloadLog({
      adminUid: uid,
      logId: req.body.logId,
    });
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const listLogs = async (req: Request, res: Response) => {
  try {
    sendSuccess(res, await engineService.listLogs(req.body.engineId));
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const routingEngineId = (): string =>
  process.env.ROUTING_ENGINE_ID ?? "routing-pi";

const routingRoutes = async (req: Request, res: Response) => {
  try {
    const result = await routingActivityService.recent(
      req.header("X-Routing-TUI-Secret") ?? "",
    );
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const routingRefresh = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await routingAdminService.refreshTiles();
    await auditService.record({
      adminUid: uid,
      action: "ENGINE_ROUTING_REFRESH",
      targetType: "ENGINE",
      targetId: "routing-tiles",
    });
    sendSuccess(res, result, {message: "Tile refresh started"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const routingLogs = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await engineService.requestLogs({
      adminUid: uid,
      engineId: routingEngineId(),
      lines: req.body.lines,
      severity: req.body.severity,
    });
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const routingRestart = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await engineService.createAdminCommand({
      adminUid: uid,
      engineId: routingEngineId(),
      action: "VALHALLA_RESTART",
    });
    await auditService.record({
      adminUid: uid,
      action: "ENGINE_ROUTING_RESTART",
      targetType: "ENGINE",
      targetId: routingEngineId(),
      after: {commandId: result.id},
    });
    sendSuccess(res, result, {message: "Routing restart queued"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const routingSync = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await engineService.createAdminCommand({
      adminUid: uid,
      engineId: routingEngineId(),
      action: "VALHALLA_SYNC",
    });
    await auditService.record({
      adminUid: uid,
      action: "ENGINE_ROUTING_SYNC",
      targetType: "ENGINE",
      targetId: routingEngineId(),
      after: {commandId: result.id},
    });
    sendSuccess(res, result, {message: "Routing tile sync queued"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const routingSmoke = async (req: Request, res: Response) => {
  try {
    sendSuccess(res, await routingAdminService.smoke(req.body.url));
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const routingCacheClear = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const result = await routingAdminService.clearCache();
    await auditService.record({
      adminUid: uid,
      action: "ENGINE_ROUTING_CACHE_CLEARED",
      targetType: "ENGINE",
      targetId: routingEngineId(),
      after: result,
    });
    sendSuccess(res, result, {message: "Routing cache cleared"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

export {
  registerEngine,
  deregisterEngine,
  registerNode,
  deregisterNode,
  heartbeat,
  claimCommand,
  completeCommand,
  overview,
  approveNode,
  revokeNode,
  command,
  commands,
  logs,
  downloadLog,
  listLogs,
  routingRoutes,
  routingRefresh,
  routingLogs,
  routingRestart,
  routingSync,
  routingSmoke,
  routingCacheClear,
};
