import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { APIFolderTree } from "@/features/testlab/legacy/components/api-tests/folder-tree";

const { getFoldersMock } = vi.hoisted(() => ({ getFoldersMock: vi.fn() }));

vi.mock("@/features/testlab/legacy/lib/api/folders", () => ({
  getFolders: getFoldersMock,
  moveFolder: vi.fn(),
  copyFolder: vi.fn(),
}));

function renderTree() {
  return render(
    <APIFolderTree
      projectId="PR-test"
      onSelectFolder={vi.fn()}
      onCreateFolder={vi.fn()}
      onEditFolder={vi.fn()}
      onDeleteFolder={vi.fn()}
      onCreateAPIEndpoint={vi.fn()}
      onSelectAPIEndpoint={vi.fn()}
    />,
  );
}

it("shows the aggregate server count before expanding a lazy folder", async () => {
  getFoldersMock.mockResolvedValueOnce({
    success: true,
    data: [{
      id: "00000000-0000-0000-0000-000000000001",
      name: "parent",
      parent_id: null,
      project_identifier: "PR-test",
      folder_type: "api_test",
      created_at: "2026-12-02T00:00:00Z",
      direct_cases_count: 0,
      cases_count: 0,
      sub_folders_count: 2,
      hierarchy_index: 0,
      direct_api_endpoints_count: 0,
      api_endpoints_count: 7,
      // There are intentionally no endpoint or child details before expansion.
      api_endpoints: [],
    }],
  });

  renderTree();

  expect(await screen.findByText("0(7)")).toBeInTheDocument();
  expect(getFoldersMock).toHaveBeenCalledExactlyOnceWith("PR-test", "api_test");
});

it("keeps zero for a genuinely empty folder", async () => {
  getFoldersMock.mockResolvedValueOnce({
    success: true,
    data: [{
      id: "00000000-0000-0000-0000-000000000002",
      name: "empty",
      parent_id: null,
      project_identifier: "PR-test",
      folder_type: "api_test",
      created_at: "2026-12-02T00:00:00Z",
      direct_cases_count: 0,
      cases_count: 0,
      sub_folders_count: 0,
      hierarchy_index: 0,
      direct_api_endpoints_count: 0,
      api_endpoints_count: 0,
      api_endpoints: [],
    }],
  });

  renderTree();

  expect(await screen.findByText("0(0)")).toBeInTheDocument();
});
