import Joi from "joi";
import {strOpt} from "./primitives";

export const radioSchemas = {
  radioExtract: Joi.object({
    source: Joi.object({
      station: strOpt(),
      frequency: strOpt(),
      heardAt: strOpt(),
      segment: strOpt(),
    }).unknown(true).required(),
    transcript: Joi.string().max(4000).required(),
    candidates: Joi.array()
      .items(
        Joi.object({
          id: Joi.string().max(160).allow(null, "").optional(),
          name: Joi.string().max(200).required(),
          aliases: Joi.array().items(Joi.string().max(200)).max(20).optional(),
          lat: Joi.number().min(-90).max(90).required(),
          lng: Joi.number().min(-180).max(180).required(),
          kind: Joi.string().max(40).allow(null, "").optional(),
          entityIds: Joi.array()
            .items(Joi.string().max(160))
            .max(120)
            .optional(),
          componentIds: Joi.array()
            .items(Joi.string().max(200))
            .max(120)
            .optional(),
          componentScopes: Joi.array()
            .items(
              Joi.array()
                .items(Joi.string().max(40))
                .max(10),
            )
            .max(120)
            .optional(),
          trafficRelevant: Joi.boolean().optional(),
          points: Joi.array()
            .items(
              Joi.array()
                .items(Joi.number())
                .length(2),
            )
            .max(100)
            .optional(),
          components: Joi.array()
            .items(
              Joi.array()
                .items(
                  Joi.array()
                    .items(Joi.number())
                    .length(2),
                )
                .max(100),
            )
            .max(60)
            .optional(),
          ambiguous: Joi.boolean().optional(),
          generic: Joi.boolean().optional(),
          inHcmc: Joi.boolean().optional(),
          manual: Joi.boolean().optional(),
          componentCount: Joi.number().integer().min(0).max(1000).optional(),
          componentSpanMeters: Joi.number().min(0).max(500000).optional(),
        }),
      )
      .max(50)
      .optional(),
  }),
  radioGeocode: Joi.object({
    query: Joi.string().trim().min(2).max(300).required(),
    language: Joi.string().trim().length(2).optional(),
  }),
  radioPublish: Joi.object({
    source: Joi.object({
      station: strOpt(),
      frequency: strOpt(),
      heardAt: strOpt(),
      segment: strOpt(),
    }).unknown(true).required(),
    transcript: Joi.string().max(4000).allow("").optional(),
    repeat: Joi.boolean().optional(),
    incidents: Joi.array()
      .items(
        Joi.object({
          type: Joi.string()
            .valid(
              "FLOOD",
              "ACCIDENT",
              "OBSTRUCTION",
              "CONGESTION",
            )
            .required(),
          severity: Joi.string()
            .valid("LOW", "MEDIUM", "HIGH")
            .optional(),
          lat: Joi.number().min(-90).max(90).required(),
          lng: Joi.number().min(-180).max(180).required(),
          confidence: Joi.number().min(0).max(1).required(),
          cleared: Joi.boolean().default(false),
          quote: Joi.string().max(500).allow("").optional(),
          matchedLabel: Joi.string().max(200).allow(null, "").optional(),
          kind: Joi.string().max(40).allow(null, "").optional(),
          locationPrecision: Joi.string()
            .max(40)
            .allow(null, "")
            .optional(),
          entityId: Joi.string().max(160).allow(null, "").optional(),
          componentId: Joi.string().max(200).allow(null, "").optional(),
          trafficRelevant: Joi.boolean().optional(),
          resolverVersion: Joi.number().integer().min(1).max(10).optional(),
          matchMethod: Joi.string().max(40).allow(null, "").optional(),
          matchScore: Joi.number().min(0).max(1000).optional(),
          matchMargin: Joi.number().min(0).max(1000).optional(),
          collisionCount: Joi.number().integer().min(0).max(100000).optional(),
          radiusMeters: Joi.number().min(25).max(3000).optional(),
        }),
      )
      .min(1)
      .max(20)
      .required(),
  }),
};
