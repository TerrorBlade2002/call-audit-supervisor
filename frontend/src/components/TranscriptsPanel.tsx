import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "../lib/api";
import { fmtDateTime, fmtDuration } from "./qa/shared";
import { TranscriptViewer } from "./qa/TranscriptViewer";

// Every call that still has a stored transcript. Read it in place (who said what), or download
// it as an HTML page or plain text. Transcripts leave this list when retention removes them.
export function TranscriptsPanel({
  portfolioId,
  onClose,
}: {
  portfolioId: string;
  onClose: () => void;
}) {
  const [viewing, setViewing] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const { data: rows = [], isLoading } = useQuery({
    queryKey: ["transcript-log", portfolioId],
    queryFn: () => api.getTranscriptLog(portfolioId),
  });
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!needle) return rows;
    return rows.filter(
      (r) =>
        (r.original_filename ?? "").toLowerCase().includes(needle) ||
        (r.agent_name ?? "").toLowerCase().includes(needle),
    );
  }, [rows, q]);

  const link = "text-xs font-medium text-[#c0567f] hover:underline";

  return (
    <div className="mx-auto max-w-5xl p-6">
      <button onClick={onClose} className="mb-4 text-sm text-[#c0567f] hover:underline">
        ← Back
      </button>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-ink">Transcripts</h2>
          <p className="text-xs text-gray-500">
            {rows.length} call{rows.length === 1 ? "" : "s"} with a stored transcript. Kept until the
            retention period removes the recording and transcript.
          </p>
        </div>
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search recording or agent"
          className="w-64 rounded-lg border border-gray-300 bg-white px-2.5 py-1.5 text-sm"
        />
      </div>
      <div className="overflow-hidden rounded-xl border border-gray-200 bg-white/70">
        <table className="w-full text-sm">
          <thead className="bg-gray-50/90 text-left text-xs uppercase text-gray-500">
            <tr>
              <th className="px-4 py-2">Recording</th>
              <th className="px-4 py-2">Agent / folder</th>
              <th className="px-4 py-2">Uploaded</th>
              <th className="px-4 py-2">Length</th>
              <th className="px-4 py-2"></th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.call_id} className="border-t border-gray-200/60 hover:bg-gray-50/60">
                <td className="max-w-[24rem] px-4 py-2">
                  <button
                    onClick={() => setViewing(r.call_id)}
                    className="break-all text-left text-ink hover:text-[#8c3a55] hover:underline"
                    title="Read the transcript"
                  >
                    {r.original_filename ?? `Call ${r.call_id.slice(0, 8)}`}
                  </button>
                </td>
                <td className="px-4 py-2 text-ink">{r.agent_name ?? "—"}</td>
                <td className="whitespace-nowrap px-4 py-2 text-gray-500">{fmtDateTime(r.created_at)}</td>
                <td className="px-4 py-2 tabular-nums text-gray-500">
                  {fmtDuration(r.duration_sec ?? null) ?? "—"}
                </td>
                <td className="whitespace-nowrap px-4 py-2 text-right">
                  <button onClick={() => setViewing(r.call_id)} className={link}>
                    Read
                  </button>
                  <span className="mx-1.5 text-gray-300">·</span>
                  <button
                    onClick={() =>
                      api.downloadTranscript(
                        portfolioId,
                        r.call_id,
                        "html",
                        `${(r.original_filename ?? r.call_id.slice(0, 8)).replace(/\.[^.]+$/, "")}_transcript.html`,
                      )
                    }
                    className={link}
                  >
                    HTML
                  </button>
                  <span className="mx-1.5 text-gray-300">·</span>
                  <button
                    onClick={() =>
                      api.downloadTranscript(
                        portfolioId,
                        r.call_id,
                        "txt",
                        `${(r.original_filename ?? r.call_id.slice(0, 8)).replace(/\.[^.]+$/, "")}_transcript.txt`,
                      )
                    }
                    className={link}
                  >
                    Text
                  </button>
                </td>
              </tr>
            ))}
            {!isLoading && shown.length === 0 && (
              <tr>
                <td colSpan={5} className="px-4 py-6 text-center text-gray-400">
                  {rows.length ? "No transcript matches that search." : "No transcripts yet."}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {viewing && (
        <TranscriptViewer portfolioId={portfolioId} callId={viewing} onClose={() => setViewing(null)} />
      )}
    </div>
  );
}
