import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import ts from "typescript";

const sourcePath = path.resolve(
  process.cwd(),
  "features/testlab/legacy/components/reports/category-report.tsx",
);
const source = readFileSync(sourcePath, "utf8");

function visitJsx(visit: (node: ts.JsxElement | ts.JsxSelfClosingElement) => void) {
  const ast = ts.createSourceFile(
    sourcePath,
    source,
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX,
  );
  const walk = (node: ts.Node) => {
    if (ts.isJsxElement(node)) visit(node);
    if (ts.isJsxSelfClosingElement(node)) visit(node);
    ts.forEachChild(node, walk);
  };
  walk(ast);
}

test("completed performance runs expose the online report and all four exports", () => {
  assert.match(source, /category === "perf" && run\.has_perf_report/);
  assert.match(
    source,
    /`\/api\/v2\/projects\/\$\{projectId\}\/perf-runs\/\$\{run\.id\}\/report`/,
  );
  assert.match(source, /download=true&format=/);
  for (const format of ["html", "markdown", "json", "csv"]) {
    assert.match(source, new RegExp(`<option value="${format}"`));
  }
  assert.match(source, /aria-label=\{`查看 \$\{run\.identifier\} 性能测试报告`\}/);
});

test("report actions use the shared accessible tooltip instead of native titles", () => {
  assert.match(source, /import \{ Tooltip \} from "@\/shared\/ui\/Tooltip"/);
  visitJsx((node) => {
    const opening = ts.isJsxElement(node) ? node.openingElement : node;
    if (!["a", "button"].includes(opening.tagName.getText())) return;
    assert.equal(
      opening.attributes.properties.some(
        (property) => ts.isJsxAttribute(property) && property.name.getText() === "title",
      ),
      false,
    );
  });
});

test("narrow report rows stack without breaking counters into vertical characters", () => {
  assert.match(source, /flex flex-col gap-4 p-4 xl:flex-row xl:items-center/);
  assert.match(source, /flex-wrap items-center gap-x-2 gap-y-1/);
  assert.match(source, /shrink-0 items-center gap-1 whitespace-nowrap text-green-600/);
  assert.match(source, /shrink-0 items-center gap-1 whitespace-nowrap text-red-600/);
  assert.match(source, /flex flex-wrap items-center gap-2 xl:shrink-0/);
});
