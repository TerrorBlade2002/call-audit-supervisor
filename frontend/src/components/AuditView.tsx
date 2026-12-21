import { useMutation, useQuery } from "@tanstack/react-query";
import { useMemo, useRef, useState } from "react";
import { api, ApiError, type AuditItem } from "../lib/api";
import { useToasts } from "../lib/toast";
import {
  CARD,
  Empty,
  fmtDateTime,
  fmtDuration,
  fmtPts,
  HandlingPill,
  HrdChip,
  OutcomePill,
  Pill,
  ScoreRing,
  SECTION_TITLE,
  SeverityBadge,
} from "./qa/shared";
import { ClipBar, ClipChip, useClipPlayer } from "./qa/ClipPlayer";
import { TranscriptViewer } from "./qa/TranscriptViewer";
import { Spinner } from "./ui";

type ItemFilter = "all" | "lost" | "hrd" | "excluded";

const monitorOnly = (i: AuditItem) => i.auditable && i.scored === false;
const lostMarks = (i: AuditItem) =>
  !monitorOnly(i) && (i.outcome === "NO" || i.outcome === "PARTIAL");
const excluded = (i: AuditItem) =>
  monitorOnly(i) || i.outcome === "NA" || i.outcome === "NON_AUDITABLE";

/**
 * The short audit of one call — built to be read in a few seconds, top to bottom:
 * the score, whether a high-risk item failed, what happened, what to keep doing, what to do
 * differently, how objections were handled. The scorecard behind the score sits underneath
 * for anyone who wants to check the working.
 */
