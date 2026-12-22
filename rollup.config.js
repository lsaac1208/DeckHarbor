import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import deckyPlugin from "@decky/rollup";

function computeFrontendBuildId() {
  const hash = crypto.createHash("sha256");
  const root = process.cwd();
  const walk = dir => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (entry.isFile()) {
        hash.update(path.relative(root, full));
        hash.update("\0");
        hash.update(fs.readFileSync(full));
        hash.update("\n");
      }
    }
  };
  for (const rel of ["package.json", "tsconfig.json", "plugin.json"]) {
    const p = path.join(root, rel);
    if (fs.existsSync(p)) {
      hash.update(rel);
      hash.update("\0");
      hash.update(fs.readFileSync(p));
      hash.update("\n");
    }
  }
  const srcDir = path.join(root, "src");
  if (fs.existsSync(srcDir)) walk(srcDir);
  return hash.digest("hex").slice(0, 12);
}

const frontendBuildId = computeFrontendBuildId();

const config = deckyPlugin({});
// Decky cache-busts index.js on reload. Keep all plugin code in that entry so
// partial updates and cached child modules cannot mix different releases.
config.output.inlineDynamicImports = true;
config.output.sourcemap = false;
config.plugins.push({
  name: "embed-frontend-build-id",
  renderChunk(code) {
    if (!code.includes("__DECKHARBOR_FRONTEND_BUILD__")) return null;
    return {
      code: code.replaceAll("__DECKHARBOR_FRONTEND_BUILD__", frontendBuildId),
      map: null,
    };
  },
});
config.plugins.push({
  name: "check-decky-entry",
  generateBundle(_options, bundle) {
    const chunks = Object.values(bundle).filter(item => item.type === "chunk");
    if (chunks.length !== 1 || chunks[0].fileName !== "index.js" ||
        chunks[0].imports.length || chunks[0].dynamicImports.length) {
      this.error("Decky frontend must be a self-contained dist/index.js");
    }
    this.emitFile({
      type: "asset",
      fileName: "frontend_build.json",
      source: JSON.stringify({ frontend_build_id: frontendBuildId }, null, 2),
    });
  },
});
export default config;
