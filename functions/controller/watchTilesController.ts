import {Request, Response} from "express";
import {
  WatchTilesError,
  fetchWatchTile,
  fetchWatchTilesManifest,
  parseTileRequest,
} from "../utils/watchTiles";

const sendError = (res: Response, statusCode: number, message: string): void => {
  res.status(statusCode).json({
    statusCode,
    status: "ERROR",
    message,
  });
};

const getManifest = async (_req: Request, res: Response): Promise<void> => {
  try {
    const manifest = await fetchWatchTilesManifest();
    res.set("Cache-Control", "public, max-age=300");
    res.status(200).json(manifest);
  } catch (error) {
    if (error instanceof WatchTilesError) {
      sendError(res, error.statusCode, error.message);
      return;
    }
    sendError(res, 502, "Watch tiles manifest unavailable");
  }
};

const getTile = async (req: Request, res: Response): Promise<void> => {
  const parsed = parseTileRequest(
    req.params.theme,
    req.params.z,
    req.params.x,
    req.params.y,
  );
  if (!parsed) {
    sendError(res, 400, "Invalid watch tile request");
    return;
  }
  try {
    const tile = await fetchWatchTile(parsed.theme, parsed.z, parsed.x, parsed.y);
    if (!tile) {
      sendError(res, 404, "Watch tile not found");
      return;
    }
    res.set("Content-Type", tile.contentType);
    res.set("Cache-Control", "public, max-age=86400");
    res.status(200).send(tile.data);
  } catch (error) {
    if (error instanceof WatchTilesError) {
      sendError(res, error.statusCode, error.message);
      return;
    }
    sendError(res, 502, "Watch tile unavailable");
  }
};

export {getManifest, getTile};
