import {Request, Response} from "express";
import * as flagService from "../service/flagService";
import {sendSuccess, handleServiceError} from "../utils/response";
import {AuthedRequest} from "../middleware/auth";

const createFlag = async (req: Request, res: Response) => {
  try {
    const {uid: userId} = req as AuthedRequest;
    const {
      type,
      severity,
      lat,
      lng,
      note,
      radiusMeters,
      photoUrls,
      ttlMinutes,
    } = req.body;
    const result = await flagService.createFlag({
      userId,
      type,
      severity,
      lat,
      lng,
      note,
      radiusMeters,
      photoUrls,
      ttlMinutes,
    });
    sendSuccess(res, result, {message: "Flag submitted", statusCode: 201});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const confirmFlag = async (req: Request, res: Response) => {
  try {
    const {uid: userId} = req as AuthedRequest;
    const {flagId} = req.body;
    const result = await flagService.confirmFlag(flagId, userId);
    if (!result) {
      sendSuccess(res, null, {message: "Flag not found", statusCode: 404});
      return;
    }
    sendSuccess(res, result, {message: "Flag vote recorded"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const denyFlag = async (req: Request, res: Response) => {
  try {
    const {uid: userId} = req as AuthedRequest;
    const {flagId} = req.body;
    const result = await flagService.denyFlag(flagId, userId);
    if (!result) {
      sendSuccess(res, null, {message: "Flag not found", statusCode: 404});
      return;
    }
    sendSuccess(res, result, {message: "Flag denial recorded"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const getNear = async (req: Request, res: Response) => {
  try {
    const {uid: userId} = req as AuthedRequest;
    const {lat, lng} = req.body;
    const radiusMeters = req.body.radiusMeters ?? 2000;
    const result = await flagService.getNear({
      lat,
      lng,
      radiusMeters,
      requesterUid: userId,
    });
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const getById = async (req: Request, res: Response) => {
  try {
    const {uid: userId} = req as AuthedRequest;
    const {flagId} = req.body;
    const result = await flagService.getById(flagId, userId);
    if (!result) {
      sendSuccess(res, null, {message: "Flag not found", statusCode: 404});
      return;
    }
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const getMine = async (req: Request, res: Response) => {
  try {
    const {uid: userId} = req as AuthedRequest;
    const result = await flagService.getMine(userId);
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const getAllFlags = async (_req: Request, res: Response) => {
  try {
    const result = await flagService.getAllFlags();
    sendSuccess(res, result);
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const moderateFlag = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const {flagId, status} = req.body;
    const result = await flagService.moderateFlag({
      adminUid: uid,
      flagId,
      status,
    });
    sendSuccess(res, result, {message: "Flag moderated"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const unflagFlag = async (req: Request, res: Response) => {
  try {
    const {uid: userId} = req as AuthedRequest;
    const {flagId} = req.body;
    const result = await flagService.unflagFlag({flagId, userId});
    if (!result) {
      sendSuccess(res, null, {message: "Flag not found", statusCode: 404});
      return;
    }
    sendSuccess(res, result, {message: "Flag removed"});
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

const expireFlags = async (req: Request, res: Response) => {
  try {
    const {uid} = req as AuthedRequest;
    const count = await flagService.expireFlags(uid);
    sendSuccess(
      res,
      {expired: count},
      {message: "Expired flags processed"},
    );
  } catch (error) {
    handleServiceError(res, error as Error);
  }
};

export {
  createFlag,
  confirmFlag,
  denyFlag,
  getNear,
  getById,
  getMine,
  getAllFlags,
  moderateFlag,
  unflagFlag,
  expireFlags,
};
