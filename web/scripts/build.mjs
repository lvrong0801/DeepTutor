#!/usr/bin/env node

import { spawn, spawnSync } from "node:child_process";
import {
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { DEFAULT_PRODUCTION_DIST_DIR } from "./build-dist-defaults.cjs";
import { configureTypeIncludes } from "./next-type-includes.mjs";
import { copyPdfjsAssets } from "./copy-pdfjs-assets.mjs";

const webRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);
const nextBin = path.join(
  webRoot,
  "node_modules",
  "next",
  "dist",
  "bin",
  "next",
);

// Next 16 rewrites these checked-in generated inputs when it type-checks. The
// launcher used to repair them only after `npm run build` returned; moving the
// restore here also protects direct `npm run build` invocations.
const generatedPaths = [
  path.join(webRoot, "next-env.d.ts"),
  path.join(webRoot, "tsconfig.json"),
];

function snapshot(path) {
  return readFileSync(path, "utf8");
}

function restore(path, contents) {
  writeFileSync(path, contents, "utf8");
}

function restoreAll(snapshots) {
  for (const [path, contents] of snapshots) restore(path, contents);
}

function prepareBuildTsconfig(snapshots, distDir) {
  const tsconfigPath = path.join(webRoot, "tsconfig.json");
  const tsconfig = snapshots.find(([filePath]) => filePath === tsconfigPath);
  if (!tsconfig) return null;
  const buildTsconfigPath = path.join(
    webRoot,
    `tsconfig.deeptutor-build-${process.pid}.json`,
  );
  restore(buildTsconfigPath, configureTypeIncludes(tsconfig[1], distDir));
  return buildTsconfigPath;
}

export function rotateBuildOutput(sourceRoot, distDir, cleanupOldBuild = true) {
  const distRoot = path.resolve(sourceRoot, distDir);
  if (!existsSync(distRoot)) return;
  const tempRoot = path.join(sourceRoot, "node_modules", ".cache", "deeptutor-builds");
  const quarantineRoot = path.join(
    tempRoot,
    `${process.pid}-${Date.now()}-${path.basename(distRoot)}`,
  );
  mkdirSync(tempRoot, { recursive: true });
  // This contains only the previous generated build, never source or user files.
  // It preserves Next's compiler cache with the new build instead of deleting it.
  renameSync(distRoot, quarantineRoot);
  if (!cleanupOldBuild) return quarantineRoot;
  const cleanup = spawn(
    process.execPath,
    [
      "-e",
      "require('node:fs').rmSync(process.argv[1], { recursive: true, force: true })",
      quarantineRoot,
    ],
    {
      cwd: sourceRoot,
      detached: process.platform === "win32",
      env: { TEMP: tempRoot, TMP: tempRoot },
      stdio: "ignore",
    },
  );
  // Temporary generated-output deletion bypasses external per-file delete hooks.
  cleanup.unref();
}

export function packageStandaloneAssets(sourceRoot, distDir) {
  const distRoot = path.resolve(sourceRoot, distDir);
  const standaloneRoot = path.join(distRoot, "standalone");
  const server = path.join(standaloneRoot, "server.js");
  const staticAssets = path.join(distRoot, "static");
  if (!existsSync(server) || !existsSync(staticAssets)) {
    throw new Error(
      `Next build did not produce a complete standalone bundle in ${distRoot}`,
    );
  }

  // Next omits these runtime assets from standalone output (#1424). Keep the
  // active dist directory name so server.js can resolve its own client chunks.
  const standaloneStatic = path.join(standaloneRoot, distDir, "static");
  // Next just assembled this standalone into a fresh build directory. Overwrite
  // the copied files in place instead of recursively cleaning generated assets.
  cpSync(staticAssets, standaloneStatic, { recursive: true });

  const publicAssets = path.join(sourceRoot, "public");
  if (existsSync(publicAssets)) {
    const standalonePublic = path.join(standaloneRoot, "public");
    // Older resource refreshes archived their generated directories inside
    // public/. Keep those archives in place, but never package them again.
    // This also makes an existing checkout build quickly without manual cleanup.
    cpSync(publicAssets, standalonePublic, {
      recursive: true,
      filter: (source) => {
        const relative = path.relative(publicAssets, source);
        if (!relative) return true;
        const [first, second] = relative.split(path.sep);
        return (
          first !== "pdfjs" ||
          second === undefined ||
          ![".stale-", ".failed-"].some((prefix) => second.startsWith(prefix))
        );
      },
    });
  }
}

const snapshots = generatedPaths
  .filter((path) => process.env.DEEPTUTOR_BUILD_SKIP_MISSING !== "1")
  .map((path) => [path, snapshot(path)]);

const isEntry =
  import.meta.url === pathToFileURL(process.argv[1] ?? "").href;
export { restoreAll };

if (isEntry) {
  const distDir = process.env.DEEPTUTOR_NEXT_DIST_DIR || DEFAULT_PRODUCTION_DIST_DIR;
  if (distDir === ".next-web") {
    throw new Error(".next-web is for the frontend server, not Next builds");
  }
  console.log(`[build] standalone build output: ${distDir}`);
  const buildTsconfigPath = prepareBuildTsconfig(snapshots, distDir);
  const isVercel = process.env.VERCEL === "1";
  // Vercel builds into its own published output; never detach directories there.
  if (!isVercel) rotateBuildOutput(webRoot, distDir);
  let result;
  try {
    copyPdfjsAssets();
    // On Vercel (process.env.VERCEL === "1") do NOT force --webpack: the
    // post-build validator expects Turbopack's output layout and fails with
    // ENOENT routes-manifest-deterministic.json otherwise (see issue #1428).
    // Local and Docker builds use the Webpack standalone runtime; Vercel
    // packages its own deployment output.
    const args = isVercel
      ? [nextBin, "build", ...process.argv.slice(2)]
      : [nextBin, "build", "--webpack", ...process.argv.slice(2)];
    result = spawnSync(
      process.execPath,
      args,
      {
        cwd: webRoot,
        stdio: "inherit",
        env: {
          ...process.env,
          // 生产构建与 dev 分目录；显式 DEEPTUTOR_NEXT_DIST_DIR 仍为最高优先级。
          DEEPTUTOR_NEXT_DIST_DIR: distDir,
          ...(buildTsconfigPath
            ? { DEEPTUTOR_NEXT_TSCONFIG: path.basename(buildTsconfigPath) }
            : {}),
        },
      },
    );
  } finally {
    if (buildTsconfigPath) rmSync(buildTsconfigPath, { force: true });
    restoreAll(snapshots);
  }
  if (result.error) {
    console.error(result.error);
    process.exit(1);
  }
  const status = result.status ?? 1;
  if (status === 0 && !isVercel) packageStandaloneAssets(webRoot, distDir);
  process.exit(status);
}
