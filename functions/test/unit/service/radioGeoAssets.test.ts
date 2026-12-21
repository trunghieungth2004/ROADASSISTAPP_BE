import * as fs from "fs";
import * as path from "path";
import {createHash} from "crypto";

const ROOT = path.resolve(__dirname, "../../../..");

const digest = (file: string): string =>
  createHash("sha256").update(fs.readFileSync(file)).digest("hex");

describe("radio geo assets", () => {
  it("keeps the backend and radio boundary copies identical", () => {
    const backend = path.join(
      ROOT,
      "functions/service/radio/data/hcmc_boundary.json",
    );
    const radio = path.join(
      ROOT,
      "infra/radio/data/hcmc_boundary.json",
    );
    expect(digest(backend)).toBe(digest(radio));
  });

  it("does not ship the legacy segment index", () => {
    const file = path.join(
      ROOT,
      "functions/service/radio/data/segment_index.json",
    );
    expect(fs.existsSync(file)).toBe(false);
  });
});
