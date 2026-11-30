"use client";

import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  AlertCircle,
  CheckCircle2,
  FolderKanban,
  Loader2,
  Save,
} from "lucide-react";
import { getProjects } from "@/features/testlab/legacy/lib/api/projects";
import {
  listUserProjectMemberships,
  replaceUserProjectMemberships,
} from "@/features/testlab/legacy/lib/api/rbac";
import type { ProjectInfo } from "@/features/testlab/legacy/lib/api/types";

interface Props {
  /**
   * 基座 JSON 账号 username。admin 建账号流程会让基座账号和 testlab PG 账号
   * 共享同一份 username,后端就按 username 找 PG user 再读写 project_members。
   */
  username: string;
}

export function ProjectMembershipEditor({ username }: Props) {
  const { t } = useTranslation();
  const [projects, setProjects] = useState<ProjectInfo[]>([]);
  const [memberOf, setMemberOf] = useState<Set<string>>(new Set());
  const [ownerOf, setOwnerOf] = useState<Set<string>>(new Set());
  const [saved, setSaved] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [savedNow, setSavedNow] = useState(false);
  const [unsupported, setUnsupported] = useState(false);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      getProjects({ page_size: 100 }).then((r) => r.data ?? []),
      listUserProjectMemberships(username),
    ])
      .then(([all, mine]) => {
        if (cancelled) return;
        setProjects(all);
        setMemberOf(new Set(mine.map((m) => m.project_identifier)));
        setOwnerOf(
          new Set(mine.filter((m) => m.role === "owner").map((m) => m.project_identifier)),
        );
        setSaved(JSON.stringify(mine.map((m) => m.project_identifier).sort()));
      })
      .catch((err) => {
        if (cancelled) return;
        const msg = err instanceof Error ? err.message : String(err);
        // testlab 侧还没建这个账号(纯基座账号):显示禁用提示,不弹错。
        // 后端目前返 404 detail 带 "在 testlab 不存在" / "不存在"
        if (/不存在|not found|404/i.test(msg)) {
          setUnsupported(true);
        } else {
          setError(msg);
        }
      })
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [username]);

  const dirty = useMemo(
    () =>
      Boolean(saved) &&
      saved !== JSON.stringify(Array.from(memberOf).sort()),
    [memberOf, saved],
  );

  const toggle = (identifier: string, checked: boolean) => {
    setSavedNow(false);
    setMemberOf((current) => {
      const next = new Set(current);
      if (checked) next.add(identifier);
      else next.delete(identifier);
      return next;
    });
  };

  const save = async () => {
    setSaving(true);
    setError("");
    try {
      const next = await replaceUserProjectMemberships(
        username,
        Array.from(memberOf),
      );
      // 有 owner 保护的项目可能没生效(后端 400 整体回滚),
      // 但如果真成功,就把 ownerOf 也按最新返回刷新
      setSaved(JSON.stringify(next.map((m) => m.project_identifier).sort()));
      setMemberOf(new Set(next.map((m) => m.project_identifier)));
      setOwnerOf(
        new Set(next.filter((m) => m.role === "owner").map((m) => m.project_identifier)),
      );
      setSavedNow(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="flex items-center gap-2 border-t border-[var(--border)] px-5 py-4 text-xs text-[var(--muted-foreground)]">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />{" "}
        {t("Loading project memberships…")}
      </div>
    );
  }

  if (unsupported) {
    return (
      <section className="border-t border-[var(--border)] bg-[var(--background)]/40 px-5 py-4">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-[var(--foreground)]">
          <FolderKanban className="h-4 w-4" /> {t("Project memberships")}
        </h3>
        <p className="mt-1 text-xs text-[var(--muted-foreground)]">
          {t(
            "This account has no testlab backend record yet. Create it via the testlab login flow first, or use the unified Add user dialog.",
          )}
        </p>
      </section>
    );
  }

  return (
    <section className="border-t border-[var(--border)] bg-[var(--background)]/40 px-5 py-4">
      <div className="mb-3 flex items-start justify-between gap-4">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold text-[var(--foreground)]">
            <FolderKanban className="h-4 w-4" /> {t("Project memberships")}
          </h3>
          <p className="mt-1 text-xs text-[var(--muted-foreground)]">
            {t(
              "Controls which testlab projects this user can see and operate. Each project must keep at least one owner.",
            )}
          </p>
        </div>
        <button
          type="button"
          onClick={() => void save()}
          disabled={!dirty || saving}
          className="inline-flex items-center gap-1.5 rounded-md bg-[var(--primary)] px-3 py-1.5 text-xs font-medium text-[var(--primary-foreground)] disabled:opacity-40"
        >
          {saving ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Save className="h-3.5 w-3.5" />
          )}
          {t("Save")}
        </button>
      </div>

      {projects.length === 0 ? (
        <p className="rounded-lg border border-dashed border-[var(--border)] p-4 text-center text-xs text-[var(--muted-foreground)]">
          {t("No testlab projects are available yet.")}
        </p>
      ) : (
        <div className="max-h-64 space-y-1 overflow-y-auto">
          {projects.map((p) => {
            const isOwner = ownerOf.has(p.identifier);
            const checked = memberOf.has(p.identifier);
            return (
              <label
                key={p.identifier}
                className="flex items-center gap-3 rounded-lg border border-[var(--border)]/60 px-3 py-2 text-xs"
              >
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={isOwner || saving}
                  onChange={(e) => toggle(p.identifier, e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-[var(--border)] accent-[var(--foreground)] disabled:cursor-not-allowed disabled:opacity-50"
                />
                <span className="min-w-0 flex-1 truncate font-medium text-[var(--foreground)]">
                  {p.name}
                </span>
                <span className="shrink-0 font-mono text-[10px] text-[var(--muted-foreground)]">
                  {p.identifier}
                </span>
                {isOwner && (
                  <span
                    className="shrink-0 rounded-full bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-600 dark:text-amber-400"
                    title={t("Owner cannot be removed from here")}
                  >
                    {t("owner")}
                  </span>
                )}
              </label>
            );
          })}
        </div>
      )}

      {error ? (
        <p className="mt-3 flex items-center gap-1.5 text-xs text-red-600">
          <AlertCircle className="h-3.5 w-3.5" />
          {error}
        </p>
      ) : savedNow ? (
        <p className="mt-3 flex items-center gap-1.5 text-xs text-emerald-600">
          <CheckCircle2 className="h-3.5 w-3.5" />
          {t("Saved")}
        </p>
      ) : dirty ? (
        <p className="mt-3 text-xs text-amber-600">
          {t("Unsaved project membership changes")}
        </p>
      ) : null}
    </section>
  );
}
