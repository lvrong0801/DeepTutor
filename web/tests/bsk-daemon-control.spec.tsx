import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { BskDaemonControl } from "@/features/testlab/legacy/components/web-tests/bsk-daemon-control";

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

vi.mock("@/features/testlab/legacy/providers/LanguageProvider", () => ({
  useLanguage: () => ({ t: (key: string) => key === "webTests.bskDaemonStartTooltip" ? "启动 BrowserSkill 浏览器服务" : key }),
}));

const fetchMock = vi.fn();

function reply(payload: Record<string, unknown>) {
  return Promise.resolve({ ok: true, status: 200, json: async () => payload } as Response);
}

function mockDaemon(payload: Record<string, unknown>) {
  fetchMock.mockImplementation((url: string) => (
    url === "/api/v2/bsk-daemon/runtime-acceptance"
      ? reply({ status: "尚未执行", evidence_file: "data/runtime-acceptance/latest.json" })
      : reply(payload)
  ));
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.mocked(toast.error).mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

it("shows a connected extension and lets a click read it again without starting a daemon", async () => {
  mockDaemon({
    alive: true, ready: true, returncode: 0,
    message: "BrowserSkill daemon 与 Chrome 扩展已就绪",
    stdout: "daemon: UP pid=40060", browsers: [{ instance_id: "3515b865" }],
  });
  render(<BskDaemonControl />);
  const button = await screen.findByRole("button", { name: /已就绪.*点击重试状态查询/ });
  expect(button).toBeEnabled();
  fireEvent.click(button);
  await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === "/api/v2/bsk-daemon/status")).toHaveLength(2));
  expect(fetchMock.mock.calls.filter(([url]) => url === "/api/v2/bsk-daemon/status").every(([url, init]) => (
    url === "/api/v2/bsk-daemon/status" && (!init || !init.method || init.method === "GET")
  ))).toBe(true);
});

it("reports an IPC read failure and retries status, never the start action", async () => {
  mockDaemon({
    alive: true, ready: false, returncode: 2, browsers: [],
    message: "BrowserSkill 已运行，但状态读取失败：IPC access denied",
    status_error: "IPC access denied", stderr: "named pipe: access denied",
  });
  render(<BskDaemonControl />);
  const button = await screen.findByRole("button", { name: /IPC access denied.*点击重试状态查询/ });
  expect(button.getAttribute("aria-label")).toContain("named pipe: access denied");
  fireEvent.click(button);
  await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === "/api/v2/bsk-daemon/status")).toHaveLength(2));
  expect(fetchMock.mock.calls.filter(([url]) => url === "/api/v2/bsk-daemon/status").every(([url]) => url === "/api/v2/bsk-daemon/status")).toBe(true);
  expect(screen.queryByRole("button", { name: /启动 BrowserSkill/ })).toBeNull();
});

it("does not turn an HTTP status failure into a daemon-start button", async () => {
  fetchMock.mockImplementation((url: string) => (
    url === "/api/v2/bsk-daemon/status"
      ? Promise.resolve({ ok: false, status: 502, json: async () => ({}) } as Response)
      : reply({ status: "尚未执行" })
  ));
  render(<BskDaemonControl />);
  const button = await screen.findByRole("button", { name: /状态查询失败.*HTTP 502/ });
  fireEvent.click(button);
  await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === "/api/v2/bsk-daemon/status")).toHaveLength(2));
  expect(fetchMock.mock.calls.filter(([url]) => url === "/api/v2/bsk-daemon/status").every(([url]) => url === "/api/v2/bsk-daemon/status")).toBe(true);
});

it("shows failed real acceptance and retries only through the explicit run endpoint", async () => {
  fetchMock.mockImplementation((url: string, init?: RequestInit) => {
    if (url === "/api/v2/bsk-daemon/runtime-acceptance") {
      return reply({ status: "failed", error: "way/power denied", evidence_file: "data/runtime-acceptance/latest.json" });
    }
    if (url === "/api/v2/bsk-daemon/runtime-acceptance/run" && init?.method === "POST") {
      return reply({ status: "passed", model: "Kimi-K3", run_id: "real-run" });
    }
    return reply({ alive: true, ready: true, returncode: 0, message: "ready", browsers: [] });
  });
  render(<BskDaemonControl />);
  fireEvent.click(await screen.findByRole("button", { name: "运行真实业务验收；仅新建 Agent 任务标签页，不借用用户标签页" }));
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
  expect(fetchMock).toHaveBeenCalledWith("/api/v2/bsk-daemon/runtime-acceptance/run", expect.objectContaining({ method: "POST" }));
});

