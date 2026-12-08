import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, ApiError, type AuditFilters } from "../../lib/api";
import { useToasts } from "../../lib/toast";
import { Spinner } from "../ui";

/**
 * "Apply the current scorecard to calls that were already processed."
 *
 * Nothing is uploaded again. The dialog first shows what would happen (a preview that
 * changes nothing), split by what each call needs: an instant recalculation, a fresh look
 * by the AI, or nothing. A score that feeds an incentive only changes when someone presses
 * Apply here.
 */
export function ReapplyDialog({
  portfolioId,
  filters,
  scope,
  onClose,
}: {
  portfolioId: string;
  filters: AuditFilters;
  scope: string;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const push = useToasts((s) => s.push);
  const [includeUnaudited, setIncludeUnaudited] = useState(true);

  const preview = useQuery({
    queryKey: ["reapply-preview", portfolioId, JSON.stringify(filters), includeUnaudited],
    queryFn: () => api.reapplyScorecard(portfolioId, filters, { dryRun: true, includeUnaudited }),
    retry: false,
    gcTime: 0,
  });

  const apply = useMutation({
    mutationFn: () =>
      api.reapplyScorecard(portfolioId, filters, { dryRun: false, includeUnaudited }),
    onSuccess: (r) => {
      for (const key of ["audits", "audit-stats", "audit", "insights", "calls"])
        qc.invalidateQueries({ queryKey: [key] });
      const ai = r.queued + r.unaudited;
      push(
        [
          r.rescored ? `${r.rescored} call(s) recalculated.` : "",
          ai ? `${ai} call(s) sent to the AI; their scores update as each one finishes.` : "",
        ]
          .filter(Boolean)
          .join(" ") || "Nothing needed changing.",
        "success",
      );
      onClose();
    },
    onError: () => push("Could not apply the scorecard. Nothing was changed.", "error"),
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  const p = preview.data;
  const aiCalls = p ? p.queued + p.unaudited : 0;
  const nothingToDo = !!p && p.rescored + aiCalls === 0;
  const noScorecard = preview.error instanceof ApiError && preview.error.status === 400;

  const Row = ({
    n,
    title,
    children,
    tone,
  }: {
    n: number;
    title: string;
    children: React.ReactNode;
    tone: "good" | "ai" | "muted";
  }) => (
    <li className={`flex gap-3 px-4 py-2.5 ${n === 0 ? "opacity-45" : ""}`}>
      <span
        className={`mt-0.5 w-10 shrink-0 text-right text-lg font-bold tabular-nums ${
          tone === "good" ? "text-emerald-700" : tone === "ai" ? "text-[#8c3a55]" : "text-gray-500"
        }`}
      >
        {n}
      </span>
      <span className="min-w-0">
        <span className="block text-sm font-medium text-ink">{title}</span>
        <span className="block text-xs text-gray-500">{children}</span>
      </span>
    </li>
  );

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/30 p-4"
      onMouseDown={onClose}
    >
      <div
        role="dialog"
        aria-label="Apply the scorecard to past calls"
        className="w-full max-w-lg overflow-hidden rounded-2xl bg-white shadow-2xl"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="border-b border-gray-200 px-5 py-3.5">
          <h2 className="text-base font-semibold text-ink">Apply the scorecard to past calls</h2>
          <p className="mt-0.5 text-xs text-gray-500">
            {p
              ? `“${p.scorecard_name}” v${p.scorecard_version} · calls from ${scope}. Nothing is uploaded again.`
              : `Calls from ${scope}. Nothing is uploaded again.`}
          </p>
        </div>

        {preview.isLoading && (
          <p className="flex items-center gap-2 px-5 py-8 text-sm text-gray-500">
            <Spinner /> Checking what each call needs…
          </p>
        )}
        {preview.error && (
          <p className="px-5 py-8 text-sm text-gray-600">
            {noScorecard
              ? "No QA scorecard is switched on for this process. Switch one on in Setup → QA scorecard first."
              : "Could not check the calls. Please try again."}
          </p>
        )}
        {p && (
          <ul className="divide-y divide-gray-100">
            <Row n={p.rescored} title="Recalculated instantly, no AI" tone="good">
              Only points, severity, scored / monitor-only or the pass mark changed. What the AI
              found on each item is reused.
            </Row>
            <Row n={p.queued} title="Sent back to the AI" tone="ai">
              {p.queued > 0 && p.queued_partial === p.queued
                ? "An item, tracked metric or call type is new or was changed. The AI is asked only about that; every other answer and the coaching note are kept, so a score moves only if a scored item changed."
                : p.queued_partial > 0
                  ? `An item, tracked metric or call type is new or was changed, or the process notes changed. On ${p.queued_partial} of these the AI is asked only about the new entries and everything else is kept; the rest are judged in full.`
                  : "An item, tracked metric or call type is new or was changed, or the process notes changed."}{" "}
              One AI call each, on the recording and transcript already stored.
            </Row>
            <Row n={p.unaudited} title="Audited for the first time" tone="ai">
              <label className="inline-flex cursor-pointer items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={includeUnaudited}
                  onChange={(e) => setIncludeUnaudited(e.target.checked)}
                />
                Include calls that never had a QA audit
              </label>
            </Row>
            <Row n={p.current} title="Already on this version" tone="muted">
              Nothing to do.
            </Row>
            {p.unavailable > 0 && (
              <Row n={p.unavailable} title="Cannot be judged again" tone="muted">
                They need the AI, but the recording and transcript were removed under the
                retention policy. They keep their current score.
              </Row>
            )}
            {p.busy > 0 && (
              <Row n={p.busy} title="Still processing" tone="muted">
                Left alone. Run this again when they finish.
              </Row>
            )}
          </ul>
        )}

        <div className="flex items-center justify-between gap-3 border-t border-gray-200 bg-gray-50/70 px-5 py-3">
          <span className="text-xs text-gray-500">
            {p &&
              (nothingToDo
                ? "Every call is already up to date."
                : aiCalls > 0
                  ? `Uses ${aiCalls} AI call${aiCalls === 1 ? "" : "s"}. ${
                      p.rescored === 0 && p.unaudited === 0 && p.queued_partial === p.queued
                        ? "Stored answers are kept."
                        : "Scores can change for the calls above."
                    }`
                  : "No AI is used. Scores are recalculated for the calls above.")}
          </span>
          <span className="flex shrink-0 gap-2">
            <button
              onClick={onClose}
              className="rounded-lg border border-gray-300 bg-white px-3 py-1.5 text-sm text-ink hover:bg-gray-50"
            >
              Cancel
            </button>
            <button
              onClick={() => apply.mutate()}
              disabled={!p || nothingToDo || apply.isPending}
              className="rounded-lg bg-[#8c3a55] px-3 py-1.5 text-sm font-medium text-white hover:brightness-110 disabled:opacity-40"
            >
              {apply.isPending ? "Applying…" : "Apply"}
            </button>
          </span>
        </div>
      </div>
    </div>
  );
}
