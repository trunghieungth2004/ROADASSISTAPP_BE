import {Express} from "express";
import {RouteDeps} from "../types/routes";
import * as watchTilesController from "../controller/watchTilesController";

export default (
  app: Express,
  {requireAuth}: RouteDeps,
) => {
  app.get(
    "/map/watch-tiles/manifest",
    requireAuth,
    watchTilesController.getManifest,
  );
  app.get(
    "/map/watch-tiles/:theme/:z/:x/:y",
    requireAuth,
    watchTilesController.getTile,
  );
};