it("keeps a real failed acceptance visible instead of only a transient toast", async () => {
  fetchMock.mockImplementation((url: string, init?: RequestInit) => {
    if (url === "/api/v2/bsk-daemon/runtime-acceptance") {
      return reply({ status: "failed", error: "browser channel unavailable", evidence_file: "data/runtime-acceptance/latest.json" });
    }
    if (url === "/api/v2/bsk-daemon/runtime-acceptance/run" && init?.method === "POST") {
      return reply({ status: "failed", error: "请查看运行记录", failure_stage: "worker_acceptance_contract" });
    }
    return reply({ alive: true, ready: true, returncode: 0, message: "ready", browsers: [] });
  });
  render(<BskDaemonControl />);
  await screen.findByRole("button", { name: /点击重试状态查询/ });
  fireEvent.click(screen.getByRole("button", { name: "运行真实业务验收；仅新建 Agent 任务标签页，不借用用户标签页" }));
  const result = await screen.findByRole("status");
  expect(result).toHaveTextContent("真实业务验收失败 · worker_acceptance_contract · 请查看运行记录");
  expect(toast.error).toHaveBeenCalledWith("验收请求失败：请查看运行记录");
  expect(screen.getByRole("button", { name: "运行真实业务验收；仅新建 Agent 任务标签页，不借用用户标签页" })).toBeEnabled();
});

it("shows the real pre-execution conflict in a persistent request-result message", async () => {
  fetchMock.mockImplementation((url: string, init?: RequestInit) => {
    if (url === "/api/v2/bsk-daemon/runtime-acceptance/run" && init?.method === "POST") {
      return Promise.resolve({ ok: false, status: 409, json: async () => ({ status: "", detail: "浏览器与扩展尚未就绪，未创建业务验收任务" }) } as Response);
    }
    if (url === "/api/v2/bsk-daemon/runtime-acceptance") return reply({ status: "尚未执行" });
    return reply({ alive: true, ready: true, returncode: 0, message: "ready" });
  });
  render(<BskDaemonControl />);
  await screen.findByRole("button", { name: /点击重试状态查询/ });
  fireEvent.click(screen.getByRole("button", { name: "运行真实业务验收；仅新建 Agent 任务标签页，不借用用户标签页" }));
  expect(await screen.findByRole("status")).toHaveTextContent("请求失败 · 浏览器与扩展尚未就绪，未创建业务验收任务");
});

it("treats an unconfirmed listener as unavailable and retries status, never start", async () => {
  mockDaemon({
    alive: null, ready: false, returncode: 2,
    message: "无法确认 BrowserSkill 状态：PowerShell 监听探测失败（退出码 5）",
    status_error: "PowerShell 监听探测失败（退出码 5）",
  });
  render(<BskDaemonControl />);
  const button = await screen.findByRole("button", { name: /退出码 5.*点击重试状态查询/ });
  fireEvent.click(button);
  await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === "/api/v2/bsk-daemon/status")).toHaveLength(2));
  expect(fetchMock).not.toHaveBeenCalledWith("/api/v2/bsk-daemon/start", expect.anything());
});

it("keeps the start action only for an absent daemon", async () => {
  fetchMock.mockImplementation((url: string, init?: RequestInit) => reply(
    init?.method === "POST"
      ? { action: "start", returncode: 0, ok: true, stdout: "already running" }
      : { alive: false, ready: false, returncode: 1, message: "BrowserSkill 未运行" },
  ));
  render(<BskDaemonControl />);
  const button = await screen.findByRole("button", { name: /启动 BrowserSkill/ });
  fireEvent.click(button);
  await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
    "/api/v2/bsk-daemon/start", expect.objectContaining({ method: "POST" }),
  ));
});

it.each([
  {
    action: {
      action: "start", returncode: 3, ok: false,
      stdout: "detached 启动失败: [WinError 5] 拒绝访问。",
    },
    expected: "WinError 5",
    label: /webTests\.bskDaemonStartFailed.*webTests\.bskDaemonSandboxGuide/,
  },
  {
    action: {
      action: "start", returncode: 4, ok: false,
      stdout: "detached 启动失败: [WinError 5] 拒绝访问。\n后续详情",
    },
    expected: "WinError 5",
    label: /WinError 5/,
  },
])("surfaces daemon startup failures with actionable visible detail", async ({ action, expected, label }) => {
  fetchMock.mockImplementation((url: string, init?: RequestInit) => reply(
    init?.method === "POST"
      ? action
      : url === "/api/v2/bsk-daemon/runtime-acceptance"
        ? { status: "尚未执行" }
        : { alive: false, ready: false, returncode: 1, message: "BrowserSkill 未运行" },
  ));
  render(<BskDaemonControl />);
  fireEvent.click(await screen.findByRole("button", { name: /启动 BrowserSkill/ }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining(
    expected,
  ), { duration: 12_000 }));
  const button = await screen.findByRole("button", { name: label });
  fireEvent.click(button);
  await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === "/api/v2/bsk-daemon/status")).toHaveLength(2));
  expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
});
