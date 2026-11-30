import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { PressureHostManager } from "@/features/testlab/legacy/components/perf/pressure-host-manager";

vi.mock("@/features/testlab/legacy/lib/api/perf-workers", () => ({
  listPerfWorkers: vi.fn(async () => ({ total: 0, items: [] })),
  createPerfWorker: vi.fn(), updatePerfWorker: vi.fn(), deletePerfWorker: vi.fn(),
  testPerfWorker: vi.fn(),
}));

it("keeps four minimal fields and toggles password visibility without submitting", async () => {
  await act(async () => { render(<PressureHostManager projectId="PR-1" onChanged={vi.fn()} />); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "压测机" })); });
  await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "添加压测机" })); });
  const password = await screen.findByLabelText("密码 *", { selector: "input" });
  expect(password).toHaveAttribute("type", "password");
  const show = screen.getByRole("button", { name: "显示密码" });
  await act(async () => { fireEvent.click(show); });
  expect(password).toHaveAttribute("type", "text");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "隐藏密码" })); });
  expect(password).toHaveAttribute("type", "password");
  expect(screen.queryByLabelText("SSH 端口")).not.toBeInTheDocument();
  expect(screen.queryByLabelText(/私钥/)).not.toBeInTheDocument();
});
