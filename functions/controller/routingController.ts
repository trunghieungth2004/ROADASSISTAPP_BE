import {Request, Response} from "express";
import * as routingService from "../service/routingService";
import {sendSuccess, handleServiceError} from "../utils/response";
import {AuthedRequest} from "../middleware/auth";

const getRoute = async (req: Request, res: Response) => {
  try {
    const {uid: userId} = req as AuthedRequest;
    const {originLat, originLng, destLat, destLng, stops, width,
      vehicleType, mode, avoidHotspots, avoidTolls, includeTolls} = req.body;
    const result = await routingService.getRoute({
      userId,
      originLat,
      originLng,
      destLat,
      destLng,
      stops,
      width,
      vehicleType,
      mode,
      avoidHotspots,
      avoidTolls,
      includeTolls,
    });
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const getTollQuote = async (req: Request, res: Response) => {
  try {
    const {originLat, originLng, destLat, destLng, stops, geometry,
      vehicleType, mode, avoidTolls} = req.body;
    const result = await routingService.quoteTolls({
      originLat,
      originLng,
      destLat,
      destLng,
      stops,
      geometry,
      vehicleType,
      mode,
      avoidTolls,
    });
    sendSuccess(res, {tolls: result});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const sweepRoutes = async (_req: Request, res: Response) => {
  try {
    const count = await routingService.sweepActiveRoutes();
    sendSuccess(
      res,
      {expired: count},
      {message: "Expired routes removed"},
    );
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

export {getRoute, getTollQuote, sweepRoutes};
