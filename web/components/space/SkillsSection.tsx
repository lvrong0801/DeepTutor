"use client";

import { pageGridClass } from '@/components/layout/FeaturePage'
import Tooltip from "@/shared/ui/Tooltip";
import { resourceUsage } from "@/lib/workspaces-api";
import { useCallback, useEffect, useMemo, useState } from "react";
import dynamic from "next/dynamic";
import { useTranslation } from "react-i18next";
import {
  Check,
  ChevronDown,
  Eye,
  Github,
  Loader2,
  Lock,
  Pencil,
  Plus,
  Puzzle,
  Sparkles,
  Store,
  Tag as TagIcon,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import SpaceSectionHeader from "@/components/space/SpaceSectionHeader";
import EduHubImportModal from "@/components/space/EduHubImportModal";
import SkillEvolutionSection from "@/components/space/SkillEvolutionSection";
import { Toggle } from "@/components/settings/Toggle";
import { useAuthStatus } from "@/hooks/useAuthStatus";
import { isValidSkillName, slugifySkillName } from "@/lib/skill-slug";
import {
  createSkill,
  createSkillTag,
  deleteSkill,
  deleteSkillTag,
  getSkill,
  getTestlabSkillContent,
  installTestlabFromGit,
  listSkillEvolutionAgents,
  listSkillTags,
  listSkills,
  listSkillsFull,
  renameSkillTag,
  scanTestlabGit,
  toggleTestlabSkill,
  updateSkill,
  type SkillEvolutionAgent,
  type SkillInfo,
  type TestlabSkill,
  type TestlabAgent,
  type TestlabSkillCandidate,
} from "@/lib/skills-api";

interface SkillEditorState {
  mode: "create" | "edit";
  originalName: string | null;
  name: string;
  description: string;
  content: string;
  tags: string[];
  saving: boolean;
  error: string | null;
}

interface SkillViewerState {
  name: string;
  source?: string;
  readOnly: boolean;
  description: string;
  content: string;
  loading: boolean;
  error: string | null;
}

// Lazy-load the markdown renderer so the heavier markdown deps only ship
// when a user actually opens a skill viewer (matches MemorySection).
const SkillMarkdown = dynamic(
  () => import("@/components/common/SimpleMarkdownRenderer"),
  { ssr: false },
);

function normalizeTag(value: string): string {
  return value.trim().toLowerCase();
}

/** Drop the YAML frontmatter block so the viewer shows just the playbook. */
function stripFrontmatter(md: string): string {
  const match = md.match(/^---\s*\n[\s\S]*?\n---\s*\n?/);
  return match ? md.slice(match[0].length) : md;
}

export default function SkillsSection() {
  const { t } = useTranslation();
  const { isAdmin, loading: authLoading } = useAuthStatus();

  const [skills, setSkills] = useState<SkillInfo[]>([]);
  const [evolutionPolicies, setEvolutionPolicies] = useState<
    Record<string, SkillEvolutionAgent>
  >({});
  const [evolutionPolicyError, setEvolutionPolicyError] = useState<string | null>(null);
  const [testlabSkills, setTestlabSkills] = useState<TestlabSkill[]>([]);
  const [testlabAgents, setTestlabAgents] = useState<TestlabAgent[]>([]);
  const [tagVocab, setTagVocab] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [editor, setEditor] = useState<SkillEditorState | null>(null);
  const [viewer, setViewer] = useState<SkillViewerState | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);

  const [filterTag, setFilterTag] = useState<string | "all" | "untagged">(
    "all",
  );
  const [tagManagerOpen, setTagManagerOpen] = useState(false);
  const [newTagDraft, setNewTagDraft] = useState("");
  const [renamingTag, setRenamingTag] = useState<{
    original: string;
    value: string;
  } | null>(null);
  const [editorTagDraft, setEditorTagDraft] = useState("");

  // ── testlab 段状态 ──
  const [toggling, setToggling] = useState<Record<string, boolean>>({});
  const [testlabViewer, setTestlabViewer] = useState<{
    slug: string;
    name: string;
    agentLabel: string;
    description: string;
    content: string;
    loading: boolean;
    error: string | null;
  } | null>(null);

  // 新增技能(到 agent)对话框
  const [nsOpen, setNsOpen] = useState(false);
  const [nsUrl, setNsUrl] = useState("");
  const [nsSubdir, setNsSubdir] = useState("");
  const [nsCandidates, setNsCandidates] = useState<TestlabSkillCandidate[] | null>(null);
  const [nsScanning, setNsScanning] = useState(false);
  const [nsSelected, setNsSelected] = useState("");
  const [nsName, setNsName] = useState("");
  const [nsAgents, setNsAgents] = useState<Set<string>>(new Set());
  const [nsInstalling, setNsInstalling] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [full, tags] = await Promise.all([
        listSkillsFull({ force: true }),
        listSkillTags({ force: true }),
      ]);
      setSkills(full.skills);
      setTestlabSkills(full.testlab_skills);
      setTestlabAgents(full.testlab_agents);
      setTagVocab(tags);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  const loadEvolutionPolicies = useCallback(async () => {
    if (authLoading || !isAdmin) {
      setEvolutionPolicies({});
      setEvolutionPolicyError(null);
      return;
    }
    try {
      const response = await listSkillEvolutionAgents();
      setEvolutionPolicies(
        Object.fromEntries(response.items.map((policy) => [policy.agent, policy])),
      );
      setEvolutionPolicyError(null);
    } catch (error) {
      setEvolutionPolicyError(error instanceof Error ? error.message : String(error));
    }
  }, [authLoading, isAdmin]);

  useEffect(() => {
    void loadEvolutionPolicies();
  }, [loadEvolutionPolicies]);

  const handleEvolutionPolicyChange = useCallback((policy: SkillEvolutionAgent) => {
    setEvolutionPolicies((current) => ({ ...current, [policy.agent]: policy }));
  }, []);

  const handleEvolutionChanged = useCallback(async () => {
    await Promise.all([load(), loadEvolutionPolicies()]);
  }, [load, loadEvolutionPolicies]);

  const resetNs = useCallback(() => {
    setNsUrl("");
    setNsSubdir("");
    setNsCandidates(null);
    setNsSelected("");
    setNsName("");
    setNsAgents(new Set());
  }, []);

  const handleToggleTestlab = useCallback(
    async (skill: TestlabSkill, enabled: boolean) => {
      if (!skill.group_agent) return;
      setToggling((m) => ({ ...m, [skill.slug]: true }));
      try {
        await toggleTestlabSkill(skill.slug, skill.group_agent, enabled);
        setTestlabSkills((prev) =>
          prev.map((s) => (s.slug === skill.slug ? { ...s, enabled } : s)),
        );
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      } finally {
        setToggling((m) => ({ ...m, [skill.slug]: false }));
      }
    },
    [],
  );

  const handleViewTestlab = useCallback(async (skill: TestlabSkill) => {
    setTestlabViewer({
      slug: skill.slug,
      name: skill.name,
      agentLabel: skill.tags?.[0] ?? skill.group_agent,
      description: skill.description ?? "",
      content: "",
      loading: true,
      error: null,
    });
    try {
      const res = await getTestlabSkillContent(skill.slug);
      setTestlabViewer((prev) =>
        prev ? { ...prev, loading: false, content: res.content } : prev,
      );
    } catch (err) {
      setTestlabViewer((prev) =>
        prev
          ? {
              ...prev,
              loading: false,
              error: err instanceof Error ? err.message : String(err),
            }
          : prev,
      );
    }
  }, []);

  const handleScanRepo = useCallback(async () => {
    if (!nsUrl.trim()) {
      setErrorMsg("Please enter a Git repository URL");
      return;
    }
    setNsScanning(true);
    try {
      const res = await scanTestlabGit(nsUrl.trim(), nsSubdir.trim() || undefined);
      setNsCandidates(res.candidates);
      if (res.candidates.length > 0) {
        setNsSelected(res.candidates[0].in_repo_path);
        setNsName((prev) => prev || res.candidates[0].dir_name);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setNsScanning(false);
    }
  }, [nsUrl, nsSubdir]);

  const handleInstallToAgents = useCallback(async () => {
    if (!nsSelected) {
      setErrorMsg("Please select a skill");
      return;
    }
    if (nsAgents.size === 0) {
      setErrorMsg("Please select at least one agent");
      return;
    }
    setNsInstalling(true);
    try {
      const res = await installTestlabFromGit({
        url: nsUrl.trim(),
        subdir: nsSubdir.trim() || undefined,
        in_repo_path: nsSelected,
        skill_name: nsName.trim() || undefined,
        agents: Array.from(nsAgents),
      });
      const okCount = res.agents.filter((a) => a.status === "installed").length;
      setNsOpen(false);
      resetNs();
      await load();
      if (res.warnings.length) {
        setErrorMsg(`Installed ${res.skill} to ${okCount} agent(s); ${res.warnings.join("; ")}`);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setNsInstalling(false);
    }
  }, [nsUrl, nsSubdir, nsSelected, nsName, nsAgents, load, resetNs]);

  // 把 testlabSkills 按 agent 分组,保持 agents 顺序(空的也保留占位)
  const testlabGroups = useMemo(() => {
    const map = new Map<string, TestlabSkill[]>();
    for (const a of testlabAgents) map.set(a.name, []);
    for (const s of testlabSkills) {
      if (!s.group_agent) continue;
      const arr = map.get(s.group_agent) ?? [];
      arr.push(s);
      map.set(s.group_agent, arr);
    }
    return map;
  }, [testlabSkills, testlabAgents]);

  const testlabAgentLabel = useCallback(
    (name: string) => testlabAgents.find((a) => a.name === name)?.label ?? name,
    [testlabAgents],
  );


  useEffect(() => {
    void load();
  }, [load]);

  const filteredSkills = useMemo(() => {
    if (filterTag === "all") return skills;
    if (filterTag === "untagged") {
      return skills.filter((s) => !s.tags || s.tags.length === 0);
    }
    return skills.filter((s) => s.tags?.includes(filterTag));
  }, [filterTag, skills]);

  const tagCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const s of skills) {
      for (const tag of s.tags ?? []) {
        counts.set(tag, (counts.get(tag) ?? 0) + 1);
      }
    }
    return counts;
  }, [skills]);

  const untaggedCount = useMemo(
    () => skills.filter((s) => !s.tags || s.tags.length === 0).length,
    [skills],
  );

  // ── editor handlers ───────────────────────────────────────────────

  const openCreate = useCallback(() => {
    setEditor({
      mode: "create",
      originalName: null,
      name: "",
      description: "",
      content:
        "# My Skill\n\nDescribe how the assistant should behave when this skill is active.\n",
      tags: [],
      saving: false,
      error: null,
    });
    setEditorTagDraft("");
  }, []);

  const openEdit = useCallback(async (name: string) => {
    setEditor({
      mode: "edit",
      originalName: name,
      name,
      description: "",
      content: "",
      tags: [],
      saving: true,
      error: null,
    });
    setEditorTagDraft("");
    try {
      const detail = await getSkill(name);
      setEditor({
        mode: "edit",
        originalName: name,
        name: detail.name,
        description: detail.description,
        content: detail.content,
        tags: [...(detail.tags ?? [])],
        saving: false,
        error: null,
      });
    } catch (err) {
      setEditor((prev) =>
        prev
          ? {
              ...prev,
              saving: false,
              error: err instanceof Error ? err.message : String(err),
            }
          : prev,
      );
    }
  }, []);

  const openView = useCallback(async (skill: SkillInfo) => {
    setViewer({
      name: skill.name,
      source: skill.source,
      readOnly: Boolean(skill.read_only),
      description: skill.description,
      content: "",
      loading: true,
      error: null,
    });
    try {
      const detail = await getSkill(skill.name);
      setViewer({
        name: detail.name,
        source: detail.source ?? skill.source,
        readOnly: Boolean(detail.read_only),
        description: detail.description,
        content: detail.content,
        loading: false,
        error: null,
      });
    } catch (err) {
      setViewer((prev) =>
        prev
          ? {
              ...prev,
              loading: false,
              error: err instanceof Error ? err.message : String(err),
            }
          : prev,
      );
    }
  }, []);

  const handleSave = useCallback(async () => {
    if (!editor) return;
    const trimmedName = editor.name.trim();
    if (!trimmedName) {
      setEditor({ ...editor, error: t("Name is required") });
      return;
    }
    if (!isValidSkillName(trimmedName)) {
      setEditor({
        ...editor,
        error: t(
          "Name must use only lowercase letters, digits, and hyphens, and must start with a letter or digit.",
        ),
      });
      return;
    }
    setEditor({ ...editor, saving: true, error: null });
    try {
      if (editor.mode === "create") {
        await createSkill({
          name: trimmedName,
          description: editor.description,
          content: editor.content,
          tags: editor.tags,
        });
      } else if (editor.originalName) {
        await updateSkill(editor.originalName, {
          description: editor.description,
          content: editor.content,
          tags: editor.tags,
          rename_to:
            trimmedName !== editor.originalName ? trimmedName : undefined,
        });
      }
      setEditor(null);
      await load();
    } catch (err) {
      setEditor((prev) =>
        prev
          ? {
              ...prev,
              saving: false,
              error: err instanceof Error ? err.message : String(err),
            }
          : prev,
      );
    }
  }, [editor, load, t]);

  const handleDelete = useCallback(
    async (name: string) => {
      setDeleting(name);
      try {
        const scope = new URLSearchParams(window.location.search).get("skill_workspace") ?? "";
        const workspaces = await resourceUsage("skills", name, scope);
        const impact = workspaces.length ? "\n\n" + t("Used by workspaces: {{names}}", { names: workspaces.join(", ") }) : "";
        if (!window.confirm(t('Delete skill "{{name}}"?', { name }) + impact)) return;
        await deleteSkill(name);
        await load();
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      } finally {
        setDeleting(null);
      }
    },
    [load, t],
  );

  const toggleEditorTag = useCallback((tag: string) => {
    const clean = normalizeTag(tag);
    if (!clean) return;
    setEditor((prev) => {
      if (!prev) return prev;
      const has = prev.tags.includes(clean);
      return {
        ...prev,
        tags: has
          ? prev.tags.filter((t) => t !== clean)
          : [...prev.tags, clean],
      };
    });
  }, []);

  const handleCreateEditorTag = useCallback(async () => {
    const clean = normalizeTag(editorTagDraft);
    if (!clean) return;
    setEditorTagDraft("");
    // add immediately to editor selection regardless of vocab outcome
    setEditor((prev) =>
      prev
        ? {
            ...prev,
            tags: prev.tags.includes(clean) ? prev.tags : [...prev.tags, clean],
          }
        : prev,
    );
    if (tagVocab.includes(clean)) return;
    try {
      await createSkillTag(clean);
      const next = await listSkillTags({ force: true });
      setTagVocab(next);
    } catch {
      /* swallow — adding already-existing tag or invalid — editor still keeps it */
    }
  }, [editorTagDraft, tagVocab]);

  // ── tag vocabulary handlers ───────────────────────────────────────

  const handleCreateTag = useCallback(async () => {
    const clean = normalizeTag(newTagDraft);
    if (!clean) return;
    try {
      await createSkillTag(clean);
      const next = await listSkillTags({ force: true });
      setTagVocab(next);
      setNewTagDraft("");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  }, [newTagDraft]);

  const handleRenameTag = useCallback(async () => {
    if (!renamingTag) return;
    const next = normalizeTag(renamingTag.value);
    if (!next || next === renamingTag.original) {
      setRenamingTag(null);
      return;
    }
    try {
      await renameSkillTag(renamingTag.original, next);
      if (filterTag === renamingTag.original) {
        setFilterTag(next);
      }
      await load();
      setRenamingTag(null);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  }, [filterTag, load, renamingTag]);

  const handleDeleteTag = useCallback(
    async (tag: string) => {
      if (!window.confirm(t('Delete tag "{{name}}"?', { name: tag }))) return;
      try {
        await deleteSkillTag(tag);
        if (filterTag === tag) setFilterTag("all");
        await load();
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      }
    },
    [filterTag, load, t],
  );

  // ── render ────────────────────────────────────────────────────────

  const availableTagsForEditor = useMemo(
    () =>
      tagVocab.concat(
        (editor?.tags ?? []).filter((t) => !tagVocab.includes(t)),
      ),
    [editor?.tags, tagVocab],
  );
  const editorNameInvalid = Boolean(
    editor?.name && !isValidSkillName(editor.name),
  );

  return (
    <div className="space-y-6">
      <SpaceSectionHeader
        title={t("Skills")}
        description={t(
          "Capability playbooks the model reads on demand. Built-in and preset skills are read-only.",
        )}
        meta={
          <span className="rounded-full border border-[var(--border)] bg-[var(--card)] px-2 py-0.5 text-[10.5px] font-medium text-[var(--muted-foreground)]">
            {skills.length} {t("skills.count.suffix")}
          </span>
        }
        action={
          <div className="flex items-center gap-2">
            <button
              onClick={() => setImportOpen(true)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] px-3.5 py-1.5 text-[12.5px] font-medium text-[var(--foreground)] shadow-sm transition-colors hover:bg-[var(--muted)]/50"
            >
              <Store size={13} strokeWidth={1.9} />
              {t("Import from EduHub")}
            </button>
            <button
              onClick={() => {
                resetNs();
                setNsOpen(true);
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] px-3.5 py-1.5 text-[12.5px] font-medium text-[var(--foreground)] shadow-sm transition-colors hover:bg-[var(--muted)]/50"
            >
              <Github size={13} strokeWidth={1.9} />
              {t("New skill from Git")}
            </button>
            <button
              onClick={openCreate}
              className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--primary)] px-3.5 py-1.5 text-[12.5px] font-medium text-[var(--primary-foreground)] shadow-sm transition-opacity hover:opacity-90"
            >
              <Plus size={13} strokeWidth={2} />
              {t("New skill")}
            </button>
          </div>
        }
      />

      {/* Tag manager (collapsible) */}
      <section
        className={`overflow-hidden rounded-xl border transition-colors ${
          tagManagerOpen
            ? "border-[var(--border)] bg-[var(--card)] shadow-sm"
            : "border-[var(--border)]/60 bg-[var(--card)]/40"
        }`}
      >
        <button
          onClick={() => setTagManagerOpen((v) => !v)}
          className="flex w-full items-center justify-between px-4 py-3 text-left transition-colors hover:bg-[var(--muted)]/30"
        >
          <span className="flex items-center gap-2 text-[13px] font-medium text-[var(--foreground)]">
            <TagIcon
              size={14}
              strokeWidth={1.7}
              className="text-[var(--muted-foreground)]"
            />
            {t("Manage Tags")}
            <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px] tabular-nums text-[var(--muted-foreground)]">
              {tagVocab.length}
            </span>
          </span>
          <ChevronDown
            size={14}
            className={`text-[var(--muted-foreground)] transition-transform duration-200 ${
              tagManagerOpen ? "rotate-180" : ""
            }`}
          />
        </button>

        {tagManagerOpen && (
          <div className="border-t border-[var(--border)]/70 px-4 pb-4 pt-3">
            <p className="mb-3 text-[11.5px] leading-relaxed text-[var(--muted-foreground)]">
              {t(
                "Tags help you group skills by purpose. Renaming a tag updates every skill using it.",
              )}
            </p>
            <div className="space-y-1.5">
              {tagVocab.map((tag) => (
                <div
                  key={tag}
                  className="flex items-center justify-between gap-2 rounded-lg bg-[var(--muted)]/40 px-3 py-1.5"
                >
                  {renamingTag?.original === tag ? (
                    <input
                      autoFocus
                      value={renamingTag.value}
                      onChange={(e) =>
                        setRenamingTag({
                          original: tag,
                          value: e.target.value,
                        })
                      }
                      onKeyDown={(e) => {
                        if (e.key === "Enter") void handleRenameTag();
                        if (e.key === "Escape") setRenamingTag(null);
                      }}
                      onBlur={() => void handleRenameTag()}
                      className="flex-1 rounded border border-[var(--border)] bg-[var(--background)] px-2 py-0.5 text-[12px] text-[var(--foreground)] outline-none"
                    />
                  ) : (
                    <span className="inline-flex items-center gap-1.5 text-[12px] text-[var(--foreground)]">
                      <span className="inline-flex h-1.5 w-1.5 rounded-full bg-[var(--foreground)]/40" />
                      {tag}
                      <span className="text-[var(--muted-foreground)]">
                        ({tagCounts.get(tag) ?? 0})
                      </span>
                    </span>
                  )}
                  <div className="flex items-center gap-1">
                    <Tooltip label={t("Rename")} side="top">
                      <button
                        onClick={() =>
                          setRenamingTag({ original: tag, value: tag })
                        }
                        className="rounded p-1 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                        aria-label={t("Rename")}
                      >
                        <Pencil size={12} />
                      </button>
                    </Tooltip>
                    <Tooltip label={t("Delete")} side="top">
                      <button
                        onClick={() => void handleDeleteTag(tag)}
                        className="rounded p-1 text-[var(--muted-foreground)] transition-colors hover:bg-red-50 hover:text-red-500 dark:hover:bg-red-950/30"
                        aria-label={t("Delete")}
                      >
                        <Trash2 size={12} />
                      </button>
                    </Tooltip>
                  </div>
                </div>
              ))}
              {!tagVocab.length && (
                <p className="py-2 text-center text-[12px] text-[var(--muted-foreground)]">
                  {t("No tags yet.")}
                </p>
              )}
            </div>
            <div className="mt-3 flex items-center gap-1.5">
              <input
                value={newTagDraft}
                onChange={(e) => setNewTagDraft(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && void handleCreateTag()}
                placeholder={t("New tag name...")}
                className="flex-1 rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-1.5 text-[12px] text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)]"
              />
              <button
                onClick={() => void handleCreateTag()}
                disabled={!newTagDraft.trim()}
                className="inline-flex items-center gap-1 rounded-lg bg-[var(--foreground)] px-3 py-1.5 text-[12px] font-medium text-[var(--background)] transition-opacity hover:opacity-90 disabled:opacity-30"
              >
                <Plus size={12} strokeWidth={2.2} />
                {t("Add")}
              </button>
            </div>
          </div>
        )}
      </section>

      {/* Tag filter bar */}
      <div className="-mt-2 flex flex-wrap items-center gap-1.5">
        <TagFilterChip
          label={t("All")}
          count={skills.length}
          active={filterTag === "all"}
          onClick={() => setFilterTag("all")}
        />
        {tagVocab.map((tag) => (
          <TagFilterChip
            key={tag}
            label={tag}
            count={tagCounts.get(tag) ?? 0}
            active={filterTag === tag}
            onClick={() => setFilterTag(tag)}
          />
        ))}
        {untaggedCount > 0 && (
          <TagFilterChip
            label={t("Untagged")}
            count={untaggedCount}
            active={filterTag === "untagged"}
            onClick={() => setFilterTag("untagged")}
            muted
          />
        )}
      </div>

      {errorMsg && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
          {errorMsg}
        </div>
      )}

      {loading ? (
        <div className="flex items-center justify-center py-16">
          <Loader2 className="h-4 w-4 animate-spin text-[var(--muted-foreground)]" />
        </div>
      ) : skills.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-[var(--border)] bg-[var(--card)]/40 px-6 py-14 text-center">
          <div className="mx-auto mb-3 flex h-10 w-10 items-center justify-center rounded-xl bg-[var(--muted)]/60 text-[var(--muted-foreground)]">
            <Sparkles size={18} />
          </div>
          <p className="text-[14px] font-medium text-[var(--foreground)]">
            {t("No skills yet")}
          </p>
          <p className="mx-auto mt-1 max-w-sm text-[12.5px] leading-relaxed text-[var(--muted-foreground)]">
            {t(
              "Create a skill to define reusable guidance (e.g. a patient tutor, a rigorous research assistant).",
            )}
          </p>
          <button
            onClick={openCreate}
            className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-[var(--primary)] px-3.5 py-1.5 text-[12.5px] font-medium text-[var(--primary-foreground)] shadow-sm transition-opacity hover:opacity-90"
          >
            <Plus size={13} strokeWidth={2} />
            {t("Create your first skill")}
          </button>
        </div>
      ) : filteredSkills.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-[var(--border)] px-6 py-10 text-center text-[13px] text-[var(--muted-foreground)]">
          {t("No skills match this filter.")}
        </div>
      ) : (
        <ul className={pageGridClass(2)}>
          {filteredSkills.map((skill) => {
            const readOnly = Boolean(skill.read_only);
            const sourceBadge =
              skill.source === "builtin"
                ? t("Built-in")
                : skill.source === "admin"
                  ? t("Preset")
                  : null;
            return (
              <Tooltip key={skill.name} label={t("View skill")} as="li" side="top">
                <div
                  role="button"
                  tabIndex={0}
                  aria-label={`${t("View skill")}: ${skill.name}`}
                  onClick={() => void openView(skill)}
                  onKeyDown={(e) => {
                    if (e.target !== e.currentTarget) return;
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      void openView(skill);
                    }
                  }}
                  className="group relative flex h-full cursor-pointer flex-col rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 shadow-sm transition-all hover:border-[var(--foreground)]/30 hover:shadow-md focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--primary)]/40"
                >
                  <div className="mb-2 flex items-start justify-between gap-2">
                    <div className="flex items-start gap-2.5">
                      <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-[var(--border)]/60 bg-[var(--background)] text-[var(--muted-foreground)]">
                        <Wand2 size={13} strokeWidth={1.6} />
                      </span>
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5">
                          <span className="truncate text-[14px] font-semibold tracking-tight text-[var(--foreground)]">
                            {skill.name}
                          </span>
                          {sourceBadge ? (
                            <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                              {readOnly ? <Lock size={9} /> : null}
                              {sourceBadge}
                            </span>
                          ) : null}
                        </div>
                        {skill.description ? (
                          <p className="mt-0.5 line-clamp-2 text-[12px] leading-relaxed text-[var(--muted-foreground)]">
                            {skill.description}
                          </p>
                        ) : (
                          <p className="mt-0.5 text-[12px] italic text-[var(--muted-foreground)]/60">
                            {t("No description.")}
                          </p>
                        )}
                      </div>
                    </div>
                    {readOnly ? (
                      <span className="shrink-0 text-[var(--muted-foreground)] opacity-0 transition-opacity group-hover:opacity-100">
                        <Eye size={13} />
                      </span>
                    ) : (
                      <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
                        <Tooltip label={t("Edit")} side="top">
                          <button
                            onClick={(e) => {
                              e.stopPropagation();
                              void openEdit(skill.name);
                            }}
                            className="rounded-md p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                            aria-label={t("Edit")}
                          >
                            <Pencil size={13} />
                          </button>
                        </Tooltip>
                        <Tooltip label={t("Delete")} side="top">
                          <button
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleDelete(skill.name);
                            }}
                            disabled={deleting === skill.name}
                            className="rounded-md p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-red-50 hover:text-red-600 disabled:opacity-50 dark:hover:bg-red-950/30"
                            aria-label={t("Delete")}
                          >
                            {deleting === skill.name ? (
                              <Loader2 size={13} className="animate-spin" />
                            ) : (
                              <Trash2 size={13} />
                            )}
                          </button>
                        </Tooltip>
                      </div>
                    )}
                  </div>

                  {skill.tags && skill.tags.length > 0 ? (
                    <div className="mt-auto flex flex-wrap gap-1 pt-2">
                      {skill.tags.map((tag) => (
                        <button
                          key={tag}
                          onClick={(e) => {
                            e.stopPropagation();
                            setFilterTag(tag);
                          }}
                          className="inline-flex items-center gap-1 rounded-full border border-[var(--border)]/60 bg-[var(--muted)]/40 px-2 py-0.5 text-[10.5px] font-medium text-[var(--muted-foreground)] transition-colors hover:border-[var(--foreground)]/30 hover:text-[var(--foreground)]"
                        >
                          <span className="inline-flex h-1.5 w-1.5 rounded-full bg-[var(--foreground)]/40" />
                          {tag}
                        </button>
                      ))}
                    </div>
                  ) : (
                    <div className="mt-auto pt-2">
                      <span className="inline-flex items-center gap-1 rounded-full border border-dashed border-[var(--border)] px-2 py-0.5 text-[10.5px] text-[var(--muted-foreground)]/70">
                        <TagIcon size={10} />
                        {t("Untagged")}
                      </span>
                    </div>
                  )}
                </div>
              </Tooltip>
            );
          })}
        </ul>
      )}

      {/* ── 测试平台技能(按 agent 归属) ─────────────────────────── */}
      {testlabAgents.length > 0 && (
        <section className="mt-8 space-y-3">
          <div className="flex items-center gap-2 border-t border-[var(--border)]/60 pt-5">
            <Puzzle size={15} className="text-[var(--muted-foreground)]" />
            <h2 className="text-[14px] font-semibold text-[var(--foreground)]">
              {t("Test Platform Skills")}
            </h2>
            <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px] tabular-nums text-[var(--muted-foreground)]">
              {testlabSkills.length}
            </span>
            <span className="text-[11.5px] text-[var(--muted-foreground)]">
              {t("Methodology skills loaded by testlab agents. Toggle off to skip injection for that pipeline.")}
            </span>
          </div>

          {evolutionPolicyError && (
            <p
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700 dark:border-red-900/40 dark:bg-red-950/20 dark:text-red-300"
            >
              {evolutionPolicyError}
            </p>
          )}

          <div className="space-y-3">
            {Array.from(testlabGroups.entries()).map(([agentName, agentSkills]) => (
              <div
                key={agentName}
                className="overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--card)]"
              >
                <div className="flex items-center justify-between border-b border-[var(--border)]/60 bg-[var(--muted)]/30 px-4 py-2">
                  <span className="text-[12.5px] font-medium text-[var(--foreground)]">
                    {testlabAgentLabel(agentName)}
                  </span>
                  <span className="text-[11px] tabular-nums text-[var(--muted-foreground)]">
                    {agentSkills.length}
                  </span>
                </div>
                {agentSkills.length === 0 ? (
                  <p className="px-4 py-3 text-[12px] italic text-[var(--muted-foreground)]/70">
                    {t("No skills discovered for this agent.")}
                  </p>
                ) : (
                  <ul className="divide-y divide-[var(--border)]/50">
                    {agentSkills.map((skill) => (
                      <li
                        key={skill.slug}
                        className={`flex items-center gap-3 px-4 py-2.5 transition-colors ${
                          skill.enabled ? "" : "opacity-55"
                        }`}
                      >
                        <button
                          onClick={() => void handleViewTestlab(skill)}
                          className="min-w-0 flex-1 text-left"
                        >
                          <div className="flex items-center gap-1.5">
                            <span className="truncate text-[13px] font-medium text-[var(--foreground)] hover:underline">
                              {skill.name}
                            </span>
                            {skill.source_type === "testlab-git" && (
                              <Github
                                size={11}
                                className="shrink-0 text-[var(--muted-foreground)]"
                              />
                            )}
                            {!skill.present && (
                              <span className="shrink-0 rounded bg-amber-100 px-1 py-0.5 text-[9.5px] font-medium uppercase text-amber-700 dark:bg-amber-900/30 dark:text-amber-400">
                                {t("missing")}
                              </span>
                            )}
                          </div>
                          {skill.description && (
                            <p className="mt-0.5 line-clamp-1 text-[11.5px] text-[var(--muted-foreground)]">
                              {skill.description}
                            </p>
                          )}
                        </button>
                        <div className="flex shrink-0 items-center gap-1">
                          <Tooltip label={t("View skill")} side="top">
                            <button
                              onClick={() => void handleViewTestlab(skill)}
                              className="rounded-md p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                              aria-label={t("View skill")}
                            >
                              <Eye size={13} />
                            </button>
                          </Tooltip>
                          <Toggle
                            checked={skill.enabled}
                            disabled={Boolean(toggling[skill.slug]) || !skill.present}
                            onChange={(next) => void handleToggleTestlab(skill, next)}
                          />
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
                <SkillEvolutionSection
                  agent={agentName}
                  agentLabel={testlabAgentLabel(agentName)}
                  policy={evolutionPolicies[agentName]}
                  onPolicyChange={handleEvolutionPolicyChange}
                  onChanged={handleEvolutionChanged}
                />
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Viewer modal — read-only content view, available for every skill */}
      {viewer && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--overlay)] p-4"
          role="dialog"
          aria-modal="true"
          onClick={() => setViewer(null)}
        >
          <div
            className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--background)] shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-3 border-b border-[var(--border)] px-5 py-3">
              <div className="flex min-w-0 items-center gap-2">
                <Wand2
                  size={14}
                  className="shrink-0 text-[var(--muted-foreground)]"
                />
                <h3 className="truncate text-[14px] font-semibold text-[var(--foreground)]">
                  {viewer.name}
                </h3>
                {viewer.readOnly ? (
                  <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                    <Lock size={9} />
                    {viewer.source === "admin" ? t("Preset") : t("Built-in")}
                  </span>
                ) : null}
              </div>
              <div className="flex shrink-0 items-center gap-1">
                {viewer.readOnly ? null : (
                  <button
                    onClick={() => {
                      const name = viewer.name;
                      setViewer(null);
                      void openEdit(name);
                    }}
                    className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"

                  >
                    <Pencil size={12} />
                    {t("Edit")}
                  </button>
                )}
                <button
                  onClick={() => setViewer(null)}
                  className="rounded-md p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                >
                  <X size={14} />
                </button>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto px-5 py-4">
              {viewer.description ? (
                <p className="mb-3 text-[13px] leading-relaxed text-[var(--muted-foreground)]">
                  {viewer.description}
                </p>
              ) : null}
              {viewer.loading ? (
                <div className="flex items-center justify-center py-10 text-[var(--muted-foreground)]">
                  <Loader2 size={18} className="animate-spin" />
                </div>
              ) : viewer.error ? (
                <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-700 dark:border-red-900/40 dark:bg-red-950/20 dark:text-red-300">
                  {viewer.error}
                </div>
              ) : (
                <div className="prose-skill text-[13.5px] leading-relaxed text-[var(--foreground)]">
                  <SkillMarkdown content={stripFrontmatter(viewer.content)} />
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* testlab skill viewer modal */}
      {testlabViewer && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--overlay)] p-4"
          role="dialog"
          aria-modal="true"
          onClick={() => setTestlabViewer(null)}
        >
          <div
            className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--background)] shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-3 border-b border-[var(--border)] px-5 py-3">
              <div className="flex min-w-0 items-center gap-2">
                <Puzzle size={14} className="shrink-0 text-[var(--muted-foreground)]" />
                <h3 className="truncate text-[14px] font-semibold text-[var(--foreground)]">
                  {testlabViewer.name}
                </h3>
                <span className="inline-flex shrink-0 items-center rounded-md bg-[var(--muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--muted-foreground)]">
                  {testlabViewer.agentLabel}
                </span>
              </div>
              <button
                onClick={() => setTestlabViewer(null)}
                className="rounded-md p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              >
                <X size={14} />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto px-5 py-4">
              {testlabViewer.description ? (
                <p className="mb-3 text-[13px] leading-relaxed text-[var(--muted-foreground)]">
                  {testlabViewer.description}
                </p>
              ) : null}
              {testlabViewer.loading ? (
                <div className="flex items-center justify-center py-10 text-[var(--muted-foreground)]">
                  <Loader2 size={18} className="animate-spin" />
                </div>
              ) : testlabViewer.error ? (
                <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12.5px] text-red-700 dark:border-red-900/40 dark:bg-red-950/20 dark:text-red-300">
                  {testlabViewer.error}
                </div>
              ) : (
                <div className="prose-skill text-[13.5px] leading-relaxed text-[var(--foreground)]">
                  <SkillMarkdown content={stripFrontmatter(testlabViewer.content)} />
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* New skill from Git — two-step dialog */}
      {nsOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--overlay)] p-4"
          role="dialog"
          aria-modal="true"
        >
          <div className="flex max-h-[90vh] w-full max-w-xl flex-col overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--background)] shadow-2xl">
            <div className="flex items-center justify-between border-b border-[var(--border)] px-5 py-3">
              <div className="flex items-center gap-2">
                <Github size={14} className="text-[var(--muted-foreground)]" />
                <h3 className="text-[14px] font-semibold text-[var(--foreground)]">
                  {t("New skill from Git")}
                </h3>
              </div>
              <button
                onClick={() => {
                  setNsOpen(false);
                  resetNs();
                }}
                className="rounded-md p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              >
                <X size={14} />
              </button>
            </div>

            <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
              {/* Step 1: repo coordinates + scan */}
              <div className="space-y-3">
                <div>
                  <label className="mb-1 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                    {t("Repository URL")}
                  </label>
                  <input
                    value={nsUrl}
                    onChange={(e) => setNsUrl(e.target.value)}
                    placeholder="https://github.com/owner/repo (or .../tree/branch/path)"
                    className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-[13px] outline-none transition-colors focus:border-[var(--foreground)]/25"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                    {t("Subdirectory (optional)")}
                  </label>
                  <input
                    value={nsSubdir}
                    onChange={(e) => setNsSubdir(e.target.value)}
                    placeholder="e.g. skills/"
                    className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-[13px] outline-none transition-colors focus:border-[var(--foreground)]/25"
                  />
                </div>
                <button
                  onClick={() => void handleScanRepo()}
                  disabled={nsScanning || !nsUrl.trim()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--muted)]/40 px-3 py-1.5 text-[12.5px] font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)] disabled:opacity-40"
                >
                  {nsScanning && <Loader2 size={12} className="animate-spin" />}
                  {nsCandidates ? t("Rescan repository") : t("Scan repository")}
                </button>
              </div>

              {/* Step 2: candidate + name + agents */}
              {nsCandidates && (
                <div className="space-y-4 border-t border-[var(--border)]/60 pt-4">
                  <div>
                    <label className="mb-1.5 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                      {t("Skill candidates")} ({nsCandidates.length})
                    </label>
                    {nsCandidates.length === 0 ? (
                      <p className="text-[12px] italic text-[var(--muted-foreground)]">
                        {t("No SKILL.md found in this repository.")}
                      </p>
                    ) : (
                      <div className="max-h-36 space-y-1 overflow-y-auto rounded-lg border border-[var(--border)] bg-[var(--card)] p-1.5">
                        {nsCandidates.map((c) => (
                          <label
                            key={c.in_repo_path}
                            className={`flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[12.5px] transition-colors ${
                              nsSelected === c.in_repo_path
                                ? "bg-[var(--muted)]"
                                : "hover:bg-[var(--muted)]/50"
                            }`}
                          >
                            <input
                              type="radio"
                              name="ns-candidate"
                              checked={nsSelected === c.in_repo_path}
                              onChange={() => {
                                setNsSelected(c.in_repo_path);
                                if (!nsName) setNsName(c.dir_name);
                              }}
                              className="accent-[var(--foreground)]"
                            />
                            <span className="truncate font-mono text-[11.5px] text-[var(--foreground)]">
                              {c.in_repo_path}
                            </span>
                          </label>
                        ))}
                      </div>
                    )}
                  </div>

                  <div>
                    <label className="mb-1 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                      {t("Skill name")}
                    </label>
                    <input
                      value={nsName}
                      onChange={(e) => setNsName(slugifySkillName(e.target.value))}
                      placeholder={t("Defaults to the directory name")}
                      className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-[13px] outline-none transition-colors focus:border-[var(--foreground)]/25"
                    />
                  </div>

                  <div>
                    <label className="mb-1.5 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                      {t("Install to agents")}
                    </label>
                    <div className="grid grid-cols-2 gap-1.5">
                      {testlabAgents.map((a) => {
                        const active = nsAgents.has(a.name);
                        return (
                          <button
                            key={a.name}
                            type="button"
                            onClick={() =>
                              setNsAgents((prev) => {
                                const next = new Set(prev);
                                if (next.has(a.name)) next.delete(a.name);
                                else next.add(a.name);
                                return next;
                              })
                            }
                            className={`flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[12px] transition-colors ${
                              active
                                ? "border-[var(--foreground)]/40 bg-[var(--muted)] text-[var(--foreground)]"
                                : "border-[var(--border)] text-[var(--muted-foreground)] hover:border-[var(--foreground)]/25 hover:text-[var(--foreground)]"
                            }`}
                          >
                            {active ? (
                              <Check size={11} strokeWidth={2.4} />
                            ) : (
                              <span className="inline-flex h-2.5 w-2.5 rounded-sm border border-current opacity-50" />
                            )}
                            {a.label}
                          </button>
                        );
                      })}
                    </div>
                    <p className="mt-1.5 text-[11px] leading-relaxed text-[var(--muted-foreground)]/70">
                      {t("The skill directory is copied into each selected agent's skill group and becomes active immediately.")}
                    </p>
                  </div>
                </div>
              )}
            </div>

            <div className="flex items-center justify-end gap-2 border-t border-[var(--border)] px-5 py-3">
              <button
                onClick={() => {
                  setNsOpen(false);
                  resetNs();
                }}
                className="rounded-md px-3 py-1.5 text-[12px] font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              >
                {t("Cancel")}
              </button>
              <button
                onClick={() => void handleInstallToAgents()}
                disabled={nsInstalling || !nsSelected || nsAgents.size === 0}
                className="inline-flex items-center gap-1.5 rounded-md bg-[var(--foreground)] px-3.5 py-1.5 text-[12px] font-medium text-[var(--background)] transition-opacity hover:opacity-90 disabled:opacity-40"
              >
                {nsInstalling && <Loader2 size={12} className="animate-spin" />}
                {t("Install to {{count}} agent(s)", { count: nsAgents.size })}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Editor modal */}
      {editor && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--overlay)] p-4"
          role="dialog"
          aria-modal="true"
        >
          <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--background)] shadow-2xl">
            <div className="flex items-center justify-between border-b border-[var(--border)] px-5 py-3">
              <div className="flex items-center gap-2">
                <Wand2 size={14} className="text-[var(--muted-foreground)]" />
                <h3 className="text-[14px] font-semibold text-[var(--foreground)]">
                  {editor.mode === "create" ? t("New skill") : t("Edit skill")}
                </h3>
              </div>
              <button
                onClick={() => setEditor(null)}
                className="rounded-md p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              >
                <X size={14} />
              </button>
            </div>

            <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
              <div>
                <label className="mb-1 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                  {t("Name")}
                </label>
                <input
                  value={editor.name}
                  onChange={(e) =>
                    setEditor({
                      ...editor,
                      name: slugifySkillName(e.target.value),
                    })
                  }
                  placeholder={t("e.g. socratic-math-mentor")}
                  className={`w-full rounded-lg border bg-[var(--background)] px-3 py-2 text-[13px] outline-none transition-colors focus:border-[var(--foreground)]/25 ${
                    editorNameInvalid
                      ? "border-red-400 dark:border-red-600"
                      : "border-[var(--border)]"
                  }`}
                />
                <p
                  className={`mt-1 text-[11px] transition-colors ${
                    editorNameInvalid
                      ? "text-red-500 dark:text-red-400"
                      : "text-[var(--muted-foreground)]/70"
                  }`}
                >
                  {t("Lowercase letters, digits, and hyphens only.")}
                </p>
              </div>

              <div>
                <label className="mb-1 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                  {t("Description")}
                </label>
                <input
                  value={editor.description}
                  onChange={(e) =>
                    setEditor({ ...editor, description: e.target.value })
                  }
                  placeholder={t("Short summary used by Auto mode")}
                  className="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-[13px] outline-none transition-colors focus:border-[var(--foreground)]/25"
                />
              </div>

              <div>
                <label className="mb-1 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                  {t("Tags")}
                </label>
                <div className="flex flex-wrap gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--background)] p-2">
                  {availableTagsForEditor.length === 0 && (
                    <span className="px-1 text-[11px] italic text-[var(--muted-foreground)]/70">
                      {t("No tags yet — add one below.")}
                    </span>
                  )}
                  {availableTagsForEditor.map((tag) => {
                    const active = editor.tags.includes(tag);
                    return (
                      <button
                        key={tag}
                        type="button"
                        onClick={() => toggleEditorTag(tag)}
                        className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] transition-colors ${
                          active
                            ? "bg-[var(--foreground)] text-[var(--background)]"
                            : "border border-[var(--border)] bg-[var(--card)] text-[var(--muted-foreground)] hover:border-[var(--foreground)]/30 hover:text-[var(--foreground)]"
                        }`}
                      >
                        {active ? (
                          <Check size={10} strokeWidth={2.4} />
                        ) : (
                          <span className="inline-flex h-1.5 w-1.5 rounded-full bg-current opacity-50" />
                        )}
                        {tag}
                      </button>
                    );
                  })}
                </div>
                <div className="mt-2 flex items-center gap-1.5">
                  <input
                    value={editorTagDraft}
                    onChange={(e) => setEditorTagDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        void handleCreateEditorTag();
                      }
                    }}
                    placeholder={t("Add a tag...")}
                    className="flex-1 rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-1.5 text-[12px] text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)]"
                  />
                  <button
                    type="button"
                    onClick={() => void handleCreateEditorTag()}
                    disabled={!editorTagDraft.trim()}
                    className="inline-flex items-center gap-1 rounded-lg border border-[var(--border)] bg-[var(--muted)]/40 px-2.5 py-1.5 text-[12px] font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)] disabled:opacity-40"
                  >
                    <Plus size={12} strokeWidth={2.2} />
                    {t("Add")}
                  </button>
                </div>
              </div>

              <div>
                <label className="mb-1 block text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                  {t("Markdown body")}
                </label>
                <textarea
                  value={editor.content}
                  onChange={(e) =>
                    setEditor({ ...editor, content: e.target.value })
                  }
                  rows={14}
                  spellCheck={false}
                  className="w-full resize-y rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 font-mono text-[12px] leading-relaxed outline-none transition-colors focus:border-[var(--foreground)]/25"
                />
                <p className="mt-1 text-[11px] text-[var(--muted-foreground)]/70">
                  {t(
                    "YAML frontmatter is optional and is auto-managed for name, description, and tags.",
                  )}
                </p>
              </div>

              {editor.error && (
                <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
                  {editor.error}
                </div>
              )}
            </div>

            <div className="flex items-center justify-end gap-2 border-t border-[var(--border)] px-5 py-3">
              <button
                onClick={() => setEditor(null)}
                className="rounded-md px-3 py-1.5 text-[12px] font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              >
                {t("Cancel")}
              </button>
              <button
                onClick={() => void handleSave()}
                disabled={editor.saving}
                className="inline-flex items-center gap-1.5 rounded-md bg-[var(--foreground)] px-3.5 py-1.5 text-[12px] font-medium text-[var(--background)] transition-opacity hover:opacity-90 disabled:opacity-50"
              >
                {editor.saving && (
                  <Loader2 size={12} className="animate-spin" />
                )}
                {t("Save")}
              </button>
            </div>
          </div>
        </div>
      )}

      {importOpen && (
        <EduHubImportModal
          onClose={() => setImportOpen(false)}
          onInstalled={() => void load()}
          installedNames={new Set(skills.map((s) => s.name))}
        />
      )}
    </div>
  );
}

interface TagFilterChipProps {
  label: string;
  count: number;
  active: boolean;
  onClick: () => void;
  muted?: boolean;
}

function TagFilterChip({
  label,
  count,
  active,
  onClick,
  muted,
}: TagFilterChipProps) {
  return (
    <button
      onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[12px] font-medium transition-colors ${
        active
          ? "border-[var(--foreground)] bg-[var(--foreground)] text-[var(--background)]"
          : muted
            ? "border-dashed border-[var(--border)] text-[var(--muted-foreground)]/80 hover:text-[var(--foreground)]"
            : "border-[var(--border)] text-[var(--muted-foreground)] hover:border-[var(--foreground)]/30 hover:text-[var(--foreground)]"
      }`}
    >
      {label}
      <span
        className={`tabular-nums ${
          active ? "opacity-80" : "text-[var(--muted-foreground)]/70"
        }`}
      >
        {count}
      </span>
    </button>
  );
}
