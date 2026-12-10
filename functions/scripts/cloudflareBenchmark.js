const fs = require("fs");
const path = require("path");
const {
  callCloudflare,
  cloudflareConfig,
} = require("../lib/service/radio/cloudflareExtract.js");

const loadEnv = () => {
  const file = path.join(__dirname, "..", ".env");
  if (!fs.existsSync(file)) return;
  for (const raw of fs.readFileSync(file, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const index = line.indexOf("=");
    if (index < 1) continue;
    const key = line.slice(0, index).trim();
    let value = line.slice(index + 1).trim();
    if (
      (value.startsWith("\"") && value.endsWith("\"")) ||
      (value.startsWith("'") && value.endsWith("'"))
    ) {
      value = value.slice(1, -1);
    }
    if (!(key in process.env)) process.env[key] = value;
  }
};

const readRows = (root) => {
  const rows = [];
  if (!fs.existsSync(root)) return rows;
  for (const folder of fs.readdirSync(root)) {
    const directory = path.join(root, folder);
    if (!fs.statSync(directory).isDirectory()) continue;
    for (const file of fs.readdirSync(directory)) {
      if (!file.endsWith(".jsonl")) continue;
      const body = fs.readFileSync(path.join(directory, file), "utf8");
      for (const line of body.split(/\r?\n/)) {
        if (!line.trim()) continue;
        try {
          const row = JSON.parse(line);
          if (typeof row.text === "string" && row.text.length > 40) {
            rows.push(row);
          }
        } catch {
          continue;
        }
      }
    }
  }
  return rows;
};

const main = async () => {
  loadEnv();
  const config = cloudflareConfig();
  if (!config) {
    console.error("Cloudflare is not configured");
    process.exit(1);
  }
  const argument = process.argv.find((value) => value.startsWith("--samples="));
  const wanted = argument ? Number(argument.split("=")[1]) : 20;
  const root = path.join(
    __dirname,
    "..",
    "..",
    "infra",
    "radio",
    "runtime",
    "transcripts",
  );
  const rows = readRows(root);
  if (rows.length === 0) {
    console.error("no transcripts found");
    process.exit(1);
  }
  const step = Math.max(1, Math.floor(rows.length / wanted));
  const picked = [];
  for (
    let index = rows.length - 1;
    index >= 0 && picked.length < wanted;
    index -= step
  ) {
    picked.push(rows[index]);
  }
  let valid = 0;
  let invalid = 0;
  const times = [];
  const failures = [];
  for (const row of picked) {
    const started = Date.now();
    try {
      await callCloudflare(config, row.text, []);
      valid += 1;
    } catch (error) {
      invalid += 1;
      failures.push(String(error.message || error));
    }
    times.push(Date.now() - started);
  }
  times.sort((left, right) => left - right);
  const percentile = (value) => times.length === 0 ? 0 :
    times[Math.min(times.length - 1, Math.floor(times.length * value))];
  console.log(JSON.stringify({
    samples: picked.length,
    valid,
    invalid,
    validRate: picked.length ?
      Number((valid / picked.length).toFixed(3)) : 0,
    p50ms: percentile(0.5),
    p90ms: percentile(0.9),
    failures: failures.slice(0, 5),
  }, null, 2));
};

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
