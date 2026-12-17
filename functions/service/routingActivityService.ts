import * as routingActivityRepository from
  "../repository/routingActivityRepository";
import {ForbiddenError} from "../utils/errors";

const recent = async (
  secret: string,
): Promise<{routes: Record<string, unknown>[]}> => {
  const expected = (process.env.ROUTING_TUI_SECRET ?? "").trim();
  if (!expected || !secret || secret !== expected) {
    throw new ForbiddenError("Invalid routing TUI secret");
  }
  return {routes: await routingActivityRepository.listRecent()};
};

export {recent};
