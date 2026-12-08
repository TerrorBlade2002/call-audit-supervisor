import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "../lib/api";
import { useToasts } from "../lib/toast";
import { fmtDateTime, HandlingPill } from "./qa/shared";

type Source = "audits" | "reports";

/**
 * Every objection customers raised, in one place.
 *
 * "QA audits" is the richer log: the objection's type, how the agent handled it, what was
 * missing and a rebuttal that works. It is what a trainer needs to build rebuttal practice.
 * "Detailed reports" is the older log written by the feedback report: the objection and
 * whether it was cleared.
 */
export function ObjectionsPanel({
  portfolioId,
  onClose,
  onOpenAudit,
}: {
  portfolioId: string;
  onClose: () => void;
  onOpenAudit?: (callId: string) => void;
}) {
  const push = useToasts((s) => s.push);
  const [source, setSource] = useState<Source>("audits");
  const [handling, setHandling] = useState("");
  const [q, setQ] = useState("");

  const audits = useQuery({
    queryKey: ["audit-objections", portfolioId],
    queryFn: () => api.listAuditObjections(portfolioId, {}),
  });
  const reports = useQuery({
    queryKey: ["objection-log", portfolioId],
    queryFn: () => api.getObjectionLog(portfolioId),
    enabled: source === "reports",
  });

  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (audits.data ?? []).filter(
      (r) =>
        (!handling || r.handling === handling) &&
        (!needle ||
          r.objection.toLowerCase().includes(needle) ||
          r.category.toLowerCase().includes(needle) ||
          (r.agent_name ?? "").toLowerCase().includes(needle)),
    );
  }, [audits.data, handling, q]);

  const download = async () => {
    try {
      if (source === "audits") await api.exportObjections(portfolioId, {});
      else await api.downloadObjectionCsv(portfolioId);
    } catch {
      push("Export failed.", "error");
    }
  };

  const tab = (key: Source, label: string) => (
    <button
      onClick={() => setSource(key)}
      className={`px-3 py-1 text-sm font-medium transition ${
        source === key ? "bg-[#8c3a55] text-white" : "text-gray-600 hover:bg-gray-100"
      }`}
    >
      {label}
    </button>
  );
  const field = "rounded-lg border border-gray-300 bg-white px-2.5 py-1.5 text-sm";
  const th = "px-3 py-2";
  const empty = source === "audits" ? !audits.data?.length : !reports.data?.length;

  return (
    <div className="mx-auto max-w-7xl p-6">
      <div className="mb-4 flex items-center justify-between">
        <button onClick={onClose} className="text-sm text-[#c0567f] hover:underline">
          ← Back
        </button>
        <button
          onClick={download}
          disabled={empty}
          className="rounded-lg border border-gray-300 bg-white px-3 py-1.5 text-sm hover:bg-gray-50 disabled:opacity-50"
        >
          ⤓ Download CSV
        </button>
      </div>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-ink">Objections</h2>
          <p className="text-xs text-gray-500">
            {source === "audits"
              ? "From the QA audits: what the customer objected to, how it was handled, and a rebuttal that works."
              : "From the detailed feedback reports: the objection and whether it was cleared."}
          </p>
        </div>
        <div className="inline-flex overflow-hidden rounded-lg border border-gray-300 bg-white">
          {tab("audits", "QA audits")}
          {tab("reports", "Detailed reports")}
        </div>
      </div>

      {source === "audits" ? (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <select className={field} value={handling} onChange={(e) => setHandling(e.target.value)}>
              <option value="">All handling</option>
              <option value="FAILED">Not handled</option>
              <option value="PARTIAL">Partly handled</option>
              <option value="WELL">Handled well</option>
            </select>
            <input
              className={`${field} w-72`}
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Search objection, type or agent"
            />
            <span className="text-xs text-gray-500">
              {shown.length} objection{shown.length === 1 ? "" : "s"}
            </span>
          </div>
          <div className="overflow-x-auto rounded-xl border border-gray-200 bg-white/70">
            <table className="w-full min-w-[64rem] text-sm">
              <thead className="bg-gray-50/90 text-left text-xs uppercase text-gray-500">
                <tr>
                  <th className={th}>Objection</th>
                  <th className={th}>Handling</th>
                  <th className={th}>What the agent did</th>
                  <th className={th}>What was missing</th>
                  <th className={th}>A rebuttal that works</th>
                  <th className={th}>Call</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((r, i) => (
                  <tr key={`${r.call_id}-${i}`} className="border-t border-gray-200/60 align-top">
                    <td className="max-w-[16rem] px-3 py-2">
                      <span className="font-medium text-ink">{r.objection}</span>
                      {r.category && (
                        <span className="mt-0.5 block text-xs text-gray-500">{r.category}</span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2">
                      <HandlingPill handling={r.handling} />
                    </td>
                    <td className="max-w-[14rem] px-3 py-2 text-gray-700">{r.agent_did || "—"}</td>
                    <td className="max-w-[14rem] px-3 py-2 text-gray-700">{r.missing || "—"}</td>
                    <td className="max-w-[20rem] px-3 py-2 text-gray-700">{r.rebuttal || "—"}</td>
                    <td className="max-w-[14rem] px-3 py-2 text-xs text-gray-500">
                      <button
                        onClick={() => onOpenAudit?.(r.call_id)}
                        className="break-all text-left text-[#c0567f] hover:underline"
                        title="Open this call's audit"
                      >
                        {r.original_filename ?? r.call_id.slice(0, 8)}
                      </button>
                      <span className="mt-0.5 block">
                        {r.agent_name ?? "—"} · {fmtDateTime(r.uploaded_at)}
                      </span>
                    </td>
                  </tr>
                ))}
                {!audits.isLoading && shown.length === 0 && (
                  <tr>
                    <td colSpan={6} className="px-4 py-6 text-center text-gray-400">
                      {audits.data?.length
                        ? "No objection matches these filters."
                        : "No objections yet. They appear here once calls are audited against a QA scorecard."}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <div className="overflow-hidden rounded-xl border border-gray-200 bg-white/70">
          <table className="w-full text-sm">
            <thead className="bg-gray-50/90 text-left text-xs uppercase text-gray-500">
              <tr>
                <th className="px-4 py-2">Recording</th>
                <th className="px-4 py-2">Agent</th>
                <th className="px-4 py-2">Status</th>
                <th className="px-4 py-2">Uploaded</th>
                <th className="px-4 py-2">Objection</th>
              </tr>
            </thead>
            <tbody>
              {(reports.data ?? []).map((r, i) => (
                <tr key={i} className="border-t border-gray-200/60">
                  <td className="max-w-[18rem] px-4 py-2">
                    {r.original_filename ? (
                      <span className="block truncate text-xs text-gray-700" title={r.original_filename}>
                        {r.original_filename}
                      </span>
                    ) : (
                      <span className="font-mono text-xs text-gray-500">{r.call_id.slice(0, 8)}</span>
                    )}
                  </td>
                  <td className="px-4 py-2 text-ink">{r.agent ?? "—"}</td>
                  <td className="px-4 py-2">
                    <span
                      className={`rounded px-2 py-0.5 text-xs font-semibold ${
                        r.cleared ? "bg-emerald-100 text-emerald-700" : "bg-rose-100 text-rose-700"
                      }`}
                    >
                      {r.cleared ? "PASS" : "FAIL"}
                    </span>
                  </td>
                  <td className="px-4 py-2 text-gray-500">{new Date(r.created_at).toLocaleString()}</td>
                  <td className="px-4 py-2 text-ink">{r.text}</td>
                </tr>
              ))}
              {!reports.isLoading && (reports.data ?? []).length === 0 && (
                <tr>
                  <td colSpan={5} className="px-4 py-6 text-center text-gray-400">
                    No objections logged by the detailed reports yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
