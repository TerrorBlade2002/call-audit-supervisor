import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError } from "../../lib/api";
import { useToasts } from "../../lib/toast";
import { fmtDuration } from "./shared";
import { Spinner } from "../ui";

/**
 * A call's transcript as a conversation: who said what, and when. Opens over the page so the
 * reader keeps their place in the audit; `focusSec` (to `focusEndSec`) lands on the lines a
 * piece of evidence came from, highlighted. The same transcript can be downloaded as a standalone HTML page or as text.
 */
export function TranscriptViewer({
  portfolioId,
  callId,
  focusSec = null,
  focusEndSec = null,
  onClose,
}: {
  portfolioId: string;
  callId: string;
  focusSec?: number | null;
  focusEndSec?: number | null;
  onClose: () => void;
}) {
  const push = useToasts((s) => s.push);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const focusRef = useRef<HTMLLIElement>(null);

  const { data, isLoading, error } = useQuery({
    queryKey: ["transcript", portfolioId, callId],
    queryFn: () => api.getTranscript(portfolioId, callId),
    retry: false,
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  // The turn that was being spoken at `focusSec` (the last one that started at or before it),
  // through the last turn that starts before `focusEndSec`: the lines the evidence is on.
  const [focusIndex, focusLast] = useMemo(() => {
    if (focusSec == null || !data) return [-1, -1];
    let first = -1;
    let last = -1;
    data.turns.forEach((t, i) => {
      if (t.start_sec <= focusSec + 0.5) first = i;
      if (focusEndSec != null && t.start_sec < focusEndSec - 0.5) last = i;
    });
    return [first, Math.max(first, last)];
  }, [data, focusSec, focusEndSec]);

  useEffect(() => {
    if (focusIndex >= 0) focusRef.current?.scrollIntoView({ block: "center" });
  }, [focusIndex, data]);

  const needle = query.trim().toLowerCase();
  const matches = useMemo(
    () => (needle && data ? data.turns.filter((t) => t.text.toLowerCase().includes(needle)).length : 0),
    [data, needle],
  );

  const download = async (kind: "html" | "txt") => {
    setBusy(true);
    try {
      const stem = (data?.original_filename ?? `call_${callId.slice(0, 8)}`).replace(/\.[^.]+$/, "");
      await api.downloadTranscript(portfolioId, callId, kind, `${stem}_transcript.${kind}`);
    } catch {
      push("Could not download the transcript.", "error");
    } finally {
      setBusy(false);
    }
  };

  const problem =
    error instanceof ApiError
      ? error.status === 410
        ? "The transcript was removed under the retention policy. The audit and its score are kept."
        : error.status === 403
          ? "You do not have access to transcripts."
          : noTranscriptReason(error)
      : error
        ? "Could not load the transcript."
        : null;

  const highlight = (text: string) => {
    if (!needle) return text;
    const parts: React.ReactNode[] = [];
    const lower = text.toLowerCase();
    let from = 0;
    for (let at = lower.indexOf(needle); at !== -1; at = lower.indexOf(needle, from)) {
      if (at > from) parts.push(text.slice(from, at));
      parts.push(
        <mark key={at} className="rounded bg-amber-200 px-0.5">
          {text.slice(at, at + needle.length)}
        </mark>,
      );
      from = at + needle.length;
    }
    parts.push(text.slice(from));
    return parts;
  };

  const btn =
    "rounded-lg border border-gray-300 bg-white px-2.5 py-1 text-xs font-medium text-ink hover:bg-gray-50 disabled:opacity-50";

  return (
    <div className="fixed inset-0 z-[70] flex justify-end bg-black/30" onMouseDown={onClose}>
      <aside
        role="dialog"
        aria-label="Call transcript"
        className="flex h-full w-full max-w-2xl flex-col bg-white shadow-2xl"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="border-b border-gray-200 px-5 py-3">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <h2 className="text-base font-semibold text-ink">Transcript</h2>
              <p className="break-words text-xs text-gray-500">
                {data?.original_filename ?? `Call ${callId.slice(0, 8)}`}
                {data?.agent_name ? ` · ${data.agent_name}` : ""}
                {data?.duration_sec ? ` · ${fmtDuration(data.duration_sec)}` : ""}
              </p>
            </div>
            <button onClick={onClose} aria-label="Close" className="text-xl leading-none text-gray-400 hover:text-ink">
              ×
            </button>
          </div>
          {data && (
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Find in transcript"
                className="min-w-[10rem] flex-1 rounded-lg border border-gray-300 px-2.5 py-1 text-sm"
              />
              {needle && (
                <span className="text-xs text-gray-500">
                  {matches} turn{matches === 1 ? "" : "s"}
                </span>
              )}
              <button className={btn} disabled={busy} onClick={() => download("html")}>
                ⤓ HTML
              </button>
              <button className={btn} disabled={busy} onClick={() => download("txt")}>
                ⤓ Text
              </button>
            </div>
          )}
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-3">
          {isLoading && (
            <p className="flex items-center gap-2 py-8 text-sm text-gray-500">
              <Spinner /> Loading the transcript…
            </p>
          )}
          {problem && <p className="py-8 text-center text-sm text-gray-500">{problem}</p>}
          {data && (
            <>
              {!data.speakers_named && data.turns.length > 0 && (
                <p className="mb-2 rounded-md bg-gray-50 px-2.5 py-1.5 text-xs text-gray-500">
                  Speakers are labelled as the transcription heard them. Agent and customer are
                  named once the call has a QA audit.
                </p>
              )}
              <ul>
                {data.turns.map((t, i) => {
                  const hit = needle && t.text.toLowerCase().includes(needle);
                  if (needle && !hit) return null;
                  const focused = focusIndex >= 0 && i >= focusIndex && i <= focusLast;
                  return (
                    <li
                      key={i}
                      ref={i === focusIndex ? focusRef : undefined}
                      className={`grid grid-cols-[5.5rem_1fr] gap-3 border-b border-gray-100 py-2 last:border-b-0 ${
                        focused ? "-mx-2 rounded-md bg-amber-50 px-2 ring-1 ring-amber-300" : ""
                      }`}
                    >
                      <span
                        className={`text-xs font-semibold ${
                          t.is_agent
                            ? "text-[#8c3a55]"
                            : data.speakers_named
                              ? "text-blue-700"
                              : "text-slate-600"
                        }`}
                      >
                        {t.role}
                        <span className="block font-normal tabular-nums text-gray-400">
                          {fmtDuration(t.start_sec)}
                        </span>
                      </span>
                      <span className="whitespace-pre-wrap text-sm leading-relaxed text-gray-800">
                        {highlight(t.text)}
                      </span>
                    </li>
                  );
                })}
              </ul>
              {data.turns.length === 0 && (
                <p className="py-8 text-center text-sm text-gray-400">The transcript is empty.</p>
              )}
            </>
          )}
        </div>
        <footer className="border-t border-gray-200 px-5 py-2 text-xs text-gray-400">
          Transcribed automatically; wording and speaker labels can contain errors. The recording
          is the record.
        </footer>
      </aside>
    </div>
  );
}

/** A call audited straight from the recording has no transcript by design; say so. */
function noTranscriptReason(error: ApiError): string {
  try {
    const detail = String(JSON.parse(error.message).detail ?? "");
    if (detail && detail !== "no transcript") return detail;
  } catch {
    // not JSON: fall through to the generic message
  }
  return "No transcript is stored for this call.";
}
