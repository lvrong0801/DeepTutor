import fs from "node:fs";
import { expect, it } from "vitest";

const source = fs.readFileSync(
  "features/testlab/legacy/components/api-tests/api-parse-dialog.tsx",
  "utf8",
);

it("accepts Markdown files and routes them through AI preview rather than JSON parsing", () => {
  expect(source).toContain('const SUPPORTED_EXTS = [".json", ".yaml", ".yml", ".docx", ".pdf", ".md"]');
  expect(source).toContain('accept=".json,.yaml,.yml,.docx,.pdf,.md,text/markdown"');
  expect(source).toContain('[".docx", ".pdf", ".md"].includes(fileExt)');
  expect(source).toContain('/\\.(docx|pdf|md)$/i.test(selectedFile.name)');
  // .md 必须进入上面的 preview-api-doc-file 提前 return，不能落到 JSON.parse。
  const previewBranch = source.indexOf('[".docx", ".pdf", ".md"].includes(fileExt)');
  const jsonParse = source.indexOf("JSON.parse(await selectedFile!.text())");
  expect(previewBranch).toBeGreaterThan(-1);
  expect(jsonParse).toBeGreaterThan(previewBranch);
  expect(source.slice(previewBranch, jsonParse)).toContain("setCurrentStep(\"preview\")");
  expect(source.slice(previewBranch, jsonParse)).toContain("return;");
});

it("labels Markdown as a supported API document format", () => {
  expect(source).toContain("• Markdown 接口文档 (.md)");
  expect(source).toContain("Word/PDF/Markdown 文档由 AI 提取接口信息");
  expect(source).toContain("Word、PDF、Markdown 接口文档");
});
