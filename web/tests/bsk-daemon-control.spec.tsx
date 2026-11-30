import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { BskDaemonControl } from "@/features/testlab/legacy/components/web-tests/bsk-daemon-control";

vi.mock("@/features/testlab/legacy/providers/LanguageProvider", () => ({
  useLanguage: () => ({ t: (key: string) => key === "webTests.bskDaemonStartTooltip" ? "启动 BrowserSkill 浏览器服务" : key }),
}));

const fetchMock = vi.fn();

function reply(payload: Record<string, unknown>) {
  return Promise.resolve({ ok: true, status: 200, json: async () => payload } as Response);
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

it("shows a connected extension and lets a click read it again without starting a daemon", async () => {
  fetchMock.mockReturnValue(reply({
    alive: true, ready: true, returncode: 0,
    message: "BrowserSkill daemon 与 Chrome 扩展已就绪",
    stdout: "daemon: UP pid=40060", browsers: [{ instance_id: "3515b865" }],
  }));
  render(<BskDaemonControl />);
  const button = await screen.findByRole("button", { name: /已就绪.*点击重试状态查询/ });
  expect(button).toBeEnabled();
  fireEvent.click(button);
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  expect(fetchMock.mock.calls.every(([url, init]) => (
    url === "/api/v2/bsk-daemon/status" && (!init || !init.method || init.method === "GET")
  ))).toBe(true);
});

it("reports an IPC read failure and retries status, never the start action", async () => {
  fetchMock.mockReturnValue(reply({
    alive: true, ready: false, returncode: 2, browsers: [],
    message: "BrowserSkill 已运行，但状态读取失败：IPC access denied",
    status_error: "IPC access denied", stderr: "named pipe: access denied",
  }));
  render(<BskDaemonControl />);
  const button = await screen.findByRole("button", { name: /IPC access denied.*点击重试状态查询/ });
  expect(button.getAttribute("aria-label")).toContain("named pipe: access denied");
  fireEvent.click(button);
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  expect(fetchMock.mock.calls.every(([url]) => url === "/api/v2/bsk-daemon/status")).toBe(true);
  expect(screen.queryByRole("button", { name: /启动 BrowserSkill/ })).toBeNull();
});

it("does not turn an HTTP status failure into a daemon-start button", async () => {
  fetchMock.mockResolvedValue({ ok: false, status: 502, json: async () => ({}) } as Response);
  render(<BskDaemonControl />);
  const button = await screen.findByRole("button", { name: /状态查询失败.*HTTP 502/ });
  fireEvent.click(button);
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  expect(fetchMock.mock.calls.every(([url]) => url === "/api/v2/bsk-daemon/status")).toBe(true);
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
