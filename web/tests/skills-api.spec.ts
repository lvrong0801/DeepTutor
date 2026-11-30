import { afterEach, describe, expect, it, vi } from "vitest";

import {
  adoptSkillEvolutionCandidate,
  evaluateSkillEvolutionCandidate,
  getSkillEvolutionCandidate,
  getSkillEvolutionJob,
  getTestlabSkillContent,
  installTestlabFromGit,
  listSkillEvolutionAgents,
  listSkillEvolutionCandidates,
  listSkillsFull,
  rejectSkillEvolutionCandidate,
  revertSkillEvolution,
  scanTestlabGit,
  setSkillEvolutionLearning,
  toggleTestlabSkill,
} from "@/lib/skills-api";

function requestUrl(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  return input instanceof URL ? input.toString() : input.url;
}

function requestPath(input: RequestInfo | URL): string {
  return new URL(requestUrl(input), "http://localhost").pathname;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState({}, "", "/");
});

describe("skills API Testlab compatibility", () => {
  it("loads primary and Testlab routes in parallel and normalizes Testlab data", async () => {
    window.history.replaceState({}, "", "/?skill_workspace=team-a");
    const payloads: Record<string, unknown> = {
      "/api/skills/list": {
        skills: [
          {
            name: "ordinary",
            description: "Primary skill",
            tags: [" Alpha ", "alpha", "BETA"],
            source: "admin",
            read_only: true,
          },
        ],
      },
      "/api/testlab/skill-store": {
        items: [
          { slug: "ordinary", name: "ordinary", source_type: "user" },
          {
            slug: "testcase/methodology",
            name: "methodology",
            description: "Built-in methodology",
            source_type: "testlab",
            group: "testcase",
            group_agent: "testcase_generator_agent",
            agents: ["testcase_generator_agent"],
            tags: [" Testing "],
            present: true,
            enabled: true,
          },
          {
            slug: "api/git-methodology",
            name: "git-methodology",
            source_type: "testlab-git",
            source_url: "https://example.com/repo.git",
            group: "api",
            group_agent: "api_agent",
            agents: ["api_agent"],
            tags: [],
            present: false,
            enabled: false,
            path: "/skills/api/git-methodology/SKILL.md",
          },
        ],
        total: 3,
      },
      "/api/testlab/skill-store/agents": {
        items: [
          {
            name: "api_agent",
            label: "API 测试",
            skills_dir: "C:\\runtime\\skills\\api",
          },
          {
            name: "testcase_generator_agent",
            label: "测试用例",
            skills_dir: "/runtime/skills/testcase/",
          },
        ],
      },
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const payload = payloads[requestPath(input)];
      return payload === undefined
        ? jsonResponse({ detail: "unknown route" }, 404)
        : jsonResponse(payload);
    });
    vi.stubGlobal("fetch", fetchMock);

    const result = await listSkillsFull({ force: true });

    const urls = fetchMock.mock.calls.map(([input]) => requestUrl(input));
    expect(urls).toHaveLength(3);
    const primaryUrl = new URL(urls[0], "http://localhost");
    expect(primaryUrl.pathname).toBe("/api/skills/list");
    expect(primaryUrl.searchParams.get("skill_workspace")).toBe("team-a");
    expect(urls.map((url) => requestPath(url)).slice(1)).toEqual([
      "/api/testlab/skill-store",
      "/api/testlab/skill-store/agents",
    ]);
    expect(result.skills).toEqual([
      {
        name: "ordinary",
        description: "Primary skill",
        tags: ["alpha", "beta"],
        source: "admin",
        read_only: true,
      },
    ]);
    expect(result.testlab_skills.map((skill) => skill.source_type)).toEqual([
      "testlab",
      "testlab-git",
    ]);
    expect(result.testlab_skills[0]).toMatchObject({
      slug: "testcase/methodology",
      group: "testcase",
      group_agent: "testcase_generator_agent",
      tags: ["testing"],
    });
    expect(result.testlab_skills[1]).toMatchObject({
      slug: "api/git-methodology",
      source_type: "testlab-git",
      present: false,
      enabled: false,
    });
    expect(result.testlab_agents).toEqual([
      { name: "api_agent", label: "API 测试", group: "api" },
      {
        name: "testcase_generator_agent",
        label: "测试用例",
        group: "testcase",
      },
    ]);
    expect(result.testlab_warnings).toEqual([]);
  });

  it("keeps primary skills and reports an explicit warning on partial Testlab failure", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const payloads: Record<string, unknown> = {
      "/api/skills/list": { skills: [{ name: "ordinary", tags: [] }] },
      "/api/testlab/skill-store/agents": {
        items: [{ name: "api_agent", label: "API 测试", skills_dir: "/skills/api" }],
      },
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = requestPath(input);
      if (path === "/api/testlab/skill-store") {
        return jsonResponse({ detail: "adapter unavailable" }, 503);
      }
      return jsonResponse(payloads[path] ?? { detail: "unknown route" }, payloads[path] ? 200 : 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    const result = await listSkillsFull();

    expect(result.skills[0].name).toBe("ordinary");
    expect(result.testlab_skills).toEqual([]);
    expect(result.testlab_agents).toEqual([
      { name: "api_agent", label: "API 测试", group: "api" },
    ]);
    expect(result.testlab_warnings).toEqual([
      "Testlab skills unavailable: adapter unavailable",
    ]);
    expect(warn).toHaveBeenCalledWith(
      "Some Testlab skill metadata could not be loaded",
      result.testlab_warnings,
    );
  });

  it("does not swallow a primary skill list failure", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (requestPath(input) === "/api/skills/list") {
        return jsonResponse({ detail: "workspace denied" }, 403);
      }
      return jsonResponse({ items: [] });
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(listSkillsFull()).rejects.toThrow("workspace denied");
  });

  it("delegates every Testlab control to the legacy skill-store routes", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = requestPath(input);
      if (path.endsWith("/toggle")) {
        return jsonResponse({
          slug: "api/helper",
          agent: "api_agent",
          enabled: false,
        });
      }
      if (path.endsWith("/content")) {
        return jsonResponse({ slug: "api/helper", content: "# Helper" });
      }
      if (path.endsWith("/scan-git")) {
        return jsonResponse({
          url: "https://example.com/repo.git",
          subdir: null,
          candidates: [{ in_repo_path: "skills/helper", dir_name: "helper" }],
        });
      }
      if (path.endsWith("/install-git-agent")) {
        expect(String(init?.body)).toContain("api/helper");
        return jsonResponse({
          skill: "helper",
          agents: [{ agent: "api_agent", status: "installed", target: "/skills/api/helper" }],
          warnings: [],
        });
      }
      return jsonResponse({ detail: "unknown route" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(toggleTestlabSkill("api/helper", "api_agent", false)).resolves.toEqual({
      slug: "api/helper",
      agent: "api_agent",
      enabled: false,
    });
    await expect(getTestlabSkillContent("api/helper")).resolves.toEqual({
      slug: "api/helper",
      content: "# Helper",
    });
    await expect(scanTestlabGit("https://example.com/repo.git")).resolves.toMatchObject({
      candidates: [{ in_repo_path: "skills/helper", dir_name: "helper" }],
    });
    await expect(
      installTestlabFromGit({
        url: "https://example.com/repo.git",
        in_repo_path: "api/helper",
        agents: ["api_agent"],
      }),
    ).resolves.toMatchObject({ skill: "helper" });

    const requests = fetchMock.mock.calls.map(([input, init]) => ({
      path: requestPath(input),
      method: init?.method ?? "GET",
      body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
    }));
    expect(requests).toEqual([
      {
        path: "/api/testlab/skill-store/api%2Fhelper/toggle",
        method: "PUT",
        body: { agent: "api_agent", enabled: false },
      },
      {
        path: "/api/testlab/skill-store/api%2Fhelper/content",
        method: "GET",
        body: undefined,
      },
      {
        path: "/api/testlab/skill-store/scan-git",
        method: "POST",
        body: { url: "https://example.com/repo.git", subdir: "" },
      },
      {
        path: "/api/testlab/skill-store/install-git-agent",
        method: "POST",
        body: {
          url: "https://example.com/repo.git",
          subdir: "",
          in_repo_path: "api/helper",
          skill_name: "",
          agents: ["api_agent"],
        },
      },
    ]);
    expect(requests.every((request) => !request.path.startsWith("/api/skills/testlab/"))).toBe(true);
  });
});

