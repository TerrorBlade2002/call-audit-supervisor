import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, NOT_CLASSIFIED, type AuditFilters, type AuditStats } from "../lib/api";
import { DEFAULT_DASH, useQaView, type DashState } from "../lib/qaView";
import { useCaps } from "../lib/roles";
import { useToasts } from "../lib/toast";
import {
  callTypeBar,
  CallTypePill,
  callTypeSlot,
  CARD,
  Empty,
  fmtDateTime,
  fmtPct,
  HrdChip,
  RangePicker,
  rangeLabel,
  rangeToFilter,
  ScoreCell,
  scoreTone,
  SECTION_TITLE,
  TONE_TEXT,
  type Tone,
} from "./qa/shared";
import { ReapplyDialog } from "./qa/ReapplyDialog";
import { Pager, Spinner } from "./ui";

const LIMIT = 25;

type SortKey = DashState["sort"];
// The direction a column sorts in the FIRST time it is clicked: the one a manager is after
// (worst score first, most HRD failures first, newest first).
const FIRST_DIR: Record<SortKey, "asc" | "desc"> = {
  date: "desc",
  score: "asc",
  hrd: "desc",
  agent: "asc",
  filename: "asc",
};

const RESULTS = [
  { value: "", label: "All results" },
  { value: "PASS", label: "Met the pass mark" },
  { value: "FAIL", label: "Below the pass mark" },
  { value: "HRD_FAIL", label: "Has an HRD failure" },
  { value: "NOT_SCORED", label: "Not scored" },
];

function Tile({
  label,
  value,
  sub,
  tone = "muted",
  children,
}: {
  label: string;
  value: string;
  sub?: string;
  tone?: Tone;
  children?: React.ReactNode;
}) {
  return (
    <div className={`${CARD} flex min-w-0 flex-col justify-between p-4`}>
      <div className={SECTION_TITLE}>{label}</div>
      <div className="mt-2 flex min-w-0 items-end justify-between gap-2">
        <span className={`shrink-0 text-3xl font-bold tabular-nums ${tone === "muted" ? "text-ink" : TONE_TEXT[tone]}`}>
          {value}
        </span>
        {children}
      </div>
      <div className="mt-1 min-h-[1rem] truncate text-xs text-gray-500" title={sub}>
        {sub}
      </div>
    </div>
  );
}

/** Daily average score as a small line: the direction of travel, not exact values. */
function Sparkline({ stats, threshold }: { stats: AuditStats; threshold: number }) {
  const points = stats.trend.filter((t) => t.avg_score != null);
  if (points.length < 2) return null;
  // Drawn in a fixed 96x32 box and scaled to whatever room the tile has, so it can never
  // spill out of a narrow tile. 3px inset keeps the end dot inside the box.
  const w = 96;
  const h = 32;
  const pad = 3;
  const y = (score: number) => h - pad - (score / 100) * (h - 2 * pad);
  const xs = points.map((_, i) => pad + (i / (points.length - 1)) * (w - 2 * pad));
  const ys = points.map((p) => y(p.avg_score as number));
  const d = xs.map((x, i) => `${i ? "L" : "M"}${x.toFixed(1)} ${ys[i].toFixed(1)}`).join(" ");
  const passY = y(threshold);
  return (
    <svg
      viewBox={`0 0 ${w} ${h}`}
      preserveAspectRatio="none"
      className="h-8 min-w-0 max-w-[96px] flex-1"
      aria-label="Daily average score trend"
    >
      <title>Daily average score (dashed line = pass mark)</title>
      <line x1={0} x2={w} y1={passY} y2={passY} stroke="#cbd5e1" strokeDasharray="3 3" />
      <path d={d} fill="none" stroke="#8c3a55" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
      <circle cx={xs[xs.length - 1]} cy={ys[ys.length - 1]} r={2.5} fill="#8c3a55" />
    </svg>
  );
}

/**
 * The per-process QA dashboard: KPI tiles, a per-agent breakdown, and every audited call in
 * one sortable, filterable table. Every part reads the same filter, so the tiles always
 * describe exactly the rows underneath them.
 */