export function AuditView({
  portfolioId,
  callId,
  onBack,
  onOpenReport,
  canViewTranscript = true,
}: {
  portfolioId: string;
  callId: string;
  onBack: () => void;
  onOpenReport: (reportId: string) => void;
  /** Transcripts are for supervisors and above; agents see the audit without one. */
  canViewTranscript?: boolean;
}) {
  const push = useToasts((s) => s.push);
  const { data: audit, isLoading, error } = useQuery({
    queryKey: ["audit", portfolioId, callId],
    queryFn: () => api.getCallAudit(portfolioId, callId),
    retry: false,
  });
  const [filter, setFilter] = useState<ItemFilter>("all");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const scorecardRef = useRef<HTMLDivElement>(null);
  // null = closed; `at`..`end` = the stretch to land on (an item's evidence), or null for the top.
  const [transcript, setTranscript] = useState<{ at: number | null; end?: number | null } | null>(
    null,
  );
  // Plays the stretch of the recording a piece of evidence is on.
  const player = useClipPlayer(portfolioId, callId);

  const recording = useMutation({
    mutationFn: () => api.downloadCallRecording(portfolioId, callId),
    onSuccess: ({ url }) => window.open(url, "_blank"),
    onError: (e) =>
      push(
        e instanceof ApiError && e.status === 410
          ? "The recording was removed under the retention policy."
          : "Could not open the recording.",
        "error",
      ),
  });

  const counts = useMemo(() => {
    const items = audit?.items ?? [];
    return {
      all: items.length,
      lost: items.filter(lostMarks).length,
      hrd: items.filter((i) => i.severity === "HRD").length,
      excluded: items.filter(excluded).length,
    };
  }, [audit]);

  if (isLoading)
    return (
      <div className="flex h-full items-center justify-center gap-2 text-sm text-gray-500">
        <Spinner /> Loading the audit…
      </div>
    );
  if (error || !audit)
    return (
      <div className="mx-auto max-w-3xl p-6">
        <button onClick={onBack} className="text-sm text-[#c0567f] hover:underline">
          ← Back
        </button>
        <p className="mt-6 rounded-xl border border-gray-200 bg-white/70 px-4 py-8 text-center text-sm text-gray-500">
          This call has no QA audit. It was processed before a scorecard was switched on for this
          process, or with the “Raw transcript only” option.
        </p>
      </div>
    );

  const showScorecard = (f: ItemFilter) => {
    setFilter(f);
    scorecardRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  const toggle = (id: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  const shown = audit.items.filter((i) =>
    filter === "lost"
      ? lostMarks(i)
      : filter === "hrd"
        ? i.severity === "HRD"
        : filter === "excluded"
          ? excluded(i)
          : true,
  );
  const allOpen = shown.length > 0 && shown.every((i) => open.has(i.id));
  const duration = fmtDuration(audit.duration_sec);
  const verdict =
    audit.passed == null ? null : audit.passed ? "Meets the pass mark" : "Below the pass mark";
  const btn =
    "rounded-lg border border-gray-300 bg-white px-3 py-1.5 text-sm font-medium text-ink hover:bg-gray-50 disabled:opacity-50";

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-6">
      {/* toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button onClick={onBack} className="text-sm text-[#c0567f] hover:underline">
          ← Back
        </button>
        <div className="flex items-center gap-2">
          {audit.report_id && (
            <button
              className={btn}
              onClick={() => onOpenReport(audit.report_id!)}
              title="The full feedback, detailed checklist and ideal conversation for this call"
            >
              Detailed report
            </button>
          )}
          {!audit.media_purged && canViewTranscript && (
            <button
              className={btn}
              onClick={() => setTranscript({ at: null })}
              title="Read the call: who said what, with timestamps. Can be downloaded."
            >
              ☰ Transcript
            </button>
          )}
          {!audit.media_purged && (
            <button className={btn} disabled={recording.isPending} onClick={() => recording.mutate()}>
              ▶ Recording
            </button>
          )}
        </div>
      </div>

      {/* headline: score, HRD, what happened */}
      <section className={`${CARD} flex flex-col gap-5 p-5 sm:flex-row sm:items-center`}>
        <div className="flex shrink-0 flex-col items-center gap-1">
          <ScoreRing
            score={audit.score_pct}
            threshold={audit.pass_threshold}
            onClick={() => showScorecard("all")}
          />
          {verdict && (
            <span
              className={`text-xs font-semibold ${audit.passed ? "text-emerald-700" : "text-rose-700"}`}
            >
              {verdict}
            </span>
          )}
        </div>
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-lg font-semibold text-ink" title={audit.original_filename ?? ""}>
            {audit.original_filename ?? `Call ${audit.call_id.slice(0, 8)}`}
          </h1>
          <p className="mt-0.5 text-sm text-gray-500">
            {[audit.agent_name, fmtDateTime(audit.uploaded_at), duration && `${duration} min`]
              .filter(Boolean)
              .join("  ·  ")}
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <HrdChip
              long
              failed={audit.hrd_failed}
              total={audit.hrd_total}
              onClick={() => showScorecard("hrd")}
            />
            <span
              className="inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-white px-2 py-0.5 text-xs text-gray-600 ring-1 ring-inset ring-gray-300"
              title={audit.call_type_reason ?? undefined}
            >
              Call type:{" "}
              <b className={audit.call_type ? "font-semibold text-gray-900" : "font-medium text-gray-500"}>
                {audit.call_type ?? "Not classified"}
              </b>
            </span>
            {audit.call_outcome && <Pill tone="muted">{audit.call_outcome}</Pill>}
            <button
              onClick={() => showScorecard("all")}
              className="text-xs font-medium text-gray-500 underline-offset-2 hover:text-[#8c3a55] hover:underline"
              title="See the scorecard behind this score"
            >
              {fmtPts(audit.points_awarded)} of {fmtPts(audit.points_possible)} points · pass mark{" "}
              {audit.pass_threshold}%
            </button>
          </div>
          {audit.items.some((i) => i.needs_review) && (
            <p className="mt-3 rounded-lg border border-amber-200 bg-amber-50/80 px-3 py-2 text-sm text-amber-800">
              The AI flagged{" "}
              {audit.items.filter((i) => i.needs_review).length === 1
                ? "1 item"
                : `${audit.items.filter((i) => i.needs_review).length} items`}{" "}
              where the evidence was unclear. They're marked <b>needs human review</b> below.
            </p>
          )}
          {audit.executive_summary && (
            <p className="mt-3 text-sm leading-relaxed text-gray-700">{audit.executive_summary}</p>
          )}
          {audit.call_type_reason && (
            <p className="mt-1 text-xs text-gray-500">
              <span className="font-semibold text-gray-600">Why {audit.call_type ?? "not classified"}: </span>
              {audit.call_type_reason}
            </p>
          )}
        </div>
      </section>

      {audit.media_purged && (
        <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
          The recording and transcript for this call were removed under the retention policy. The
          score, scorecard and feedback are kept.
        </p>
      )}

      {/* quick feedback */}
      <div className="grid gap-4 md:grid-cols-2">
        <section className={`${CARD} p-4`}>
          <h2 className={`${SECTION_TITLE} mb-2 !text-emerald-700`}>Did well</h2>
          {audit.did_well.length === 0 ? (
            <p className="text-sm text-gray-400">Nothing specific was noted.</p>
          ) : (
            <ul className="space-y-2">
              {audit.did_well.map((point, i) => (
                <li key={i} className="flex gap-2 text-sm text-gray-800">
                  <span className="mt-0.5 font-bold text-emerald-600">✓</span>
                  <span>{point}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
        <section className={`${CARD} p-4`}>
          <h2 className={`${SECTION_TITLE} mb-2 !text-rose-700`}>Do differently next time</h2>
          {audit.improve.length === 0 ? (
            <p className="text-sm text-gray-400">No coaching points. This call was handled well.</p>
          ) : (
            <ol className="space-y-3">
              {audit.improve.map((point, i) => (
                <li key={i} className="text-sm">
                  <p className="font-medium text-gray-900">
                    <span className="mr-1.5 text-rose-600">{i + 1}.</span>
                    {point.issue}
                  </p>
                  {point.instead && (
                    <p className="mt-1 rounded-md border-l-2 border-emerald-500 bg-emerald-50/70 px-2.5 py-1.5 text-gray-700">
                      <span className="font-semibold text-emerald-700">Instead: </span>
                      {point.instead}
                    </p>
                  )}
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>

      {/* objections: one table, everything about each objection on one row */}
      <section className={`${CARD} overflow-hidden`}>
        <div className="flex items-center justify-between px-4 py-3">
          <h2 className={SECTION_TITLE}>
            Objections{audit.objections.length ? ` (${audit.objections.length})` : ""}
          </h2>
        </div>
        {audit.objections.length === 0 ? (
          <Empty>The consumer raised no objections on this call.</Empty>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-sm">
              <thead className="border-y border-gray-200/80 bg-gray-50/80 text-left text-[0.7rem] uppercase tracking-wide text-gray-500">
                <tr>
                  <th className="px-4 py-2 font-semibold">Objection</th>
                  <th className="px-3 py-2 font-semibold">Handling</th>
                  <th className="px-3 py-2 font-semibold">What the agent did</th>
                  <th className="px-3 py-2 font-semibold">What was missing</th>
                  <th className="px-4 py-2 font-semibold">A rebuttal that works</th>
                </tr>
              </thead>
              <tbody>
                {audit.objections.map((o, i) => (
                  <tr key={i} className="border-t border-gray-200/60 align-top first:border-t-0">
                    <td className="px-4 py-2.5 font-medium text-gray-900">
                      {o.objection}
                      {o.start_sec != null && (
                        <span className="mt-1 block">
                          <ClipChip
                            start={o.start_sec}
                            end={o.end_sec}
                            player={player}
                            playable={!audit.media_purged}
                          />
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2.5">
                      <HandlingPill handling={o.handling} />
                    </td>
                    <td className="px-3 py-2.5 text-gray-700">{o.agent_did || "–"}</td>
                    <td className="px-3 py-2.5 text-gray-700">{o.missing || "–"}</td>
                    <td className="px-4 py-2.5 italic text-gray-700">
                      {o.rebuttal ? `“${o.rebuttal}”` : "–"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* tracked metrics: management information, never part of the score */}
      {audit.metrics?.length > 0 && (
        <section className={`${CARD} overflow-hidden`}>
          <div className="px-4 py-3">
            <h2 className={SECTION_TITLE}>Tracked metrics</h2>
            <p className="mt-0.5 text-xs text-gray-400">
              Recorded on every call for managers. Never part of the score, and not shown to the
              agent.
            </p>
          </div>
          <ul className="border-t border-gray-200/80">
            {audit.metrics.map((m) => {
              return (
                <li key={m.id} className="border-b border-gray-200/60 px-4 py-2.5 last:border-b-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-gray-900">{m.text}</span>
                    <Pill tone={m.outcome === "YES" ? "good" : m.outcome === "NO" ? "bad" : "muted"}>
                      {m.outcome === "YES" ? "Yes" : m.outcome === "NO" ? "No" : "Did not apply"}
                    </Pill>
                    {m.reason_category && (
                      <span className="rounded border border-rose-200 bg-rose-50 px-1.5 py-px text-xs font-medium text-rose-700">
                        {m.reason_category}
                      </span>
                    )}
                  </div>
                  {m.reason && <p className="mt-1 text-sm text-gray-700">{m.reason}</p>}
                  {m.evidence_quote && (
                    <p className="mt-1.5 rounded-md border-l-2 border-gray-300 bg-white px-2.5 py-1.5 text-sm text-gray-600">
                      <span className="font-semibold text-gray-800">Evidence </span>
                      <ClipChip
                        start={m.evidence_offset_sec}
                        end={m.evidence_end_sec}
                        player={player}
                        playable={!audit.media_purged}
                      />
                      <span className="font-semibold text-gray-800">: </span>“{m.evidence_quote}”
                      {m.quote_verified === false && <NotVerbatim />}
                      {canViewTranscript && !audit.media_purged && (
                        <button
                          onClick={() =>
                            setTranscript({ at: m.evidence_offset_sec, end: m.evidence_end_sec })
                          }
                          className="ml-2 whitespace-nowrap text-xs font-medium text-[#c0567f] hover:underline"
                        >
                          Open in transcript
                        </button>
                      )}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {/* the scorecard behind the score */}
      <section ref={scorecardRef} className={`${CARD} scroll-mt-4 overflow-hidden`}>
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
          <div>
            <h2 className={SECTION_TITLE}>QA scorecard</h2>
            <p className="mt-0.5 text-xs text-gray-500">
              {audit.scorecard_name}
              {audit.scorecard_version ? ` · v${audit.scorecard_version}` : ""} ·{" "}
              {fmtPts(audit.points_awarded)} of {fmtPts(audit.points_possible)} points
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                ["all", `All ${counts.all}`],
                ["lost", `Lost marks ${counts.lost}`],
                ["hrd", `HRD ${counts.hrd}`],
                ["excluded", `Not counted ${counts.excluded}`],
              ] as [ItemFilter, string][]
            ).map(([key, label]) => (
              <button
                key={key}
                onClick={() => setFilter(key)}
                className={`rounded-full px-2.5 py-1 text-xs font-medium transition ${
                  filter === key
                    ? "bg-[#8c3a55] text-white"
                    : "border border-gray-300 bg-white text-gray-600 hover:bg-gray-50"
                }`}
              >
                {label}
              </button>
            ))}
            <button
              onClick={() => setOpen(allOpen ? new Set() : new Set(shown.map((i) => i.id)))}
              className="ml-1 text-xs font-medium text-[#c0567f] hover:underline"
            >
              {allOpen ? "Hide reasoning" : "Show all reasoning"}
            </button>
          </div>
        </div>
        {shown.length === 0 ? (
          <Empty>No scorecard items in this view.</Empty>
        ) : (
          <ul className="border-t border-gray-200/80">
            {shown.map((item) => {
              const isOpen = open.has(item.id);
              const number = audit.items.indexOf(item) + 1;
              // Marks lost or flagged: show where in the call without opening the item.
              const pinned =
                (lostMarks(item) || item.needs_review) && item.evidence_offset_sec != null;
              return (
                <li key={item.id} className="border-b border-gray-200/60 last:border-b-0">
                  <button
                    onClick={() => toggle(item.id)}
                    aria-expanded={isOpen}
                    className="flex w-full items-start gap-3 px-4 py-2.5 text-left hover:bg-gray-50/80"
                  >
                    <span className="mt-0.5 w-5 shrink-0 text-right text-xs tabular-nums text-gray-400">
                      {number}
                    </span>
                    <span className="min-w-0 flex-1 text-sm text-gray-900">
                      {item.text}
                      <span className="ml-2 inline-flex items-center gap-1.5 align-middle">
                        <SeverityBadge severity={item.severity} />
                        {item.needs_review && (
                          <span
                            className="rounded border border-amber-300 bg-amber-50 px-1 py-px text-[0.6rem] font-semibold uppercase tracking-wide text-amber-700"
                            title={item.review_reason || "The AI wasn't sure about this one: please check it."}
                          >
                            needs human review
                          </span>
                        )}
                        {item.scoring === "SUBJECTIVE" && (
                          <span
                            className="text-[0.65rem] font-medium uppercase tracking-wide text-gray-400"
                            title="Subjective item: partial marks are possible"
                          >
                            subjective
                          </span>
                        )}
                        {monitorOnly(item) && (
                          <span
                            className="rounded border border-slate-300 px-1 py-px text-[0.6rem] font-semibold uppercase tracking-wide text-slate-500"
                            title="Monitor only: the AI judges this item, but it never changes the score or the HRD count"
                          >
                            monitor only
                          </span>
                        )}
                      </span>
                    </span>
                    <span className="flex shrink-0 items-center gap-3">
                      {pinned && (
                        <ClipChip
                          start={item.evidence_offset_sec}
                          end={item.evidence_end_sec}
                          player={player}
                          playable={!audit.media_purged}
                          inline
                        />
                      )}
                      <OutcomePill outcome={item.outcome} />
                      <span
                        className="w-14 text-right text-sm tabular-nums text-gray-700"
                        title={
                          item.possible > 0
                            ? `${fmtPts(item.awarded)} of ${fmtPts(item.possible)} points`
                            : monitorOnly(item)
                              ? "Monitor only: never counted in the score"
                              : `Worth ${fmtPts(item.weight)} points, not counted on this call`
                        }
                      >
                        {item.possible > 0 ? (
                          <>
                            <b>{fmtPts(item.awarded)}</b>
                            <span className="text-gray-400">/{fmtPts(item.possible)}</span>
                          </>
                        ) : (
                          <span className="text-gray-300">
                            {monitorOnly(item) ? "not scored" : `–/${fmtPts(item.weight)}`}
                          </span>
                        )}
                      </span>
                      <span className={`text-gray-400 transition-transform ${isOpen ? "rotate-90" : ""}`}>
                        ›
                      </span>
                    </span>
                  </button>
                  {isOpen && (
                    <div className="space-y-2 bg-gray-50/70 px-4 pb-3 pl-12 pt-1 text-sm">
                      <p className="text-gray-700">
                        <span className="font-semibold text-gray-900">Why: </span>
                        {item.reason || "No reasoning was recorded."}
                      </p>
                      {item.needs_review && (
                        <p className="rounded-md border-l-2 border-amber-300 bg-amber-50/70 px-2.5 py-1.5 text-amber-800">
                          <span className="font-semibold">Needs human review: </span>
                          {item.review_reason || "The AI couldn't reach a confident outcome on this item."}{" "}
                          The outcome above stands until someone checks it.
                          {item.evidence_offset_sec != null && (
                            <span className="ml-1.5 inline-block">
                              <ClipChip
                                start={item.evidence_offset_sec}
                                end={item.evidence_end_sec}
                                player={player}
                                playable={!audit.media_purged}
                                label="Listen"
                              />
                            </span>
                          )}
                        </p>
                      )}
                      {item.evidence_quote && (
                        <p className="rounded-md border-l-2 border-gray-300 bg-white px-2.5 py-1.5 text-gray-600">
                          <span className="font-semibold text-gray-800">Evidence </span>
                          <ClipChip
                            start={item.evidence_offset_sec}
                            end={item.evidence_end_sec}
                            player={player}
                            playable={!audit.media_purged}
                          />
                          <span className="font-semibold text-gray-800">: </span>“
                          {item.evidence_quote}”
                          {item.quote_verified === false && <NotVerbatim />}
                          {canViewTranscript && !audit.media_purged && (
                            <button
                              onClick={() =>
                                setTranscript({
                                  at: item.evidence_offset_sec,
                                  end: item.evidence_end_sec,
                                })
                              }
                              className="ml-2 whitespace-nowrap text-xs font-medium text-[#c0567f] hover:underline"
                            >
                              Open in transcript
                            </button>
                          )}
                        </p>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        <p className="border-t border-gray-200/80 bg-gray-50/60 px-4 py-2 text-xs text-gray-500">
          Yes = full marks · Partial = half marks (subjective items only) · No = zero. N/A and
          non-auditable items are left out of the score entirely, so they never lower it.
          Monitor-only items are judged and shown, but never counted.
        </p>
      </section>
      <ClipBar player={player} />
      {transcript && (
        <TranscriptViewer
          portfolioId={portfolioId}
          callId={callId}
          focusSec={transcript.at}
          focusEndSec={transcript.end ?? null}
          onClose={() => setTranscript(null)}
        />
      )}
    </div>
  );
}

/** The quote could not be found word for word in the transcript (paraphrased, or heard in
 * the recording but transcribed differently). The time still points at the right place. */
function NotVerbatim() {
  return (
    <span
      className="ml-1.5 text-xs text-gray-400"
      title="The AI's quote isn't word for word in the transcript. The time still shows where it is."
    >
      (not word for word in the transcript)
    </span>
  );
}
