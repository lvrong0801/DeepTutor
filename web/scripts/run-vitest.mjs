import { realpathSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

// On Windows a relative CLI entry can preserve a lowercase drive letter.
// Node then loads that relative module graph separately from Vite's canonical
// absolute-path graph, splitting Vitest's module-scoped runner context.
const cliPath = realpathSync(
  fileURLToPath(new URL("../node_modules/vitest/vitest.mjs", import.meta.url)),
).replace(/^([a-zA-Z])(?=:)/, (drive) => drive.toUpperCase());

const canonicalDrivePath = (filePath) =>
  filePath.replace(/^([a-zA-Z])(?=:)/, (drive) => drive.toUpperCase());
const webRoot = canonicalDrivePath(resolve(dirname(cliPath), "../.."));

// Keep the inherited default working directory unchanged; the project root is
// explicit so npm --prefix and a lowercase shell cwd resolve to the same graph.
process.argv.splice(1, 1, "vitest");
process.argv.push("--root", webRoot);
await import(pathToFileURL(cliPath).href);
