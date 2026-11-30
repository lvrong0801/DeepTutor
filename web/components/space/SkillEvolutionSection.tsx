"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2, RefreshCw, RotateCcw, ShieldAlert } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuthStatus } from "@/hooks/useAuthStatus";
import { Dialog } from "@/shared/ui/Dialog";
import {
  adoptSkillEvolutionCandidate,
  evaluateSkillEvolutionCandidate,
  getSkillEvolutionCandidate,
  getSkillEvolutionJob,
  listSkillEvolutionCandidates,
  rejectSkillEvolutionCandidate,
  revertSkillEvolution,
  setSkillEvolutionLearning,
  type SkillEvolutionAgent,
  type SkillEvolutionCandidateDetail,
  type SkillEvolutionCandidateSummary,
  type SkillEvolutionFrozenCase,
  type SkillEvolutionJob,
} from "@/lib/skills-api";

interface DetailState {
  id: string;
  candidate: SkillEvolutionCandidateDetail | null;
  loading: boolean;
}

type CandidateAction = "evaluate" | "adopt" | "reject" | "revert";

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function canEvaluate(status: string): boolean {
  return ["draft", "failed", "blocked", "error", "stale"].includes(status);
}

function isHistorical(status: string): boolean {
  return ["adopted", "superseded", "rolled_back"].includes(status);
}

function parseFrozenCases(value: string): SkillEvolutionFrozenCase[] | null {
  if (!value.trim()) return null;
  const parsed: unknown = JSON.parse(value);
  if (
    !Array.isArray(parsed) ||
    parsed.some((item) => !item || typeof item !== "object" || Array.isArray(item))
  ) {
    throw new Error("invalid frozen cases");
  }
  return parsed as SkillEvolutionFrozenCase[];
}

