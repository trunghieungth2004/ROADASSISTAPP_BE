import {NextFunction, Request, Response} from "express";

export const requireRadioIdentity = (
  req: Request,
  res: Response,
  next: NextFunction,
): void => {
  const secret = req.header("X-Radio-Secret") ?? "";
  const expected = process.env.RADIO_INGEST_SECRET ?? "";
  if (secret === "" || expected === "" || secret !== expected) {
    res.status(403).json({
      statusCode: 403,
      status: "ERROR",
      message: "Forbidden",
    });
    return;
  }
  next();
};
