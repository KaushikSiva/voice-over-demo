import { cp, mkdir, readdir, rm, stat, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import path from "node:path";

const root = process.cwd();
const dist = path.join(root, "dist");

await rm(dist, { recursive: true, force: true });
await mkdir(dist, { recursive: true });

async function copyClean(source, target) {
  const stats = await stat(source);
  const name = path.basename(source);
  if (name === "__pycache__" || name === ".pytest_cache" || name === ".DS_Store" || name.endsWith(".pyc")) {
    return;
  }
  if (stats.isDirectory()) {
    await mkdir(target, { recursive: true });
    const entries = await readdir(source);
    for (const entry of entries) {
      await copyClean(path.join(source, entry), path.join(target, entry));
    }
    return;
  }
  await cp(source, target);
}

await cp(path.join(root, "static", "index.html"), path.join(dist, "index.html"));
await copyClean(path.join(root, "static"), path.join(dist, "static"));
await copyClean(path.join(root, "cloud-functions"), path.join(dist, "cloud-functions"));
await copyClean(path.join(root, "edge-functions"), path.join(dist, "edge-functions"));
await cp(path.join(root, "edgeone.json"), path.join(dist, "edgeone.json"));

const packageForDist = {
  name: "voice-over-demo-edgeone-output",
  version: "0.1.0",
  private: true,
};

await writeFile(path.join(dist, "package.json"), `${JSON.stringify(packageForDist, null, 2)}\n`);

if (existsSync(path.join(root, ".env.example"))) {
  await cp(path.join(root, ".env.example"), path.join(dist, ".env.example"));
}

console.log("Built EdgeOne deploy artifact in dist/");
