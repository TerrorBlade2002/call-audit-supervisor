import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, type AskTurn, type AuditFilters } from "../lib/api";
import { renderMarkdown } from "../lib/markdown";
import {
  CARD,
  DEFAULT_RANGE,
  Empty,
  fmtPct,
  rangeLabel,
  RangePicker,
  rangeToFilter,
  SECTION_TITLE,
  SeverityBadge,
  type RangeState,
} from "./qa/shared";
import { Spinner } from "./ui";

interface ChatTurn extends AskTurn {
  meta?: string; // what the answer was based on
  error?: boolean;
}

function suggestions(agentName: string | null): string[] {
  if (agentName)
    return [
      `What are ${agentName}'s most common mistakes?`,
      `Give me a consolidated coaching plan for ${agentName}`,
      `Which objections does ${agentName} struggle to handle?`,
      `Did ${agentName} have any HRD failures? On which calls?`,
    ];
  return [
    "What are the most common mistakes across agents?",
    "Which agents need coaching most, and on what?",
    "Which objections are we failing to handle?",
    "What process-level gaps do you see?",
  ];
}

/**
 * Insights over the process's audited calls: an "ask anything" box on the left, and the
 * standing answers every manager wants (where marks are lost, which objections are not being
 * handled, the latest coaching points) on the right. Both follow the same date + agent filter.
 */
