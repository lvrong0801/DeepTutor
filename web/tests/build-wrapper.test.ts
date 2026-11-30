import test from "node:test";
import assert from "node:assert/strict";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

// Node's CommonJS test transform rewrites import() into a file-scoped require.
// Resolve source modules from web/ instead of dist/node-tests-*/tests/.
const requireSource = createRequire(path.join(process.cwd(), "package.json"));

// Resolve from the process started in web/, not dist/node-tests-*/tests/.
// `__dirname` moves during compilation; import.meta is unavailable in CommonJS.
const webRoot = process.cwd();
const read = (...parts: string[]) =>
  readFileSync(path.join(webRoot, ...parts), "utf8");

test("npm build routes through the generated-file wrapper", () => {
  const scripts = JSON.parse(read("package.json")).scripts as Record<
    string,
    string
  >;
  assert.equal(scripts.build, "node ./scripts/build.mjs");
});

test("repeat builds rotate generated output before Next writes new artifacts", () => {
  const fixture = mkdtempSync(path.join(tmpdir(), "deeptutor-build-rotate-"));
  const cache = path.join(fixture, ".next-build", "cache", "webpack", "client.pack");
  const previous = path.join(fixture, ".next-build", "standalone", "server.js");
  const quarantine = path.join(fixture, "node_modules", ".cache", "deeptutor-builds");
  try {
    mkdirSync(path.dirname(cache), { recursive: true });
    mkdirSync(path.dirname(previous), { recursive: true });
    writeFileSync(cache, "reusable compiler cache");
    writeFileSync(previous, "previous standalone");
    const { rotateBuildOutput } = requireSource("./scripts/build.mjs") as {
      rotateBuildOutput(webRoot: string, distDir: string, preserveCache: boolean): string;
    };
    const retained = rotateBuildOutput(fixture, ".next-build", false);
    assert.equal(existsSync(path.join(fixture, ".next-build")), false);
    assert.deepEqual(
      readFileSync(path.join(retained, "cache", "webpack", "client.pack"), "utf8"),
      "reusable compiler cache",
    );
    assert.deepEqual(readdirSync(path.join(quarantine, readdirSync(quarantine)[0], "standalone")), ["server.js"]);
  } finally {
    rmSync(fixture, { recursive: true, force: true });
  }
});

test("the build publishes PDF.js decoder assets for standalone deployments", () => {
  const scripts = JSON.parse(read("package.json")).scripts as Record<
    string,
    string
  >;
  assert.equal(scripts.predev, "node ./scripts/copy-pdfjs-assets.mjs");
  assert.equal(scripts["predev:turbo"], "node ./scripts/copy-pdfjs-assets.mjs");

  const source = read("scripts", "copy-pdfjs-assets.mjs");
  assert.match(source, /ASSET_DIRS = \["wasm", "cmaps"\]/);
  assert.match(source, /cpSync\(sourceDir, targetDir, \{ recursive: true \}\)/);

  // The real build may concurrently publish these assets outside the Node runner;
  // avoid racing that global copy operation and assert the inputs it must produce.
  for (const name of [
    "openjpeg.wasm",
    "openjpeg_nowasm_fallback.js",
    "jbig2.wasm",
    "qcms_bg.wasm",
  ]) {
    assert.ok(
      existsSync(path.join(webRoot, "public", "pdfjs", "wasm", name)),
      name,
    );
  }
  // Predefined CMaps back cMapUrl: without them PDF.js drops CID fonts, which
  // is most CJK documents' text. One Adobe-GB1 file is enough of a smoke test.
  for (const name of [
    "Adobe-GB1-UCS2.bcmap",
    "Adobe-Japan1-UCS2.bcmap",
    "Adobe-Korea1-UCS2.bcmap",
  ]) {
    assert.ok(
      existsSync(path.join(webRoot, "public", "pdfjs", "cmaps", name)),
      name,
    );
  }
});

test("the reader gives PDF.js absolute same-origin decoder and CMap URLs", () => {
  const loader = read("lib", "pdfjs-loader.ts");
  const reader = read("components", "reading", "PdfDocumentView.tsx");
  assert.match(loader, /new URL\(PDFJS_WASM_PATH, window\.location\.origin\)/);
  assert.match(loader, /new URL\(PDFJS_CMAP_PATH, window\.location\.origin\)/);
  assert.match(reader, /wasmUrl:\s*pdfjsWasmUrl\(\)/);
  assert.match(reader, /cMapUrl:\s*pdfjsCMapUrl\(\)/);
  assert.match(reader, /cMapPacked:\s*true/);
});

