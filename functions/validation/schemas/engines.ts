import Joi from "joi";
import {emptyBody, strOpt} from "./primitives";

const engineId = Joi.string().pattern(/^[a-z0-9-]{3,60}$/).required();
const nodeId = Joi.string().pattern(/^[a-z0-9-]{3,60}$/).required();
const hosting = Joi.string()
  .valid("CLOUD_RUN", "CLOUD_VM", "LOCAL_DEV", "LOCAL_PI")
  .required();
const kind = Joi.string().valid("ROUTING", "RADIO").required();

export const engineSchemas = {
  engineRegister: Joi.object({
    engineId,
    kind,
    hosting,
    control: Joi.string().valid("GCP", "AGENT").required(),
    nodeId: Joi.string().pattern(/^[a-z0-9-]{3,60}$/).allow(null, "").optional(),
    url: strOpt(),
    service: strOpt(),
    region: strOpt(),
    image: strOpt(),
    version: strOpt(),
    model: strOpt(),
    capabilities: Joi.array().items(Joi.string()).optional(),
  }),
  engineDeregister: Joi.object({engineId}),
  nodeRegister: Joi.object({
    nodeId,
    label: Joi.string().trim().max(120).optional(),
    hosting: hosting.optional(),
    secret: Joi.string().min(32).max(256).required(),
    agentVersion: Joi.string().trim().max(40).optional(),
    capabilities: Joi.array().items(Joi.string()).optional(),
    metrics: Joi.object().unknown(true).optional(),
    engines: Joi.array()
      .items(
        Joi.object({
          engineId,
          kind,
          model: strOpt(),
          version: strOpt(),
        }),
      )
      .max(10)
      .optional(),
  }),
  nodeDeregister: Joi.object({
    nodeId,
    secret: Joi.string().min(32).max(256).required(),
  }),
  nodeHeartbeat: Joi.object({
    nodeId,
    secret: Joi.string().min(32).max(256).required(),
    agentVersion: Joi.string().trim().max(40).optional(),
    metrics: Joi.object().unknown(true).optional(),
  }),
  nodeCommandClaim: Joi.object({
    nodeId,
    secret: Joi.string().min(32).max(256).required(),
  }),
  nodeCommandResult: Joi.object({
    nodeId,
    secret: Joi.string().min(32).max(256).required(),
    commandId: Joi.string().required(),
    result: Joi.object().unknown(true).allow(null).optional(),
    error: Joi.string().max(2000).allow(null, "").optional(),
  }),
  adminEngineOverview: emptyBody(),
  adminEngineNode: Joi.object({nodeId: nodeId.required()}),
  adminEngineCommand: Joi.object({
    engineId,
    action: Joi.string().max(60).required(),
    payload: Joi.object().unknown(true).optional(),
  }),
  adminEngineCommands: Joi.object({engineId: engineId.required()}),
  adminEngineLogs: Joi.object({
    engineId,
    service: Joi.string().max(40).optional(),
    lines: Joi.number().integer().min(1).max(2000).optional(),
    since: Joi.string().max(20).optional(),
    severity: Joi.string().max(20).allow("").optional(),
  }),
  adminEngineLogDownload: Joi.object({logId: Joi.string().required()}),
  adminEngineLogList: Joi.object({engineId: engineId.required()}),
  adminRoutingRefresh: emptyBody(),
  adminRoutingRestart: emptyBody(),
  adminRoutingSync: emptyBody(),
  adminRoutingCacheClear: emptyBody(),
  adminRoutingLogs: Joi.object({
    lines: Joi.number().integer().min(1).max(1000).optional(),
    severity: Joi.string().max(20).allow("").optional(),
  }),
  adminRoutingSmoke: Joi.object({
    url: Joi.string().uri().max(500).allow("").optional(),
  }),
};
