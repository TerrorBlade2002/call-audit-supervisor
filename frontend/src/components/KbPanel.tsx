import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api, ApiError, type KbUploadResult } from "../lib/api";
import { PortfolioPicker } from "./PortfolioPicker";
import { IconPencil, IconTrash } from "./ui";

// What the AI can read as an attached file. Anything else is refused at upload, with a reason.
const ACCEPT = ".pdf,.docx,.xlsx,.pptx,.txt,.md,.csv";
const TYPES_LABEL = "PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx), text, Markdown or CSV";

interface UploadReport {
  summary: string;
  rejected: { filename: string; reason: string }[];
  warnings: string[];
}

function errorDetail(e: unknown, fallback: string): string {
  if (!(e instanceof ApiError)) return fallback;
  try {
    return String(JSON.parse(e.message).detail ?? fallback);
  } catch {
    return `${fallback} (${e.status})`;
  }
}

export function KbPanel({ portfolioId, onClose }: { portfolioId: string; onClose: () => void }) {
  const qc = useQueryClient();
  const fileInput = useRef<HTMLInputElement>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [report, setReport] = useState<UploadReport | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  // Which portfolios the document(s) will be uploaded to — defaults to the one being viewed.
  const [targets, setTargets] = useState<Set<string>>(() => new Set([portfolioId]));

  const { data: docs = [], isLoading } = useQuery({
    queryKey: ["kb", portfolioId],
    queryFn: () => api.listKb(portfolioId),
  });

  // Upload the same file(s) to EACH selected portfolio (fan-out), so a doc is available only on
  // the portfolios chosen here. Each call is authorized server-side per portfolio. Every file
  // is checked on the server (and shown to that portfolio's AI model) before it is saved; a
  // file the AI can't read comes back with the reason instead of being added.
  const upload = useMutation({
    mutationFn: async (files: File[]) => {
      const ids = [...targets];
      const results = await Promise.allSettled(ids.map((pid) => api.uploadKb(pid, files)));
      return { ids, results };
    },
    onSuccess: ({ ids, results }) => {
      const done = results
        .map((r, i) => (r.status === "fulfilled" ? { pid: ids[i], out: r.value } : null))
        .filter((x): x is { pid: string; out: KbUploadResult } => x !== null);
      const failed = results.filter((r) => r.status === "rejected") as PromiseRejectedResult[];
      done.forEach(({ pid }) => qc.invalidateQueries({ queryKey: ["kb", pid] }));

      const addedNames = new Set(done.flatMap(({ out }) => out.added.map((d) => d.filename)));
      const seen = new Set<string>();
      const rejected = done
        .flatMap(({ out }) => out.rejected)
        .filter((r) => {
          const key = `${r.filename}|${r.reason}`;
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        });
      const warnings = [...new Set(done.flatMap(({ out }) => out.warnings))];
      let summary =
        addedNames.size > 0
          ? `Added ${addedNames.size} document(s) to ${done.length} portfolio(s).`
          : "No documents were added.";
      if (failed.length > 0) {
        summary += ` ${failed.length} portfolio(s) failed: ${errorDetail(
          failed[0].reason,
          "upload failed",
        )}.`;
      }
      setMsg(null);
      setReport({ summary, rejected, warnings });
      if (rejected.length === 0 && failed.length === 0) setAddOpen(false);
    },
    onError: (e) => {
      setReport(null);
      setMsg(errorDetail(e, "Upload failed."));
    },
  });

  const remove = useMutation({
    mutationFn: (id: string) => api.deleteKb(portfolioId, id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["kb", portfolioId] }),
  });

  // Rename a document's display name (local to this portfolio's copy).
  const rename = useMutation({
    mutationFn: ({ id, name }: { id: string; name: string }) =>
      api.renameKbDoc(portfolioId, id, name),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["kb", portfolioId] });
      setMsg("Document renamed.");
    },
    onError: (e) =>
      setMsg(e instanceof ApiError ? `Rename failed (${e.status}).` : "Rename failed."),
  });

  return (
    <div className="mx-auto max-w-3xl p-6">
      <div className="mb-5 flex items-center justify-between">
        <button onClick={onClose} className="text-sm font-medium text-[#c0567f] hover:underline">
          ← Back to calls
        </button>
        <h2 className="text-lg font-semibold text-ink">Knowledge Base</h2>
        <button
          onClick={() => {
            setTargets(new Set([portfolioId]));
            setMsg(null);
            setReport(null);
            setAddOpen((v) => !v);
          }}
          disabled={upload.isPending}
          className="rounded-lg bg-accent px-3 py-1.5 text-sm font-medium text-white hover:opacity-90 disabled:opacity-50"
        >
          {addOpen ? "Cancel" : "+ Add document"}
        </button>
      </div>

      {addOpen && (
        <div className="mb-4 rounded-xl border border-gray-200 bg-white/70 p-4">
          <input
            ref={fileInput}
            type="file"
            multiple
            accept={ACCEPT}
            className="hidden"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []);
              if (files.length) upload.mutate(files);
              e.target.value = "";
            }}
          />
          <p className="mb-2 text-sm font-medium text-ink">Upload to which portfolios?</p>
          <PortfolioPicker selected={targets} onChange={setTargets} className="mb-3" />
          <button
            onClick={() => fileInput.current?.click()}
            disabled={targets.size === 0 || upload.isPending}
            className="rounded-lg bg-[#dd9aa6] px-3 py-1.5 text-sm font-medium text-white hover:opacity-90 disabled:opacity-50"
          >
            {upload.isPending
              ? "Uploading and checking each file…"
              : `Choose file(s) → upload to ${targets.size} portfolio(s)`}
          </button>
          <p className="mt-2 text-xs text-gray-500">
            {TYPES_LABEL}. Each file is opened and shown to the AI once before it is saved; a
            file the AI can't read is refused with the reason. The document is added to each
            selected portfolio's knowledge base, and available only there.
          </p>
        </div>
      )}

      {msg && <p className="mb-3 rounded-lg bg-sky-50 px-3 py-2 text-sm text-sky-800">{msg}</p>}
      {report && (
        <div className="mb-3 space-y-2">
          <p className="rounded-lg bg-sky-50 px-3 py-2 text-sm text-sky-800">{report.summary}</p>
          {report.rejected.length > 0 && (
            <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">
              <p className="mb-1 font-medium">
                {report.rejected.length === 1
                  ? "This file wasn't added:"
                  : `These ${report.rejected.length} files weren't added:`}
              </p>
              <ul className="space-y-1">
                {report.rejected.map((r) => (
                  <li key={`${r.filename}|${r.reason}`}>
                    <span className="font-medium">{r.filename}</span> — {r.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {report.warnings.length > 0 && (
            <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800">
              {report.warnings.map((w) => (
                <p key={w}>{w}</p>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="overflow-hidden rounded-xl border border-gray-200 bg-white">
        {isLoading && <p className="p-4 text-sm text-gray-400">Loading…</p>}
        {docs.map((d) => (
          <div
            key={d.id}
            className="flex items-center justify-between gap-3 border-b border-gray-100 px-4 py-3 last:border-0"
          >
            <div className="min-w-0">
              <div className="truncate text-sm font-medium text-ink">
                {d.filename || `Document ${d.id.slice(0, 8)}`}
              </div>
              <div className="text-xs text-gray-400">
                {d.kind ? `${d.kind} · ` : ""}
                {d.page_count != null ? `${d.page_count} pages · ` : ""}added{" "}
                {new Date(d.created_at).toLocaleDateString()}
              </div>
              {!d.ai_readable && (
                <div className="mt-0.5 text-xs text-rose-700">
                  The AI can't read this file type, so it is left out of audits. Re-upload it as{" "}
                  {TYPES_LABEL}, then delete this copy.
                </div>
              )}
            </div>
            <div className="flex items-center gap-1">
              <button
                title="Rename document"
                onClick={() => {
                  const current = d.filename || "";
                  const name = window.prompt("Rename this document", current)?.trim();
                  if (name && name !== current) rename.mutate({ id: d.id, name });
                }}
                className="rounded-md p-1.5 text-gray-400 transition hover:bg-gray-100 hover:text-ink"
              >
                <IconPencil />
              </button>
              <button
                title="Delete document"
                disabled={remove.isPending}
                onClick={() => {
                  if (window.confirm(`Delete “${d.filename || "this document"}” from the KB?`))
                    remove.mutate(d.id);
                }}
                className="rounded-md p-1.5 text-gray-400 transition hover:bg-red-50 hover:text-red-600 disabled:opacity-40"
              >
                <IconTrash />
              </button>
            </div>
          </div>
        ))}
        {!isLoading && docs.length === 0 && (
          <p className="p-6 text-center text-sm text-gray-400">
            No documents yet. Add the portfolio's SOPs, scripts and rate sheets to ground
            the audits.
          </p>
        )}
      </div>
      <p className="mt-3 text-xs text-gray-500">
        Documents are stored per portfolio and attached to the AI as the original files, so
        tables, layout and scanned pages are read as they are. This list shows the current
        portfolio's documents. Only supervisors and super admins can manage documents.
      </p>
    </div>
  );
}
