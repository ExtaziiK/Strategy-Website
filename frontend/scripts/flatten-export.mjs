// Static export fix-up (Next 16): segment payloads are written as nested files such as
//   strategy/new/__next.strategy/new/__PAGE__.txt
// but the client prefetches them with dots instead of slashes:
//   strategy/new/__next.strategy.new.__PAGE__.txt
// A static host then answers 404 and every navigation falls back to a full page load.
// This adds a copy of each nested payload under the dotted name. Usage: node scripts/flatten-export.mjs out
import fs from "node:fs";
import path from "node:path";

const root = process.argv[2] ?? "out";
let added = 0;

function filesUnder(dir, prefix = "") {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
    return entry.isDirectory() ? filesUnder(path.join(dir, entry.name), rel) : [rel];
  });
}

function visit(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const full = path.join(dir, entry.name);
    if (entry.name.startsWith("__next.")) {
      for (const rel of filesUnder(full)) {
        const alias = path.join(dir, `${entry.name}.${rel.replaceAll("/", ".")}`);
        if (!fs.existsSync(alias)) {
          fs.copyFileSync(path.join(full, rel), alias);
          added += 1;
        }
      }
    } else {
      visit(full);
    }
  }
}

if (!fs.existsSync(root)) {
  console.error(`flatten-export: ${root} does not exist (run the static build first)`);
  process.exit(1);
}
visit(root);
console.log(`flatten-export: added ${added} payload alias${added === 1 ? "" : "es"}`);