export default function SkillEvolutionSection({
  agent,
  agentLabel,
  policy,
  onPolicyChange,
  onChanged,
}: {
  agent: string;
  agentLabel: string;
  policy?: SkillEvolutionAgent;
  onPolicyChange: (policy: SkillEvolutionAgent) => void;
  onChanged?: () => void | Promise<void>;
}) {
  const { t } = useTranslation();
  const { isAdmin, loading: authLoading } = useAuthStatus();
  const [candidates, setCandidates] = useState<SkillEvolutionCandidateSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [detail, setDetail] = useState<DetailState | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [frozenCases, setFrozenCases] = useState("");
  const [job, setJob] = useState<SkillEvolutionJob | Pick<SkillEvolutionJob, "id" | "status"> | null>(
    null,
  );

  const loadCandidates = useCallback(
    async (showLoading = true) => {
      if (authLoading || !isAdmin) return;
      if (showLoading) setLoading(true);
      setListError(null);
      try {
        const response = await listSkillEvolutionCandidates(agent);
        setCandidates(response.items);
      } catch (error) {
        setListError(errorMessage(error));
      } finally {
        if (showLoading) setLoading(false);
      }
    },
    [agent, authLoading, isAdmin],
  );

  useEffect(() => {
    setCandidates([]);
    setDetail(null);
    setDetailError(null);
    setListError(null);
    setJob(null);
    if (!authLoading && isAdmin) void loadCandidates();
  }, [agent, authLoading, isAdmin, loadCandidates]);

  const loadCandidate = useCallback(
    async (candidateId: string, preserve = false) => {
      setDetail(
        preserve && detail
          ? { ...detail, loading: true }
          : { id: candidateId, candidate: null, loading: true },
      );
      if (!preserve) {
        setDetailError(null);
        setReason("");
        setFrozenCases("");
        setJob(null);
      }
      try {
        const candidate = await getSkillEvolutionCandidate(agent, candidateId);
        setDetail({ id: candidateId, candidate, loading: false });
      } catch (error) {
        setDetailError(errorMessage(error));
        setDetail((current) => (current ? { ...current, loading: false } : current));
      }
    },
    [agent, detail],
  );

  const changeLearning = async (enabled: boolean) => {
    if (!policy || busy) return;
    setBusy("learning");
    setListError(null);
    try {
      const next = await setSkillEvolutionLearning(agent, enabled, policy.revision);
      onPolicyChange({ ...policy, ...next });
    } catch (error) {
      setListError(errorMessage(error));
    } finally {
      setBusy(null);
    }
  };

  const runCandidateAction = async (
    action: CandidateAction,
    candidate: SkillEvolutionCandidateDetail,
  ) => {
    if (busy) return;
    let cases: SkillEvolutionFrozenCase[] | null = null;
    if (action === "evaluate") {
      try {
        cases = parseFrozenCases(frozenCases);
      } catch {
        setDetailError(t("evolution.invalidFrozenCases"));
        return;
      }
    }
    setBusy(`${action}:${candidate.id}`);
    setDetailError(null);
    try {
      if (action === "evaluate") {
        const queued = await evaluateSkillEvolutionCandidate(agent, candidate.id, cases);
        setJob({ id: queued.job_id, status: queued.status });
      } else if (action === "adopt") {
        if (candidate.status !== "ready") return;
        await adoptSkillEvolutionCandidate(
          agent,
          candidate.id,
          candidate.deployment_revision,
          reason,
        );
      } else if (action === "reject") {
        await rejectSkillEvolutionCandidate(
          agent,
          candidate.id,
          candidate.deployment_revision,
          reason,
        );
      } else {
        await revertSkillEvolution(agent, {
          skillKey: candidate.skill_key,
          targetRevisionId: candidate.id,
          expectedDeploymentRevision: candidate.deployment_revision,
          reason,
        });
      }
      await loadCandidates(false);
      await loadCandidate(candidate.id, true);
      if (action !== "evaluate") await onChanged?.();
    } catch (error) {
      setDetailError(errorMessage(error));
    } finally {
      setBusy(null);
    }
  };

  const checkJobOnce = async () => {
    if (!job || busy) return;
    setBusy(`job:${job.id}`);
    setDetailError(null);
    try {
      const current = await getSkillEvolutionJob(job.id);
      setJob(current);
      if (["done", "error", "interrupted", "cancelled"].includes(current.status)) {
        await loadCandidates(false);
        if (detail) await loadCandidate(detail.id, true);
      }
    } catch (error) {
      setDetailError(errorMessage(error));
    } finally {
      setBusy(null);
    }
  };

  const candidateInstance = detail?.candidate;

  return (
    <section
      aria-label={`${t("evolution.title")}: ${agentLabel}`}
      className="border-t border-[var(--border)]/60 bg-[var(--muted)]/10 px-4 py-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <h3 className="text-[12.5px] font-semibold text-[var(--foreground)]">
            {t("evolution.title")}
          </h3>
          <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px] tabular-nums text-[var(--muted-foreground)]">
            {t("evolution.pending", { count: policy?.pending_count ?? 0 })}
          </span>
        </div>
        {!authLoading && isAdmin && (
          <label className="flex items-center gap-2 text-[11px] text-[var(--muted-foreground)]">
            <span>{t("evolution.learning")}</span>
            <button
              type="button"
              role="switch"
              aria-label={t("evolution.learning")}
              aria-checked={policy?.enabled ?? false}
              disabled={!policy || Boolean(busy)}
              onClick={() => void changeLearning(!(policy?.enabled ?? false))}
              className={`relative h-5 w-9 rounded-full transition-colors disabled:opacity-40 ${
                policy?.enabled ? "bg-[var(--foreground)]" : "bg-[var(--border)]"
              }`}
            >
              <span
                className={`absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-[var(--background)] shadow-sm transition-transform ${
                  policy?.enabled ? "translate-x-4" : "translate-x-0"
                }`}
              />
            </button>
          </label>
        )}
      </div>

      {authLoading ? (
        <p className="mt-3 text-[11.5px] text-[var(--muted-foreground)]" role="status">
          {t("evolution.checkingAdmin")}
        </p>
      ) : !isAdmin ? (
        <div className="mt-3 flex items-start gap-2 rounded-lg border border-[var(--border)] bg-[var(--card)] px-3 py-2 text-[11.5px] text-[var(--muted-foreground)]">
          <ShieldAlert size={14} className="mt-0.5 shrink-0" />
          <p>{t("evolution.adminRequired")}</p>
        </div>
      ) : (
        <>
          {!policy && (
            <p className="mt-3 text-[11.5px] text-amber-700 dark:text-amber-400">
              {t("evolution.policyUnavailable")}
            </p>
          )}
          {listError && (
            <p
              role="alert"
              className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[11.5px] text-red-700 dark:border-red-900/40 dark:bg-red-950/20 dark:text-red-300"
            >
              {listError}
            </p>
          )}
          <div className="mt-3 flex items-center justify-between gap-2">
            <h4 className="text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
              {t("evolution.candidates")}
            </h4>
            <button
              type="button"
              onClick={() => void loadCandidates()}
              disabled={Boolean(busy) || loading}
              aria-label={t("evolution.refreshCandidates")}
              className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[11px] text-[var(--muted-foreground)] hover:bg-[var(--muted)] disabled:opacity-50"
            >
              {loading ? (
                <Loader2 size={12} className="animate-spin" />
              ) : (
                <RefreshCw size={12} />
              )}
              {t("Refresh")}
            </button>
          </div>
          {candidates.length === 0 && !loading ? (
            <p className="py-3 text-[11.5px] text-[var(--muted-foreground)]">
              {t("evolution.noCandidates")}
            </p>
          ) : (
            <ul className="mt-1 divide-y divide-[var(--border)]/50">
              {candidates.map((candidate) => (
                <li key={candidate.id} className="py-1.5">
                  <button
                    type="button"
                    onClick={() => void loadCandidate(candidate.id)}
                    aria-label={t("evolution.reviewCandidate", {
                      skill: candidate.skill_key,
                      revision: candidate.revision_no,
                    })}
                    className="flex w-full flex-wrap items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-[var(--muted)]"
                  >
                    <span className="min-w-0 flex-1 truncate font-mono text-[11.5px] text-[var(--foreground)]">
                      {candidate.skill_key}
                    </span>
                    <span className="text-[11px] tabular-nums text-[var(--muted-foreground)]">
                      #{candidate.revision_no}
                    </span>
                    <span className="rounded bg-[var(--muted)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--muted-foreground)]">
                      {candidate.status}
                    </span>
                    <span className="text-[10px] uppercase text-[var(--muted-foreground)]">
                      {candidate.operation}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {detail && (
        <Dialog
          open={Boolean(detail)}
          size="xl"
          onClose={() => setDetail(null)}
          closeLabel={t("evolution.closeReview")}
          title={candidateInstance
            ? `${candidateInstance.skill_key} · #${candidateInstance.revision_no}`
            : t("evolution.reviewDialog")}
          description={candidateInstance
            ? `${candidateInstance.status} · ${candidateInstance.operation} · ${t("evolution.deploymentRevision", { revision: candidateInstance.deployment_revision })}`
            : undefined}
        >

            <div className="space-y-4">
              {detailError && (
                <div
                  role="alert"
                  className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700 dark:border-red-900/40 dark:bg-red-950/20 dark:text-red-300"
                >
                  {detailError}
                </div>
              )}
              {busy && (
                <p role="status" className="flex items-center gap-1.5 text-[11.5px] text-[var(--muted-foreground)]">
                  <Loader2 size={12} className="animate-spin" />
                  {t("evolution.requestPending")}
                </p>
              )}
              {detail.loading && !candidateInstance ? (
                <div className="flex items-center justify-center py-12 text-[var(--muted-foreground)]">
                  <Loader2 size={18} className="animate-spin" />
                </div>
              ) : candidateInstance ? (
                <>
                  <section>
                    <h4 className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                      {t("evolution.skillDocument")}
                    </h4>
                    <pre
                      aria-label={t("evolution.skillDocument")}
                      className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--border)] bg-[var(--muted)]/30 p-3 font-mono text-[11.5px] text-[var(--foreground)]"
                    >
                      {candidateInstance.content}
                    </pre>
                  </section>

                  <section>
                    <h4 className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                      {t("evolution.diff")}
                    </h4>
                    <pre
                      aria-label={t("evolution.diff")}
                      className="max-h-56 overflow-auto whitespace-pre rounded-lg border border-[var(--border)] bg-[var(--muted)]/30 p-3 font-mono text-[11.5px] text-[var(--foreground)]"
                    >
                      {candidateInstance.diff || t("evolution.noDiff")}
                    </pre>
                  </section>

                  <div className="grid gap-4 md:grid-cols-2">
                    <section>
                      <h4 className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                        {t("evolution.sourceExecutions")}
                      </h4>
                      {candidateInstance.source_execution_ids.length ? (
                        <ul className="space-y-1">
                          {candidateInstance.source_execution_ids.map((id) => (
                            <li key={id} className="break-all font-mono text-[11px] text-[var(--foreground)]">
                              {id}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="text-[11.5px] text-[var(--muted-foreground)]">
                          {t("evolution.none")}
                        </p>
                      )}
                    </section>
                    <section>
                      <h4 className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                        {t("evolution.bundleHash")}
                      </h4>
                      <code className="break-all text-[11px] text-[var(--foreground)]">
                        {candidateInstance.bundle_sha256}
                      </code>
                    </section>
                  </div>

                  <section>
                    <h4 className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                      {t("evolution.evaluationReport")}
                    </h4>
                    <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--border)] bg-[var(--muted)]/30 p-3 font-mono text-[11px] text-[var(--foreground)]">
                      {JSON.stringify(candidateInstance.evaluation_summary, null, 2)}
                    </pre>
                  </section>

                  <section>
                    <h4 className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                      {t("evolution.packageFiles")}
                    </h4>
                    <ul className="space-y-1">
                      {candidateInstance.files.map((file) => (
                        <li key={file.path} className="break-all font-mono text-[10.5px] text-[var(--muted-foreground)]">
                          {file.path} · {file.size} B · {file.sha256}
                        </li>
                      ))}
                    </ul>
                  </section>

                  {candidateInstance.reason && (
                    <section>
                      <h4 className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                        {t("evolution.candidateReason")}
                      </h4>
                      <p className="whitespace-pre-wrap text-[12px] text-[var(--foreground)]">
                        {candidateInstance.reason}
                      </p>
                    </section>
                  )}

                  <div className="grid gap-3 border-t border-[var(--border)]/60 pt-4 md:grid-cols-2">
                    <label className="text-[11.5px] text-[var(--muted-foreground)]">
                      {t("evolution.frozenCases")}
                      <textarea
                        aria-label={t("evolution.frozenCases")}
                        value={frozenCases}
                        onChange={(event) => setFrozenCases(event.target.value)}
                        disabled={!canEvaluate(candidateInstance.status) || Boolean(busy)}
                        placeholder={t("evolution.frozenCasesPlaceholder")}
                        className="mt-1 min-h-20 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-2.5 py-2 font-mono text-[11px] outline-none disabled:opacity-50"
                      />
                    </label>
                    <label className="text-[11.5px] text-[var(--muted-foreground)]">
                      {t("evolution.reviewReason")}
                      <textarea
                        aria-label={t("evolution.reviewReason")}
                        value={reason}
                        onChange={(event) => setReason(event.target.value)}
                        disabled={Boolean(busy)}
                        className="mt-1 min-h-20 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-2.5 py-2 text-[11.5px] outline-none disabled:opacity-50"
                      />
                    </label>
                  </div>

                  {job && (
                    <div className="rounded-lg border border-[var(--border)] bg-[var(--card)] p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <p role="status" className="text-[11.5px] text-[var(--foreground)]">
                          {t("evolution.jobStatus", { status: job.status })}
                        </p>
                        <button
                          type="button"
                          onClick={() => void checkJobOnce()}
                          disabled={Boolean(busy)}
                          className="rounded-md border border-[var(--border)] px-2 py-1 text-[11px] text-[var(--foreground)] disabled:opacity-50"
                        >
                          {t("evolution.checkJobOnce")}
                        </button>
                      </div>
                      <code className="mt-1 block break-all text-[10px] text-[var(--muted-foreground)]">
                        {job.id}
                      </code>
                      {("error" in job ? job.error : "") && (
                        <p role="alert" className="mt-2 text-[11.5px] text-red-700 dark:text-red-300">
                          {("error" in job ? job.error : "")}
                        </p>
                      )}
                    </div>
                  )}

                  <div className="flex flex-wrap items-center justify-end gap-2 border-t border-[var(--border)]/60 pt-4">
                    <button
                      type="button"
                      onClick={() => void runCandidateAction("evaluate", candidateInstance)}
                      disabled={!canEvaluate(candidateInstance.status) || Boolean(busy)}
                      className="rounded-lg border border-[var(--border)] px-3 py-1.5 text-[12px] text-[var(--foreground)] disabled:opacity-40"
                    >
                      {t("evolution.evaluate")}
                    </button>
                    {!isHistorical(candidateInstance.status) && (
                      <button
                        type="button"
                        onClick={() => void runCandidateAction("reject", candidateInstance)}
                        disabled={Boolean(busy)}
                        className="rounded-lg border border-red-200 px-3 py-1.5 text-[12px] text-red-700 disabled:opacity-40 dark:border-red-900/40 dark:text-red-300"
                      >
                        {t("evolution.reject")}
                      </button>
                    )}
                    {(candidateInstance.status === "adopted" ||
                      candidateInstance.status === "superseded") && (
                      <button
                        type="button"
                        onClick={() => void runCandidateAction("revert", candidateInstance)}
                        disabled={Boolean(busy)}
                        className="inline-flex items-center gap-1 rounded-lg border border-[var(--border)] px-3 py-1.5 text-[12px] text-[var(--foreground)] disabled:opacity-40"
                      >
                        <RotateCcw size={12} />
                        {t("evolution.revert")}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => void runCandidateAction("adopt", candidateInstance)}
                      disabled={candidateInstance.status !== "ready" || Boolean(busy)}
                      className="rounded-lg bg-[var(--foreground)] px-3 py-1.5 text-[12px] text-[var(--background)] disabled:opacity-40"
                    >
                      {t("evolution.adopt")}
                    </button>
                  </div>
                </>
              ) : null}
            </div>
        </Dialog>
      )}
    </section>
  );
}
