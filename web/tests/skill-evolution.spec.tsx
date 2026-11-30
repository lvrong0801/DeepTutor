import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import SkillEvolutionSection from "@/components/space/SkillEvolutionSection";
import type {
  SkillEvolutionAgent,
  SkillEvolutionCandidateDetail,
} from "@/lib/skills-api";

const api = vi.hoisted(() => ({
  listSkillEvolutionCandidates: vi.fn(),
  getSkillEvolutionCandidate: vi.fn(),
  setSkillEvolutionLearning: vi.fn(),
  evaluateSkillEvolutionCandidate: vi.fn(),
  adoptSkillEvolutionCandidate: vi.fn(),
  rejectSkillEvolutionCandidate: vi.fn(),
  revertSkillEvolution: vi.fn(),
  getSkillEvolutionJob: vi.fn(),
}));

const auth = vi.hoisted(() => ({ isAdmin: true, loading: false }));

vi.mock("@/lib/skills-api", () => api);
vi.mock("@/hooks/useAuthStatus", () => ({ useAuthStatus: () => auth }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values ? `${key} ${JSON.stringify(values)}` : key,
  }),
}));

const candidateId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";

function makeCandidate(
  overrides: Partial<SkillEvolutionCandidateDetail> = {},
): SkillEvolutionCandidateDetail {
  return {
    id: candidateId,
    agent: "api_agent",
    skill_key: "api-helper",
    revision_no: 3,
    operation: "update",
    bundle_sha256: "b".repeat(64),
    status: "draft",
    source_execution_ids: ["execution-17"],
    reason: "Address the failed holdout case",
    diff: "--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1 @@\n-old guidance\n+new guidance\n",
    evaluation_summary: { status: "pending", report: { cases: 2 } },
    created_at: "2026-11-20T00:00:00Z",
    updated_at: "2026-11-20T00:00:00Z",
    content: "# API helper\nUse the revised guidance.",
    files: [{ path: "SKILL.md", size: 48, sha256: "c".repeat(64) }],
    deployment_revision: 4,
    ...overrides,
  };
}

function summary(candidate: SkillEvolutionCandidateDetail) {
  const { content: _content, files: _files, deployment_revision: _deployment, ...item } =
    candidate;
  return item;
}

function policy(): SkillEvolutionAgent {
  return {
    agent: "api_agent",
    label: "API 测试",
    enabled: true,
    revision: 7,
    pending_count: 3,
  };
}

function renderSection() {
  const onPolicyChange = vi.fn();
  const onChanged = vi.fn().mockResolvedValue(undefined);
  render(
    <SkillEvolutionSection
      agent="api_agent"
      agentLabel="API 测试"
      policy={policy()}
      onPolicyChange={onPolicyChange}
      onChanged={onChanged}
    />,
  );
  return { onPolicyChange, onChanged };
}

beforeEach(() => {
  auth.isAdmin = true;
  auth.loading = false;
  for (const mock of Object.values(api)) mock.mockReset();
  const candidate = makeCandidate();
  api.listSkillEvolutionCandidates.mockResolvedValue({ items: [summary(candidate)] });
  api.getSkillEvolutionCandidate.mockResolvedValue(candidate);
  api.setSkillEvolutionLearning.mockResolvedValue({
    agent: "api_agent",
    enabled: false,
    revision: 8,
  });
  api.evaluateSkillEvolutionCandidate.mockResolvedValue({ job_id: "job-7", status: "queued" });
  api.adoptSkillEvolutionCandidate.mockResolvedValue({
    ...summary(candidate),
    status: "adopted",
    deployment_revision: 5,
  });
  api.rejectSkillEvolutionCandidate.mockResolvedValue({
    ...summary(candidate),
    status: "rejected",
  });
  api.revertSkillEvolution.mockResolvedValue({
    agent: "api_agent",
    skill_key: "api-helper",
    target_revision_id: candidateId,
    revision: null,
    deployment_revision: 5,
    file_count: 1,
  });
  api.getSkillEvolutionJob.mockResolvedValue({
    id: "job-7",
    kind: "evaluate",
    agent: "api_agent",
    status: "queued",
    result: null,
    error: null,
  });
});

async function openCandidate(candidate = makeCandidate()) {
  api.getSkillEvolutionCandidate.mockResolvedValue(candidate);
  const user = userEvent.setup();
  await user.click(
    await screen.findByRole("button", { name: /evolution\.reviewCandidate/ }),
  );
  await screen.findByLabelText("evolution.diff");
  return user;
}