export function Dashboard({
  portfolioId,
  onOpenAudit,
  onOpenBuilder,
}: {
  portfolioId: string;
  onOpenAudit: (callId: string) => void;
  onOpenBuilder: () => void;
}) {
  const caps = useCaps(portfolioId);
  const push = useToasts((s) => s.push);
  // Filters, sort and page live in a store (not component state) so that opening a call
  // and coming back lands on the same list. Changing what is being looked at goes back
  // to the first page; paging itself does not.
  const view = useQaView((s) => s.dash[portfolioId]) ?? DEFAULT_DASH;
  const patchDash = useQaView((s) => s.patchDash);
  const { range, agentId, result, search, sort, dir, offset } = view;
  const callType = view.callType ?? "";
  const change = (patch: Partial<DashState>) => patchDash(portfolioId, { ...patch, offset: 0 });
  const setRange = (v: DashState["range"]) => change({ range: v });
  const setAgentId = (v: string) => change({ agentId: v });
  const setResult = (v: string) => change({ result: v });
  const setCallType = (v: string) => change({ callType: v });
  const setSearch = (v: string) => change({ search: v });
  const setOffset = (v: number) => patchDash(portfolioId, { offset: v });
  const [q, setQ] = useState(search.trim());
  const [exportOpen, setExportOpen] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [reapplyOpen, setReapplyOpen] = useState(false);
  const exportRef = useRef<HTMLDivElement>(null);

  // Debounce the recording-name search so typing does not fire a request per keystroke.
  useEffect(() => {
    const t = setTimeout(() => setQ(search.trim()), 300);
    return () => clearTimeout(t);
  }, [search]);
  useEffect(() => {
    const onDoc = (e: MouseEvent) => {
      if (exportRef.current && !exportRef.current.contains(e.target as Node)) setExportOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, []);

  const filters: AuditFilters = {
    ...rangeToFilter(range),
    agentId: agentId || null,
    result: result || null,
    q: q || null,
    callType: callType || null,
  };
  const filterKey = JSON.stringify(filters);

  const { data: agents } = useQuery({
    queryKey: ["agents-all", portfolioId],
    queryFn: () => api.listAgents(portfolioId, { limit: 200, offset: 0 }),
  });
  const { data: scorecards } = useQuery({
    queryKey: ["scorecards", portfolioId],
    queryFn: () => api.listScorecards(portfolioId),
    enabled: caps.canManage,
  });
  const { data: stats } = useQuery({
    queryKey: ["audit-stats", portfolioId, filterKey],
    queryFn: () => api.getAuditStats(portfolioId, filters),
    placeholderData: keepPreviousData,
  });
  const { data: page, isLoading } = useQuery({
    queryKey: ["audits", portfolioId, filterKey, sort, dir, offset],
    queryFn: () => api.listAudits(portfolioId, { ...filters, sort, dir }, { limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = page?.items ?? [];
  // The split by call type, in the process's order (configured types first). Its order also
  // decides each type's colour, so the bar, the cards and the table read the same way.
  const typeCounts = stats?.call_types ?? [];
  const typeOrder = typeCounts.filter((c) => c.name != null).map((c) => c.name);
  const typeTotal = typeCounts.reduce((sum, c) => sum + c.count, 0);
  const typeValue = (name: string | null) => name ?? NOT_CLASSIFIED;
  const total = page?.total ?? 0;
  const inUse = scorecards?.find((s) => s.in_use);
  const threshold = inUse?.pass_threshold ?? rows[0]?.pass_threshold ?? 70;

  const sortBy = (key: SortKey) => {
    if (sort === key) change({ dir: dir === "asc" ? "desc" : "asc" });
    else change({ sort: key, dir: FIRST_DIR[key] });
  };
  const runExport = async (kind: "workbook" | "summary" | "objections") => {
    setExportOpen(false);
    setExporting(true);
    try {
      const scope = { ...filters, sort, dir };
      if (kind === "workbook") await api.exportScorecardWorkbook(portfolioId, scope);
      else if (kind === "objections") await api.exportObjections(portfolioId, filters);
      else await api.exportAudits(portfolioId, scope, "summary");
    } catch {
      push("Export failed.", "error");
    } finally {
      setExporting(false);
    }
  };

  const Th = ({ k, children, className = "" }: { k: SortKey; children: React.ReactNode; className?: string }) => (
    <th className={`px-3 py-2 font-semibold ${className}`}>
      <button
        onClick={() => sortBy(k)}
        className={`inline-flex items-center gap-1 whitespace-nowrap uppercase tracking-wide hover:text-[#8c3a55] ${
          sort === k ? "text-[#8c3a55]" : ""
        }`}
        title="Sort by this column"
      >
        {children}
        <span className="text-[0.6rem]">{sort === k ? (dir === "asc" ? "▲" : "▼") : "↕"}</span>
      </button>
    </th>
  );

  const noScorecard = scorecards !== undefined && scorecards.length === 0;
  const filtered =
    !!(agentId || result || q || callType) || range.mode === "custom" || range.days !== null;
  const select = "rounded-lg border border-gray-300 bg-white px-2 py-1 text-xs text-ink";

  return (
    <div className="space-y-4 p-5">
      {/* title + export */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-ink">QA dashboard</h2>
          <p className="text-xs text-gray-500">
            {inUse
              ? `Scoring against “${inUse.name}” v${inUse.version} · pass mark ${inUse.pass_threshold}%`
              : "Every call audited against this process's QA scorecard."}
          </p>
        </div>
        <div className="flex items-center gap-2">
        {caps.canManage && inUse && (
          <button
            onClick={() => setReapplyOpen(true)}
            title="Changed the scorecard? Bring calls that were already processed onto it. Nothing is uploaded again."
            className="rounded-lg border border-gray-300 bg-white px-3 py-1.5 text-sm font-medium text-ink hover:bg-gray-50"
          >
            ↻ Apply scorecard to past calls
          </button>
        )}
        <div ref={exportRef} className="relative">
          <button
            onClick={() => setExportOpen((v) => !v)}
            disabled={exporting || total === 0}
            className="rounded-lg border border-[#c98aa0] px-3 py-1.5 text-sm font-medium text-[#8c3a55] hover:bg-[#dd9aa6]/10 disabled:opacity-40"
          >
            {exporting ? "Exporting…" : "⤓ Export ▾"}
          </button>
          {exportOpen && (
            <div className="absolute right-0 z-40 mt-1 w-72 overflow-hidden rounded-xl border border-gray-200 bg-white shadow-2xl">
              <div className="border-b border-gray-100 px-3 py-2 text-xs text-gray-400">
                Exports the {total} call(s) matching the current filters
              </div>
              <button onClick={() => runExport("workbook")} className="block w-full px-3 py-2.5 text-left hover:bg-gray-50">
                <span className="block text-sm font-medium text-ink">Scorecard workbook (Excel)</span>
                <span className="block text-xs text-gray-500">
                  One row per recording; each item's outcome, points and severity. With
                  by-agent and per-item sheets.
                </span>
              </button>
              <button onClick={() => runExport("summary")} className="block w-full border-t border-gray-100 px-3 py-2.5 text-left hover:bg-gray-50">
                <span className="block text-sm font-medium text-ink">Audit summary (CSV)</span>
                <span className="block text-xs text-gray-500">
                  One row per call: score, HRD, outcome, summary, coaching points
                </span>
              </button>
              <button onClick={() => runExport("objections")} className="block w-full border-t border-gray-100 px-3 py-2.5 text-left hover:bg-gray-50">
                <span className="block text-sm font-medium text-ink">Objection log (CSV)</span>
                <span className="block text-xs text-gray-500">
                  One row per objection: type, how it was handled, what was missing, a
                  rebuttal that works
                </span>
              </button>
            </div>
          )}
        </div>
        </div>
        {reapplyOpen && (
          <ReapplyDialog
            portfolioId={portfolioId}
            filters={filters}
            scope={rangeLabel(range)}
            onClose={() => setReapplyOpen(false)}
          />
        )}
      </div>

      {noScorecard && (
        <div className="rounded-xl border border-[#dd9aa6]/60 bg-[#dd9aa6]/10 p-4 text-sm">
          <p className="font-medium text-ink">This process has no QA scorecard yet.</p>
          <p className="mt-1 text-gray-600">
            Calls are scored once a scorecard is switched on. Start from a ready-made template and
            adjust the items and weights to suit the process.
          </p>
          <button
            onClick={onOpenBuilder}
            className="mt-3 rounded-lg bg-[#8c3a55] px-3 py-1.5 text-sm font-medium text-white hover:brightness-110"
          >
            Set up a scorecard
          </button>
        </div>
      )}

      {/* filters */}
      <div className="flex flex-wrap items-center gap-2">
        <RangePicker value={range} onChange={setRange} />
        <select
          aria-label="Agent"
          className={select}
          value={agentId}
          onChange={(e) => setAgentId(e.target.value)}
        >
          <option value="">All agents / folders</option>
          {(agents?.items ?? []).map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </select>
        <select
          aria-label="Result"
          className={select}
          value={result}
          onChange={(e) => setResult(e.target.value)}
        >
          {RESULTS.map((r) => (
            <option key={r.value} value={r.value}>
              {r.label}
            </option>
          ))}
        </select>
        {typeCounts.length > 0 && (
          <select
            aria-label="Call type"
            className={select}
            value={callType}
            onChange={(e) => setCallType(e.target.value)}
          >
            <option value="">All call types</option>
            {typeCounts.map((c) => (
              <option key={typeValue(c.name)} value={typeValue(c.name)}>
                {c.name ?? "Not classified"}
              </option>
            ))}
          </select>
        )}
        <input
          type="search"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search recording name…"
          className="w-52 rounded-lg border border-gray-300 bg-white px-2.5 py-1 text-xs text-ink placeholder:text-gray-400"
        />
        {(agentId || result || search || callType) && (
          <button
            onClick={() => change({ agentId: "", result: "", search: "", callType: "" })}
            className="text-xs font-medium text-[#c0567f] hover:underline"
          >
            Clear filters
          </button>
        )}
      </div>

      {/* KPI tiles */}
      {stats && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
          <Tile
            label="Calls audited"
            value={String(stats.calls)}
            sub={
              stats.calls - stats.scored > 0
                ? `${stats.calls - stats.scored} could not be scored`
                : "all scored"
            }
          />
          <Tile
            label="Average score"
            value={fmtPct(stats.avg_score)}
            tone={scoreTone(stats.avg_score, threshold)}
            sub={`pass mark ${threshold}%`}
          >
            <Sparkline stats={stats} threshold={threshold} />
          </Tile>
          <Tile
            label="Met the pass mark"
            value={fmtPct(stats.pass_rate)}
            tone={stats.pass_rate == null ? "muted" : stats.pass_rate >= 70 ? "good" : "bad"}
            sub={`${stats.passed} of ${stats.scored} scored calls`}
          />
          <Tile
            label="HRD failure rate"
            value={fmtPct(stats.hrd_fail_pct, 1)}
            tone={stats.hrd_fail_pct == null ? "muted" : stats.hrd_fail_pct > 0 ? "bad" : "good"}
            sub={`${stats.hrd_failed_items} of ${stats.hrd_total_items} high-risk checks failed`}
          />
          <Tile
            label="Calls with an HRD failure"
            value={String(stats.hrd_failed_calls)}
            tone={stats.hrd_failed_calls > 0 ? "bad" : stats.calls ? "good" : "muted"}
            sub={
              stats.calls
                ? `${Math.round((stats.hrd_failed_calls * 100) / stats.calls)}% of audited calls`
                : ""
            }
          />
        </div>
      )}

      {/* call types: how the calls in scope split, whatever the call-type filter */}
      {typeCounts.length > 0 && typeTotal > 0 && (
        <section className={`${CARD} px-4 py-3`}>
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 className={SECTION_TITLE}>Call types</h3>
            <p className="text-xs text-gray-400">
              Of {typeTotal} audited call{typeTotal === 1 ? "" : "s"}. Click one to show only those
              calls.
            </p>
          </div>
          <div className="mt-2 flex h-2 overflow-hidden rounded-full bg-gray-200" aria-hidden>
            {typeCounts.map((c) =>
              c.count > 0 ? (
                <span
                  key={typeValue(c.name)}
                  className={`${callTypeBar(callTypeSlot(c.name, typeOrder))} ${
                    callType && callType !== typeValue(c.name) ? "opacity-30" : ""
                  }`}
                  style={{ width: `${(c.count * 100) / typeTotal}%` }}
                />
              ) : null,
            )}
          </div>
          <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
            {typeCounts.map((c) => {
              const value = typeValue(c.name);
              const active = callType === value;
              return (
                <button
                  key={value}
                  onClick={() => setCallType(active ? "" : value)}
                  title={c.description ?? (c.name ? undefined : "Calls that fitted none of the call types")}
                  aria-pressed={active}
                  className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left transition ${
                    active
                      ? "border-[#8c3a55] bg-[#dd9aa6]/15"
                      : "border-gray-200 bg-white hover:border-[#dd9aa6] hover:bg-[#dd9aa6]/5"
                  }`}
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <span
                      className={`h-2.5 w-2.5 shrink-0 rounded-full ${callTypeBar(callTypeSlot(c.name, typeOrder))}`}
                    />
                    <span className={`truncate text-sm ${c.name ? "font-medium text-gray-900" : "text-gray-500"}`}>
                      {c.name ?? "Not classified"}
                    </span>
                  </span>
                  <span className="shrink-0 text-right">
                    <span className="block text-sm font-bold tabular-nums text-gray-900">{c.count}</span>
                    <span className="block text-[0.7rem] tabular-nums text-gray-500">
                      {Math.round((c.count * 100) / typeTotal)}%
                    </span>
                  </span>
                </button>
              );
            })}
          </div>
        </section>
      )}

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_300px]">
        {/* the calls */}
        <section className={`${CARD} overflow-hidden`}>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[860px] text-sm">
              <thead className="border-b border-gray-200/80 bg-gray-50/80 text-left text-[0.7rem] text-gray-500">
                <tr>
                  <Th k="filename" className="pl-4">Recording</Th>
                  <Th k="date">Uploaded</Th>
                  <Th k="agent">Agent</Th>
                  <th className="px-3 py-2 font-semibold uppercase tracking-wide">Call type</th>
                  <Th k="score">QA score</Th>
                  <Th k="hrd">HRD failed</Th>
                  <th className="px-3 py-2 font-semibold uppercase tracking-wide">Outcome</th>
                  <th className="w-6" />
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr
                    key={r.call_id}
                    tabIndex={0}
                    onClick={() => onOpenAudit(r.call_id)}
                    onKeyDown={(e) => e.key === "Enter" && onOpenAudit(r.call_id)}
                    className="cursor-pointer border-t border-gray-200/60 outline-none first:border-t-0 hover:bg-[#dd9aa6]/10 focus-visible:bg-[#dd9aa6]/15"
                    title="Open the audit for this call"
                  >
                    {/* The recording name is how a supervisor recognises a call: show all of
                        it (wrapping) rather than cutting it off. */}
                    <td className="min-w-[13rem] py-2.5 pl-4 pr-3">
                      <span className="block break-all font-medium leading-snug text-gray-900">
                        {r.original_filename ?? (
                          <span className="font-mono text-xs text-gray-500">{r.call_id.slice(0, 8)}</span>
                        )}
                      </span>
                    </td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-xs text-gray-600">
                      {fmtDateTime(r.uploaded_at)}
                    </td>
                    <td className="max-w-[10rem] truncate px-3 py-2.5 text-gray-700" title={r.agent_name ?? ""}>
                      {r.agent_name ?? "–"}
                    </td>
                    <td className="px-3 py-2.5">
                      <CallTypePill name={r.call_type} slot={callTypeSlot(r.call_type, typeOrder)} />
                    </td>
                    <td className="px-3 py-2.5">
                      <ScoreCell score={r.score_pct} threshold={r.pass_threshold} />
                    </td>
                    <td className="px-3 py-2.5">
                      <HrdChip failed={r.hrd_failed} total={r.hrd_total} />
                    </td>
                    <td className="max-w-[11rem] truncate px-3 py-2.5 text-xs text-gray-600" title={r.call_outcome ?? ""}>
                      {r.call_outcome ?? "–"}
                    </td>
                    <td className="pr-3 text-gray-300">›</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {isLoading ? (
            <p className="flex items-center justify-center gap-2 px-4 py-8 text-sm text-gray-500">
              <Spinner /> Loading audits…
            </p>
          ) : (
            rows.length === 0 && (
              <Empty>
                {filtered
                  ? "No audited calls match these filters. Try a wider date range."
                  : "No calls have been audited yet. Upload recordings once a scorecard is switched on."}
              </Empty>
            )
          )}
          <Pager offset={offset} limit={LIMIT} total={total} onPage={setOffset} />
        </section>

        {/* by agent, weakest first */}
        <section className={`${CARD} self-start overflow-hidden`}>
          <div className="px-4 py-3">
            <h3 className={SECTION_TITLE}>By agent / folder</h3>
            <p className="mt-0.5 text-xs text-gray-400">Lowest average first. Click to filter.</p>
          </div>
          {!stats || stats.agents.length === 0 ? (
            <Empty>Nothing to show yet.</Empty>
          ) : (
            <ul className="border-t border-gray-200/80">
              {stats.agents.map((a) => {
                const active = agentId !== "" && agentId === a.agent_id;
                return (
                  <li key={a.agent_id ?? "none"} className="border-b border-gray-200/60 last:border-b-0">
                    <button
                      onClick={() => setAgentId(active ? "" : a.agent_id ?? "")}
                      className={`flex w-full items-center justify-between gap-3 px-4 py-2 text-left hover:bg-gray-50 ${
                        active ? "bg-[#dd9aa6]/15" : ""
                      }`}
                    >
                      <span className="min-w-0">
                        <span className="block truncate text-sm font-medium text-gray-900">
                          {a.agent_name ?? "Unknown"}
                        </span>
                        <span className="block text-xs text-gray-500">
                          {a.calls} call{a.calls === 1 ? "" : "s"}
                          {a.hrd_failed_calls > 0 && (
                            <span className="text-rose-600"> · {a.hrd_failed_calls} with HRD failure</span>
                          )}
                        </span>
                      </span>
                      <span className={`shrink-0 text-sm font-bold tabular-nums ${TONE_TEXT[scoreTone(a.avg_score, threshold)]}`}>
                        {fmtPct(a.avg_score)}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