describe("skill evolution API", () => {
  it("uses the real admin routes and request bodies", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({}));
    vi.stubGlobal("fetch", fetchMock);
    const candidateId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";

    await listSkillEvolutionAgents();
    await setSkillEvolutionLearning("api_agent", false, 7);
    await listSkillEvolutionCandidates("api_agent");
    await getSkillEvolutionCandidate("api_agent", candidateId);
    await evaluateSkillEvolutionCandidate("api_agent", candidateId, [{ input: "holdout" }]);
    await adoptSkillEvolutionCandidate("api_agent", candidateId, 3, "approved");
    await rejectSkillEvolutionCandidate("api_agent", candidateId, 3, "too broad");
    await revertSkillEvolution("api_agent", {
      skillKey: "api-helper",
      targetRevisionId: candidateId,
      expectedDeploymentRevision: 4,
      reason: "restore",
    });
    await getSkillEvolutionJob("job-7");

    const requests = (fetchMock.mock.calls as unknown as Array<[
      RequestInfo | URL,
      RequestInit | undefined,
    ]>).map(([input, init]) => ({
      path: requestPath(input),
      method: init?.method ?? "GET",
      body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
    }));
    expect(requests).toEqual([
      { path: "/api/testlab/skill-evolution/agents", method: "GET", body: undefined },
      {
        path: "/api/testlab/skill-evolution/agents/api_agent/learning",
        method: "PUT",
        body: { enabled: false, expected_revision: 7 },
      },
      {
        path: "/api/testlab/skill-evolution/agents/api_agent/candidates",
        method: "GET",
        body: undefined,
      },
      {
        path: `/api/testlab/skill-evolution/agents/api_agent/candidates/${candidateId}`,
        method: "GET",
        body: undefined,
      },
      {
        path: `/api/testlab/skill-evolution/agents/api_agent/candidates/${candidateId}/evaluate`,
        method: "POST",
        body: { cases: [{ input: "holdout" }] },
      },
      {
        path: `/api/testlab/skill-evolution/agents/api_agent/candidates/${candidateId}/adopt`,
        method: "POST",
        body: { expected_deployment_revision: 3, reason: "approved" },
      },
      {
        path: `/api/testlab/skill-evolution/agents/api_agent/candidates/${candidateId}/reject`,
        method: "POST",
        body: { expected_deployment_revision: 3, reason: "too broad" },
      },
      {
        path: "/api/testlab/skill-evolution/agents/api_agent/revert",
        method: "POST",
        body: {
          skill_key: "api-helper",
          target_revision_id: candidateId,
          expected_deployment_revision: 4,
          reason: "restore",
        },
      },
      {
        path: "/api/testlab/skill-evolution/jobs/job-7",
        method: "GET",
        body: undefined,
      },
    ]);
  });
});