describe("SkillEvolutionSection", () => {
  it("does not issue Evolution requests for a non-admin", async () => {
    auth.isAdmin = false;
    renderSection();

    await screen.findByText("evolution.adminRequired");
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /evolution\.reviewCandidate/ })).not.toBeInTheDocument();
    for (const mock of Object.values(api)) expect(mock).not.toHaveBeenCalled();
  });

  it("updates learning for the correct agent with the expected policy revision", async () => {
    const user = userEvent.setup();
    const { onPolicyChange } = renderSection();

    await user.click(screen.getByRole("switch", { name: "evolution.learning" }));

    await waitFor(() =>
      expect(api.setSkillEvolutionLearning).toHaveBeenCalledWith("api_agent", false, 7),
    );
    expect(onPolicyChange).toHaveBeenCalledWith({ ...policy(), enabled: false, revision: 8 });
  });

  it("shows Skill.md and the unified diff in the candidate dialog", async () => {
    renderSection();
    await openCandidate();

    expect(screen.getByLabelText("evolution.skillDocument")).toHaveTextContent("Use the revised guidance.");
    expect(screen.getByLabelText("evolution.diff")).toHaveTextContent("-old guidance");
    expect(screen.getByLabelText("evolution.diff")).toHaveTextContent("+new guidance");
    expect(screen.getByText("execution-17")).toBeInTheDocument();
    expect(screen.getByText("b".repeat(64))).toBeInTheDocument();
  });

  it("sends frozen cases to evaluation and checks a queued job only on demand", async () => {
    renderSection();
    const user = await openCandidate();
    fireEvent.change(screen.getByLabelText("evolution.frozenCases"), {
      target: { value: '[{"input":"holdout input","expected_output":"expected"}]' },
    });

    await user.click(screen.getByRole("button", { name: "evolution.evaluate" }));

    await waitFor(() =>
      expect(api.evaluateSkillEvolutionCandidate).toHaveBeenCalledWith(
        "api_agent",
        candidateId,
        [{ input: "holdout input", expected_output: "expected" }],
      ),
    );
    expect(api.getSkillEvolutionJob).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "evolution.checkJobOnce" }));
    await waitFor(() => expect(api.getSkillEvolutionJob).toHaveBeenCalledTimes(1));
    expect(api.getSkillEvolutionJob).toHaveBeenCalledWith("job-7");
  });

  it("approves a ready revision with its deployment revision and review reason", async () => {
    const ready = makeCandidate({ status: "ready", deployment_revision: 9 });
    const { onChanged } = renderSection();
    const user = await openCandidate(ready);
    fireEvent.change(screen.getByLabelText("evolution.reviewReason"), {
      target: { value: "Passed frozen evaluation" },
    });

    await user.click(screen.getByRole("button", { name: "evolution.adopt" }));

    await waitFor(() =>
      expect(api.adoptSkillEvolutionCandidate).toHaveBeenCalledWith(
        "api_agent",
        candidateId,
        9,
        "Passed frozen evaluation",
      ),
    );
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("rejects a ready revision without deleting its record", async () => {
    const ready = makeCandidate({ status: "ready", deployment_revision: 6 });
    renderSection();
    const user = await openCandidate(ready);
    fireEvent.change(screen.getByLabelText("evolution.reviewReason"), {
      target: { value: "Needs narrower scope" },
    });

    await user.click(screen.getByRole("button", { name: "evolution.reject" }));

    await waitFor(() =>
      expect(api.rejectSkillEvolutionCandidate).toHaveBeenCalledWith(
        "api_agent",
        candidateId,
        6,
        "Needs narrower scope",
      ),
    );
    expect(api.rejectSkillEvolutionCandidate).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("reverts a historical adopted revision with the required optimistic revision", async () => {
    const adopted = makeCandidate({ status: "adopted", deployment_revision: 11 });
    renderSection();
    const user = await openCandidate(adopted);

    await user.click(screen.getByRole("button", { name: "evolution.revert" }));

    await waitFor(() =>
      expect(api.revertSkillEvolution).toHaveBeenCalledWith("api_agent", {
        skillKey: "api-helper",
        targetRevisionId: candidateId,
        expectedDeploymentRevision: 11,
        reason: "",
      }),
    );
    expect(api.rejectSkillEvolutionCandidate).not.toHaveBeenCalled();
  });

  it("keeps the candidate, detail and diff visible when submission returns 409", async () => {
    const ready = makeCandidate({ status: "ready" });
    api.adoptSkillEvolutionCandidate.mockRejectedValue(new Error("409 deployment revision changed"));
    renderSection();
    const user = await openCandidate(ready);

    await user.click(screen.getByRole("button", { name: "evolution.adopt" }));

    await screen.findByText("409 deployment revision changed");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByLabelText("evolution.skillDocument")).toHaveTextContent("Use the revised guidance.");
    expect(screen.getByLabelText("evolution.diff")).toHaveTextContent("+new guidance");
    expect(
      screen.getByRole("button", { name: /evolution\.reviewCandidate/ }),
    ).toBeInTheDocument();
  });
});
