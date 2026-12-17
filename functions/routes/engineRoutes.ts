import {Express} from "express";
import {RouteDeps} from "../types/routes";
import {writeLimited} from "../middleware/rateLimit";
import {ROLE_ADMIN} from "../constants/roles";
import * as engineController from "../controller/engineController";

const mountEngineRoutes = (
  app: Express,
  {requireAuth, requireRole, validate, schemas}: RouteDeps,
) => {
  app.post(
    "/engines/register",
    validate({body: schemas.engineRegister}),
    engineController.registerEngine,
  );
  app.post(
    "/engines/deregister",
    validate({body: schemas.engineDeregister}),
    engineController.deregisterEngine,
  );
  app.post(
    "/nodes/register",
    validate({body: schemas.nodeRegister}),
    engineController.registerNode,
  );
  app.post(
    "/nodes/deregister",
    validate({body: schemas.nodeDeregister}),
    engineController.deregisterNode,
  );
  app.post(
    "/nodes/heartbeat",
    validate({body: schemas.nodeHeartbeat}),
    engineController.heartbeat,
  );
  app.post(
    "/nodes/commands/next",
    validate({body: schemas.nodeCommandClaim}),
    engineController.claimCommand,
  );
  app.post(
    "/nodes/commands/result",
    validate({body: schemas.nodeCommandResult}),
    engineController.completeCommand,
  );
  app.post(
    "/internal/routing/routes",
    engineController.routingRoutes,
  );
  app.post(
    "/admin/engines/overview",
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminEngineOverview}),
    engineController.overview,
  );
  app.post(
    "/admin/engines/nodes/approve",
    writeLimited,
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminEngineNode}),
    engineController.approveNode,
  );
  app.post(
    "/admin/engines/nodes/revoke",
    writeLimited,
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminEngineNode}),
    engineController.revokeNode,
  );
  app.post(
    "/admin/engines/command",
    writeLimited,
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminEngineCommand}),
    engineController.command,
  );
  app.post(
    "/admin/engines/commands",
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminEngineCommands}),
    engineController.commands,
  );
  app.post(
    "/admin/engines/logs",
    writeLimited,
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminEngineLogs}),
    engineController.logs,
  );
  app.post(
    "/admin/engines/logs/download",
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminEngineLogDownload}),
    engineController.downloadLog,
  );
  app.post(
    "/admin/engines/logs/list",
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminEngineLogList}),
    engineController.listLogs,
  );
  app.post(
    "/admin/engines/routing/refresh",
    writeLimited,
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminRoutingRefresh}),
    engineController.routingRefresh,
  );
  app.post(
    "/admin/engines/routing/logs",
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminRoutingLogs}),
    engineController.routingLogs,
  );
  app.post(
    "/admin/engines/routing/restart",
    writeLimited,
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminRoutingRestart}),
    engineController.routingRestart,
  );
  app.post(
    "/admin/engines/routing/sync",
    writeLimited,
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminRoutingSync}),
    engineController.routingSync,
  );
  app.post(
    "/admin/engines/routing/smoke",
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminRoutingSmoke}),
    engineController.routingSmoke,
  );
  app.post(
    "/admin/engines/routing/cache/clear",
    writeLimited,
    requireAuth,
    requireRole(ROLE_ADMIN),
    validate({body: schemas.adminRoutingCacheClear}),
    engineController.routingCacheClear,
  );
};

export {mountEngineRoutes};
export default mountEngineRoutes;