test("the reader loads the legacy PDF.js library and polyfilled worker", () => {
  const loader = read("lib", "pdfjs-loader.ts");
  const worker = read(
    "node_modules",
    "pdfjs-dist",
    "legacy",
    "build",
    "pdf.worker.mjs",
  );
  assert.doesNotMatch(loader, /import\("pdfjs-dist"\)/);
  assert.doesNotMatch(loader, /"pdfjs-dist\/build\//);
  assert.match(loader, /import\("pdfjs-dist\/legacy\/build\/pdf\.mjs"\)/);
  assert.match(loader, /"pdfjs-dist\/legacy\/build\/pdf\.worker\.min\.mjs"/);
  assert.match(worker, /getOrInsertComputed: function getOrInsertComputed\(/);
});

test("the build wrapper restores every generated checked-in input", () => {
  const source = read("scripts", "build.mjs");
  for (const name of ["next-env.d.ts", "tsconfig.json"]) {
    assert.match(
      source,
      new RegExp(`path\\.join\\(webRoot, "${name}"\\)`),
      `wrapper must snapshot ${name}`,
    );
  }
  assert.match(
    source,
    /restoreAll\(snapshots\)/,
    "wrapper must restore snapshots",
  );
  assert.match(
    source,
    /stdio: "inherit"/,
    "wrapper must preserve Next build diagnostics",
  );
  assert.match(
    source,
    /\[nextBin, "build", "--webpack", \.\.\.process\.argv\.slice\(2\)\]/,
    "source production builds must use Webpack so Next emits standalone/server.js",
  );
  assert.match(
    source,
    /restore\(buildTsconfigPath, configureTypeIncludes\(tsconfig\[1\], distDir\)\)/,
    "the build must isolate generated route types to its active dist directory",
  );
  assert.match(
    source,
    /DEEPTUTOR_NEXT_TSCONFIG:\s*path\.basename\(buildTsconfigPath\)/,
    "Next must consume the process-local build config rather than shared tsconfig.json",
  );
  assert.match(
    source,
    /finally\s*{\s*if \(buildTsconfigPath\) rmSync/,
    "generated inputs must be restored even when the build fails",
  );
});

test("ordinary builds never share Next's output with the frontend runtime", () => {
  const defaultConfig = requireSource("./next.config.js") as {
    distDir: string;
    output: string;
    cleanDistDir: boolean;
  };
  assert.equal(defaultConfig.distDir, ".next-build");
  assert.equal(defaultConfig.output, "standalone");
  assert.equal(
    defaultConfig.cleanDistDir,
    false,
    "the wrapper must rotate old output rather than recursively unlink it",
  );
  assert.match(
    read("scripts", "build.mjs"),
    /renameSync\(distRoot, quarantineRoot\)/,
    "old output must be moved aside as one directory before spawning Next",
  );
  assert.match(
    read("scripts", "build-dist-defaults.cjs"),
    /DEFAULT_DEVELOPMENT_DIST_DIR\s*=\s*"\.next"/,
  );
  assert.match(read("next.config.js"), /NEXT_RUNTIME_DEV === "1"/);
  assert.match(read("scripts", "dev.mjs"), /NEXT_RUNTIME_DEV:\s*"1"/);
  assert.match(
    read("scripts", "build.mjs"),
    /DEEPTUTOR_NEXT_DIST_DIR\s*\|\|\s*DEFAULT_PRODUCTION_DIST_DIR/,
  );
  assert.match(
    read("scripts", "build-dist-defaults.cjs"),
    /DEFAULT_PRODUCTION_DIST_DIR\s*=\s*"\.next-build"/,
  );
  assert.match(
    read("scripts", "build.mjs"),
    /if \(distDir === "\.next-web"\)/,
    "Next must never clean the frontend runtime directory",
  );
  assert.match(
    read("scripts", "build.mjs"),
    /DEEPTUTOR_NEXT_DIST_DIR:\s*distDir/,
    "webpack must receive the same isolated distDir selected by the wrapper",
  );
  assert.doesNotMatch(
    read("scripts", "build.mjs"),
    /prepare_standalone_runtime|\.next-web.*copy|copy.*\.next-web/,
    "ordinary builds must not modify the running frontend directory",
  );
});

test("a standalone build carries client chunks and public assets with a custom dist directory", () => {
  const fixture = mkdtempSync(path.join(tmpdir(), "deeptutor-standalone-"));
  const distDir = ".next-standalone-repro";
  const distRoot = path.join(fixture, distDir);
  const standalone = path.join(distRoot, "standalone");
  try {
    mkdirSync(path.join(distRoot, "static", "chunks"), { recursive: true });
    mkdirSync(path.join(fixture, "public", "images"), { recursive: true });
    const activePdfAssets = path.join(fixture, "public", "pdfjs", "cmaps");
    const archivedPdfAssets = path.join(
      fixture, "public", "pdfjs", ".stale-cmaps-previous", "nested",
    );
    const failedPdfAssets = path.join(
      fixture, "public", "pdfjs", ".failed-wasm-build", "nested",
    );
    mkdirSync(activePdfAssets, { recursive: true });
    mkdirSync(archivedPdfAssets, { recursive: true });
    mkdirSync(failedPdfAssets, { recursive: true });
    mkdirSync(path.join(fixture, "public", "pdfjs-other", ".stale-cmaps-user"), { recursive: true });
    mkdirSync(standalone, { recursive: true });
    writeFileSync(path.join(standalone, "server.js"), "// server");
    writeFileSync(path.join(distRoot, "static", "chunks", "app.js"), "// client");
    writeFileSync(path.join(fixture, "public", "images", "logo.svg"), "<svg />");
    writeFileSync(path.join(activePdfAssets, "Adobe-GB1-UCS2.bcmap"), "active");
    writeFileSync(path.join(archivedPdfAssets, "obsolete.bcmap"), "archived");
    writeFileSync(path.join(failedPdfAssets, "quarantined.wasm"), "failed build backup");
    writeFileSync(path.join(fixture, "public", "pdfjs-other", ".stale-cmaps-user", "keep.txt"), "user");

    const moduleUrl = pathToFileURL(
      path.join(webRoot, "scripts", "build.mjs"),
    ).href;
    const result = spawnSync(
      process.execPath,
      [
        "--input-type=module",
        "-e",
        `import { packageStandaloneAssets } from ${JSON.stringify(moduleUrl)};
packageStandaloneAssets(process.argv[1], process.argv[2]);`,
        fixture,
        distDir,
      ],
      { cwd: webRoot, encoding: "utf8" },
    );
    assert.equal(result.status, 0, result.stderr);
    assert.equal(
      readFileSync(
        path.join(standalone, distDir, "static", "chunks", "app.js"),
        "utf8",
      ),
      "// client",
    );
    assert.equal(
      readFileSync(
        path.join(standalone, "public", "images", "logo.svg"),
        "utf8",
      ),
      "<svg />",
    );
    assert.equal(
      readFileSync(path.join(standalone, "public", "pdfjs", "cmaps", "Adobe-GB1-UCS2.bcmap"), "utf8"),
      "active",
    );
    assert.equal(
      existsSync(path.join(standalone, "public", "pdfjs", ".stale-cmaps-previous")),
      false,
      "historical PDF.js refresh archives must not recursively enter the standalone bundle",
    );
    assert.equal(
      existsSync(path.join(standalone, "public", "pdfjs", ".failed-wasm-build")),
      false,
      "failed PDF.js build backups must not recursively enter the standalone bundle",
    );
    assert.equal(
      readFileSync(path.join(standalone, "public", "pdfjs-other", ".stale-cmaps-user", "keep.txt"), "utf8"),
      "user",
    );
    assert.equal(
      readFileSync(path.join(archivedPdfAssets, "obsolete.bcmap"), "utf8"),
      "archived",
      "packaging must not delete any existing public files",
    );
    assert.equal(
      readFileSync(path.join(failedPdfAssets, "quarantined.wasm"), "utf8"),
      "failed build backup",
      "packaging must retain the quarantined source assets",
    );
  } finally {
    rmSync(fixture, { recursive: true, force: true });
  }
});

test("the standalone bundle is rooted where the Python launcher expects it", () => {
  const source = read("next.config.js");
  assert.match(source, /output:\s*"standalone"/);
  assert.match(source, /outputFileTracingRoot:\s*__dirname/);
  assert.match(source, /tsconfigPath:\s*process\.env\.DEEPTUTOR_NEXT_TSCONFIG/);
});
