import {Express} from "express";
import {RouteDeps} from "../types/routes";
import {requireRadioIdentity} from "../middleware/radioAuth";
import * as radioController from "../controller/radioController";

const mountRadioPublish = (
  app: Express,
  {validate, schemas}: RouteDeps,
) => {
  app.post(
    "/radio/extract",
    requireRadioIdentity,
    validate({body: schemas.radioExtract}),
    radioController.extract,
  );
  app.post(
    "/radio/geocode",
    requireRadioIdentity,
    validate({body: schemas.radioGeocode}),
    radioController.geocode,
  );
  app.post(
    "/radio/publish",
    requireRadioIdentity,
    validate({body: schemas.radioPublish}),
    radioController.publish,
  );
};

export {mountRadioPublish};
export default mountRadioPublish;