export function InsightsPanel({
  portfolioId,
  onOpenBuilder,
  onOpenAudit,
}: {
  portfolioId: string;
  onOpenBuilder: () => void;
  onOpenAudit?: (callId: string) => void;
}) {
  const [range, setRange] = useState<RangeState>(DEFAULT_RANGE);
  const [agentId, setAgentId] = useState("");
  const [question, setQuestion] = useState("");
  const [thread, setThread] = useState<ChatTurn[]>([]);
  const [openObjection, setOpenObjection] = useState<string | null>(null);
  const [openReason, setOpenReason] = useState<string | null>(null);
  const threadEnd = useRef<HTMLDivElement>(null);

  const filters: AuditFilters = { ...rangeToFilter(range), agentId: agentId || null };
  const filterKey = JSON.stringify(filters);

  const { data: agents } = useQuery({
    queryKey: ["agents-all", portfolioId],
    queryFn: () => api.listAgents(portfolioId, { limit: 200, offset: 0 }),
  });
  const { data, isLoading } = useQuery({
    queryKey: ["insights", portfolioId, filterKey],
    queryFn: () => api.getInsights(portfolioId, filters),
    placeholderData: keepPreviousData,
  });
  const agentName = (agents?.items ?? []).find((a) => a.id === agentId)?.name ?? null;
  const scope = `${agentName ?? "all agents"} · ${rangeLabel(range)}`;

  const ask = useMutation({
    mutationFn: (q: string) =>
      api.askInsights(
        portfolioId,
        q,
        filters,
        thread.filter((t) => !t.error).map(({ role, text }) => ({ role, text })),
      ),
    onMutate: (q) => {
      setThread((t) => [...t, { role: "user", text: q }]);
      setQuestion("");
    },
    onSuccess: (res) =>
      setThread((t) => [
        ...t,
        {
          role: "assistant",
          text: res.answer,
          meta: res.calls_considered
            ? `Based on ${res.calls_considered} audited call(s) · ${agentName ?? "all agents"} · ${res.scope}`
            : undefined,
        },
      ]),
    onError: (e) => {
      let msg = "The AI could not answer right now. Please try again.";
      if (e instanceof ApiError) {
        try {
          msg = JSON.parse(e.message).detail ?? msg;
        } catch {
          /* keep the default */
        }
      }
      setThread((t) => [...t, { role: "assistant", text: String(msg), error: true }]);
    },
  });
  useEffect(() => {
    threadEnd.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [thread, ask.isPending]);

  const submit = (q: string) => {
    const text = q.trim();
    if (text.length < 2 || ask.isPending) return;
    ask.mutate(text);
  };

  const total = data?.calls_total ?? 0;
  const select = "rounded-lg border border-gray-300 bg-white px-2 py-1 text-xs text-ink";

  return (
    <div className="space-y-4 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-ink">Insights</h2>
          <p className="text-xs text-gray-500">
            Patterns across audited calls. {total} call(s) in scope · {scope}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <RangePicker value={range} onChange={setRange} />
          <select aria-label="Agent" className={select} value={agentId} onChange={(e) => setAgentId(e.target.value)}>
            <option value="">All agents / folders</option>
            {(agents?.items ?? []).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      {!isLoading && total === 0 && (
        <div className="rounded-xl border border-[#dd9aa6]/60 bg-[#dd9aa6]/10 p-4 text-sm">
          <p className="font-medium text-ink">No audited calls in this period.</p>
          <p className="mt-1 text-gray-600">
            Widen the date range, or upload calls with a QA scorecard switched on.{" "}
            <button onClick={onOpenBuilder} className="font-medium text-[#8c3a55] underline">
              Open the scorecard builder
            </button>
          </p>
        </div>
      )}

      <div className="grid items-start gap-4 xl:grid-cols-2">
        {/* ask */}
        {/* Stays in view while the standing answers on the right are scrolled. */}
        <section className={`${CARD} flex flex-col xl:sticky xl:top-2`}>
          <div className="px-4 pt-4">
            <h3 className={SECTION_TITLE}>Ask about these calls</h3>
            <p className="mt-0.5 text-xs text-gray-400">
              Answers come only from the audits in scope ({scope}).
            </p>
          </div>

          <div className="max-h-[52vh] min-h-[9rem] space-y-3 overflow-auto px-4 py-3">
            {thread.length === 0 && (
              <div className="flex flex-wrap gap-2">
                {suggestions(agentName).map((s) => (
                  <button
                    key={s}
                    onClick={() => submit(s)}
                    disabled={ask.isPending || total === 0}
                    className="rounded-full border border-[#dd9aa6] bg-white px-3 py-1.5 text-left text-xs font-medium text-[#8c3a55] hover:bg-[#dd9aa6]/10 disabled:opacity-40"
                  >
                    {s}
                  </button>
                ))}
              </div>
            )}
            {thread.map((t, i) =>
              t.role === "user" ? (
                <div key={i} className="flex justify-end">
                  <p className="max-w-[85%] rounded-2xl rounded-br-sm bg-[#8c3a55] px-3 py-2 text-sm text-white">
                    {t.text}
                  </p>
                </div>
              ) : (
                <div key={i} className="max-w-[95%]">
                  <div
                    className={`rounded-2xl rounded-bl-sm px-3 py-2 text-sm leading-relaxed ${
                      t.error ? "bg-rose-50 text-rose-700" : "bg-gray-100 text-gray-800"
                    }`}
                    // renderMarkdown escapes the text before adding its own tags.
                    dangerouslySetInnerHTML={{ __html: renderMarkdown(t.text) }}
                  />
                  {t.meta && <p className="mt-1 pl-1 text-[0.68rem] text-gray-400">{t.meta}</p>}
                </div>
              ),
            )}
            {ask.isPending && (
              <p className="flex items-center gap-2 text-xs text-gray-500">
                <Spinner /> Reading the audits…
              </p>
            )}
            <div ref={threadEnd} />
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              submit(question);
            }}
            className="flex items-center gap-2 border-t border-gray-200/80 p-3"
          >
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              maxLength={600}
              placeholder={
                agentName
                  ? `Ask about ${agentName}'s calls…`
                  : "Ask about an agent, a mistake, an objection…"
              }
              className="min-w-0 flex-1 rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-ink placeholder:text-gray-400"
            />
            <button
              type="submit"
              disabled={ask.isPending || question.trim().length < 2 || total === 0}
              className="rounded-lg bg-[#8c3a55] px-4 py-2 text-sm font-medium text-white hover:brightness-110 disabled:opacity-40"
            >
              Ask
            </button>
            {thread.length > 0 && (
              <button
                type="button"
                onClick={() => setThread([])}
                className="text-xs text-gray-500 hover:text-gray-800 hover:underline"
              >
                Clear
              </button>
            )}
          </form>
        </section>

        {/* standing answers */}
        <div className="space-y-4">
          {data && data.calls_total > 0 && (
            <section className={`${CARD} overflow-hidden`}>
              <div className="px-4 py-3">
                <h3 className={SECTION_TITLE}>Tracked metrics</h3>
                <p className="mt-0.5 text-xs text-gray-400">
                  Recorded on every call, never scored. Each rate is a share of the calls the
                  metric applied to. Click a reason for the calls behind it.
                </p>
              </div>
              {data.metrics.length === 0 ? (
                <p className="border-t border-gray-200/80 px-4 py-4 text-sm text-gray-500">
                  No tracked metrics on these calls.{" "}
                  <button onClick={onOpenBuilder} className="font-medium text-[#c0567f] hover:underline">
                    Add them to the QA scorecard
                  </button>{" "}
                  to follow a rate, such as a conversion, and see why it is missed.
                </p>
              ) : (
                <ul className="border-t border-gray-200/80">
                  {data.metrics.map((m) => (
                    <li key={m.text} className="border-b border-gray-200/60 px-4 py-3 last:border-b-0">
                      <div className="flex items-start justify-between gap-3">
                        <span className="min-w-0">
                          <span
                            className="block text-sm font-semibold text-gray-900"
                            title={m.guidance ?? undefined}
                          >
                            {m.text}
                          </span>
                          <span className="block text-xs text-gray-500">
                            {m.applied > 0
                              ? `${m.achieved} of ${m.applied} calls it applied to`
                              : "Did not apply to any call in this period"}
                            {m.applied > 0 && m.not_applicable > 0 && ` · did not apply to ${m.not_applicable}`}
                          </span>
                        </span>
                        <span className="shrink-0 text-xl font-bold tabular-nums text-gray-900">
                          {fmtPct(m.rate)}
                        </span>
                      </div>
                      {m.applied > 0 && (
                        <span className="mt-1.5 block h-1.5 overflow-hidden rounded-full bg-gray-200">
                          <span
                            className="block h-full rounded-full bg-emerald-500"
                            style={{ width: `${Math.min(100, m.rate ?? 0)}%` }}
                          />
                        </span>
                      )}

                      {m.reasons.length > 0 && (
                        <div className="mt-3">
                          <p className="text-[0.68rem] font-semibold uppercase tracking-wide text-gray-500">
                            Why not · {m.missed} call{m.missed === 1 ? "" : "s"}
                          </p>
                          <ul className="mt-1">
                            {m.reasons.map((r) => {
                              const key = `${m.text}|${r.reason}`;
                              const isOpen = openReason === key;
                              const share = (r.count * 100) / Math.max(1, m.missed);
                              return (
                                <li key={r.reason}>
                                  <button
                                    onClick={() => setOpenReason(isOpen ? null : key)}
                                    aria-expanded={isOpen}
                                    className="-mx-2 block w-[calc(100%+1rem)] rounded-md px-2 py-1.5 text-left hover:bg-gray-50"
                                  >
                                    <span className="flex items-center justify-between gap-3 text-sm">
                                      <span className="min-w-0 text-gray-800">{r.reason}</span>
                                      <span className="shrink-0 text-xs tabular-nums text-gray-500">
                                        {r.count} · {Math.round(share)}%
                                      </span>
                                    </span>
                                    <span className="mt-1 block h-1 overflow-hidden rounded-full bg-gray-200">
                                      <span
                                        className="block h-full rounded-full bg-rose-400"
                                        style={{ width: `${share}%` }}
                                      />
                                    </span>
                                  </button>
                                  {isOpen && (
                                    <ul className="mb-1.5 space-y-1.5 border-l-2 border-rose-200 pl-3 pt-1">
                                      {r.examples.map((e) => (
                                        <li key={e.call_id} className="text-sm">
                                          <button
                                            onClick={() => onOpenAudit?.(e.call_id)}
                                            className="break-all text-left font-medium text-[#c0567f] hover:underline"
                                            title="Open this call's audit"
                                          >
                                            {e.original_filename ?? e.call_id.slice(0, 8)}
                                          </button>
                                          <span className="text-xs text-gray-500">
                                            {" "}
                                            · {e.agent_name ?? "—"} ·{" "}
                                            {new Date(e.uploaded_at).toLocaleDateString()}
                                          </span>
                                          {e.detail && <span className="block text-gray-600">{e.detail}</span>}
                                        </li>
                                      ))}
                                      {r.count > r.examples.length && (
                                        <li className="text-xs text-gray-400">
                                          The latest {r.examples.length} of {r.count} calls.
                                        </li>
                                      )}
                                    </ul>
                                  )}
                                </li>
                              );
                            })}
                          </ul>
                        </div>
                      )}

                      {m.agents.length > 1 && (
                        <div className="mt-2.5">
                          <p className="text-[0.68rem] font-semibold uppercase tracking-wide text-gray-500">
                            By agent · lowest first
                          </p>
                          <div className="mt-1 flex flex-wrap gap-1.5">
                            {m.agents.map((a) => (
                              <span
                                key={a.agent_name ?? "unknown"}
                                title={
                                  a.reasons.length
                                    ? `Missed mainly because: ${a.reasons.map((x) => `${x.reason} (${x.count})`).join(", ")}`
                                    : "No misses"
                                }
                                className="rounded-md border border-gray-200 bg-white px-2 py-1 text-xs text-gray-700"
                              >
                                <span className="font-medium text-gray-900">{a.agent_name ?? "Unknown"}</span>{" "}
                                <span className="font-semibold tabular-nums">{fmtPct(a.rate)}</span>{" "}
                                <span className="tabular-nums text-gray-400">
                                  {a.achieved}/{a.applied}
                                </span>
                              </span>
                            ))}
                          </div>
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}

          <section className={`${CARD} overflow-hidden`}>
            <div className="px-4 py-3">
              <h3 className={SECTION_TITLE}>Where marks are lost</h3>
              <p className="mt-0.5 text-xs text-gray-400">
                Scorecard items missed most often, as a share of the calls they applied to.
              </p>
            </div>
            {!data || data.missed_items.length === 0 ? (
              <Empty>No marks lost in this period.</Empty>
            ) : (
              <ul className="border-t border-gray-200/80">
                {data.missed_items.map((m) => (
                  <li key={m.text} className="border-b border-gray-200/60 px-4 py-2.5 last:border-b-0">
                    <div className="flex items-start justify-between gap-3">
                      <span className="min-w-0 text-sm text-gray-900">
                        {m.text} <SeverityBadge severity={m.severity} />
                        {m.monitor_only && (
                          <span
                            className="ml-1 rounded border border-slate-300 px-1 py-px text-[0.6rem] font-semibold uppercase tracking-wide text-slate-500"
                            title="Monitor only: the AI judges it, but it never changes a score"
                          >
                            monitor
                          </span>
                        )}
                      </span>
                      <span className="shrink-0 text-sm font-bold tabular-nums text-rose-700">
                        {fmtPct(m.miss_rate)}
                      </span>
                    </div>
                    <div className="mt-1.5 flex items-center gap-2">
                      <span className="relative h-1.5 flex-1 overflow-hidden rounded-full bg-gray-200">
                        <span
                          className="absolute inset-y-0 left-0 rounded-full bg-rose-500"
                          style={{ width: `${Math.min(100, m.miss_rate ?? 0)}%` }}
                        />
                      </span>
                      <span className="shrink-0 text-xs text-gray-500">
                        {m.no > 0 && `${m.no} missed`}
                        {m.no > 0 && m.partial > 0 && " · "}
                        {m.partial > 0 && `${m.partial} partial`} of {m.scored}
                      </span>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className={`${CARD} overflow-hidden`}>
            <div className="px-4 py-3">
              <h3 className={SECTION_TITLE}>Objections and how they were handled</h3>
              <p className="mt-0.5 text-xs text-gray-400">
                <span className="text-emerald-600">■</span> well{" "}
                <span className="text-amber-500">■</span> partly{" "}
                <span className="text-rose-500">■</span> not handled. Click a row for a rebuttal.
              </p>
            </div>
            {!data || data.objections.length === 0 ? (
              <Empty>No objections were raised in this period.</Empty>
            ) : (
              <ul className="border-t border-gray-200/80">
                {data.objections.map((o) => {
                  const isOpen = openObjection === o.category;
                  const pct = (n: number) => `${(n * 100) / Math.max(1, o.count)}%`;
                  return (
                    <li key={o.category} className="border-b border-gray-200/60 last:border-b-0">
                      <button
                        onClick={() => setOpenObjection(isOpen ? null : o.category)}
                        aria-expanded={isOpen}
                        className="block w-full px-4 py-2.5 text-left hover:bg-gray-50/80"
                      >
                        <div className="flex items-center justify-between gap-3">
                          <span className="text-sm font-medium capitalize text-gray-900">{o.category}</span>
                          <span className="shrink-0 text-xs text-gray-500">
                            {o.count} time{o.count === 1 ? "" : "s"}
                            {o.failed + o.partial > 0 && (
                              <span className="text-rose-600"> · {o.failed + o.partial} not handled well</span>
                            )}
                          </span>
                        </div>
                        <span className="mt-1.5 flex h-1.5 overflow-hidden rounded-full bg-gray-200">
                          <span className="bg-emerald-500" style={{ width: pct(o.well) }} />
                          <span className="bg-amber-400" style={{ width: pct(o.partial) }} />
                          <span className="bg-rose-500" style={{ width: pct(o.failed) }} />
                        </span>
                      </button>
                      {isOpen && (
                        <div className="space-y-1.5 bg-gray-50/70 px-4 pb-3 pt-1 text-sm">
                          {o.example && (
                            <p className="text-gray-600">
                              <span className="font-semibold text-gray-800">Example: </span>
                              {o.example}
                            </p>
                          )}
                          {o.rebuttal && (
                            <p className="rounded-md border-l-2 border-emerald-500 bg-emerald-50/70 px-2.5 py-1.5 text-gray-700">
                              <span className="font-semibold text-emerald-700">Rebuttal: </span>“
                              {o.rebuttal}”
                            </p>
                          )}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </section>

          <section className={`${CARD} overflow-hidden`}>
            <div className="px-4 py-3">
              <h3 className={SECTION_TITLE}>Latest coaching points</h3>
            </div>
            {!data || data.coaching.length === 0 ? (
              <Empty>No coaching points in this period.</Empty>
            ) : (
              <ul className="border-t border-gray-200/80">
                {data.coaching.map((c, i) => (
                  <li key={i} className="border-b border-gray-200/60 px-4 py-2.5 text-sm last:border-b-0">
                    <p className="font-medium text-gray-900">{c.issue}</p>
                    {c.instead && (
                      <p className="mt-0.5 text-gray-600">
                        <span className="font-semibold text-emerald-700">Instead: </span>
                        {c.instead}
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
