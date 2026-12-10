import {Request, Response} from "express";
import * as radioService from "../service/radio/radioService";
import * as radioExtractService from "../service/radio/radioExtractService";
import * as mapTilerGeocoder from "../service/radio/mapTilerGeocoder";
import {handleServiceError, sendSuccess} from "../utils/response";

const extract = async (req: Request, res: Response) => {
  try {
    const result = await radioExtractService.extractRadio({
      source: req.body.source,
      transcript: req.body.transcript,
      candidates: req.body.candidates,
    });
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const geocode = async (req: Request, res: Response) => {
  try {
    const result = await mapTilerGeocoder.geocodeLocation(req.body.query, {
      language: req.body.language,
    });
    if (result === null) {
      res.status(404).json({
        statusCode: 404,
        status: "ERROR",
        message: "Location not found",
      });
      return;
    }
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const publish = async (req: Request, res: Response) => {
  try {
    const result = await radioService.publishRadio({
      source: req.body.source,
      transcript: req.body.transcript,
      incidents: req.body.incidents,
      repeat: req.body.repeat === true,
    });
    sendSuccess(res, result, {message: "Radio incidents processed"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

export {extract, geocode, publish};
