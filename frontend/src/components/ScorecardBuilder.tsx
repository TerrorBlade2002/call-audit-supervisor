import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  ApiError,
  type CallTypeModel,
  type MetricModel,
  type ScorecardInput,
  type ScorecardItemModel,
  type ScorecardTemplate,
  type ScoringType,
  type Severity,
} from "../lib/api";
import { useCaps } from "../lib/roles";
import { useToasts } from "../lib/toast";
import { CallTypesEditor } from "./qa/CallTypesEditor";
import { MetricsEditor } from "./qa/MetricsEditor";
import { ReapplyDialog } from "./qa/ReapplyDialog";
import { CARD, fmtPts, SECTION_TITLE } from "./qa/shared";
import { IconTrash, Toggle } from "./ui";

interface Draft {
  name: string;
  pass_threshold: number;
  process_brief: string;
  items: ScorecardItemModel[];
  metrics: MetricModel[];
  call_types: CallTypeModel[];
}

const copyTypes = (types: CallTypeModel[]): CallTypeModel[] =>
  types.map((c) => ({ name: c.name, description: c.description ?? "" }));

/** A stored / template / imported metric as an editable draft (the id is not kept). */
const toDraftMetric = (m: {
  text?: unknown;
  guidance?: unknown;
  reasons?: unknown;
}): MetricModel => ({
  text: String(m.text ?? ""),
  guidance: m.guidance ? String(m.guidance) : "",
  reasons: Array.isArray(m.reasons) ? m.reasons.map((r) => String(r)) : [],
});

const blankItem = (): ScorecardItemModel => ({
  text: "",
  weight: 5,
  severity: "LRD",
  scoring: "OBJECTIVE",
  auditable: true,
  scored: true,
  guidance: "",
});

const SEVERITIES: { value: Severity; label: string }[] = [
  { value: "HRD", label: "HRD · high risk" },
  { value: "MRD", label: "MRD · medium" },
  { value: "LRD", label: "LRD · low" },
];
const SCORINGS: { value: ScoringType; label: string }[] = [
  { value: "OBJECTIVE", label: "Objective · all or nothing" },
  { value: "SUBJECTIVE", label: "Subjective · partial allowed" },
];

function clean(d: Draft): ScorecardInput {
  return {
    name: d.name.trim(),
    pass_threshold: d.pass_threshold,
    process_brief: d.process_brief.trim() || null,
    items: d.items.map((i) => ({
      text: i.text.trim(),
      weight: Number(i.weight),
      severity: i.severity,
      scoring: i.scoring,
      auditable: i.auditable,
      // Monitor-only only means something for an item the AI can judge.
      scored: i.auditable ? i.scored !== false : true,
      guidance: (i.guidance ?? "").trim() || null,
    })),
    metrics: d.metrics.map((m) => ({
      text: m.text.trim(),
      guidance: (m.guidance ?? "").trim() || null,
      reasons: m.reasons.map((r) => r.trim()).filter(Boolean),
    })),
    call_types: d.call_types.map((c) => ({
      name: c.name.trim().replace(/\s+/g, " "),
      description: c.description.trim(),
    })),
  };
}

/** Accept an exported scorecard (or a template-shaped file) and coerce it into a draft. */
function parseImport(raw: string, defaultTypes: CallTypeModel[]): Draft {
  const data = JSON.parse(raw) as Record<string, unknown>;
  const items = Array.isArray(data.items) ? data.items : null;
  if (!items || items.length === 0) throw new Error("The file has no “items” list.");
  const sev = (v: unknown): Severity =>
    (["HRD", "MRD", "LRD"] as const).find((s) => s === String(v ?? "").toUpperCase()) ?? "LRD";
  const sco = (v: unknown): ScoringType =>
    String(v ?? "").toUpperCase() === "SUBJECTIVE" ? "SUBJECTIVE" : "OBJECTIVE";
  return {
    name: String(data.name ?? "Imported scorecard").slice(0, 200),
    pass_threshold: Math.max(0, Math.min(100, Number(data.pass_threshold ?? 70) || 70)),
    process_brief: data.process_brief ? String(data.process_brief).slice(0, 6000) : "",
    items: items.map((entry, n) => {
      const it = entry as Record<string, unknown>;
      const text = String(it.text ?? "").trim();
      if (!text) throw new Error(`Item ${n + 1} has no text.`);
      const weight = Number(it.weight);
      if (!(weight > 0)) throw new Error(`Item ${n + 1} needs a weight above 0.`);
      return {
        text,
        weight,
        severity: sev(it.severity),
        scoring: sco(it.scoring),
        auditable: it.auditable !== false,
        scored: it.scored !== false,
        guidance: it.guidance ? String(it.guidance) : "",
      };
    }),
    metrics: (Array.isArray(data.metrics) ? data.metrics : [])
      .map((m) => toDraftMetric(m as Record<string, unknown>))
      .filter((m) => m.text.trim()),
    // A file from before call types existed gets the default ones.
    call_types: Array.isArray(data.call_types)
      ? (data.call_types as Record<string, unknown>[])
          .map((c) => ({ name: String(c.name ?? "").trim(), description: String(c.description ?? "") }))
          .filter((c) => c.name)
      : copyTypes(defaultTypes),
  };
}

function errorText(e: unknown, fallback: string): string {
  if (e instanceof ApiError) {
    if (e.status === 403) return "You don't have permission to do that.";
    try {
      const detail = JSON.parse(e.message).detail;
      if (typeof detail === "string") return detail;
      if (Array.isArray(detail) && detail[0]?.msg) return String(detail[0].msg);
    } catch {
      /* fall through */
    }
  }
  return fallback;
}

/**
 * Build and maintain the short QA scorecard for a process: the items, how many points each is
 * worth, how severe a miss is, and how the AI should judge it. Works like the checklist
 * builder, with one extra rule shown in the UI: a scorecard that has already scored calls is
 * never changed in place (saving publishes a new version) so past scores stay explainable.
 */
export function ScorecardBuilder({
  portfolioId,
  onClose,
}: {
  portfolioId: string;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const caps = useCaps(portfolioId);
  const push = useToasts((s) => s.push);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [baseline, setBaseline] = useState<string>("");
  const [newMode, setNewMode] = useState(false);
  const [openGuidance, setOpenGuidance] = useState<Set<number>>(new Set());
  const [menuOpen, setMenuOpen] = useState(false);
  // After a save that published a new version: offer to bring past calls onto it.
  const [offerReapply, setOfferReapply] = useState(false);
  const [reapplyOpen, setReapplyOpen] = useState(false);
  const jsonInput = useRef<HTMLInputElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  const { data: scorecards, isLoading } = useQuery({
    queryKey: ["scorecards", portfolioId],
    queryFn: () => api.listScorecards(portfolioId),
  });
  const { data: templates = [] } = useQuery({
    queryKey: ["scorecard-templates", portfolioId],
    queryFn: () => api.listScorecardTemplates(portfolioId),
    staleTime: Infinity,
  });
  const { data: detail } = useQuery({
    queryKey: ["scorecard", portfolioId, selectedId],
    queryFn: () => api.getScorecard(portfolioId, selectedId!),
    enabled: !!selectedId && !newMode,
  });
  // Every built-in template carries the default call types; a blank scorecard starts with them.
  const defaultTypes = useMemo(
    () => copyTypes(templates.find((t) => t.call_types?.length)?.call_types ?? []),
    [templates],
  );

  // First load: open the scorecard that is in use (or the first one).
  useEffect(() => {
    if (!scorecards || selectedId || newMode) return;
    if (scorecards.length) setSelectedId((scorecards.find((s) => s.in_use) ?? scorecards[0]).id);
  }, [scorecards, selectedId, newMode]);

  // Load the selected scorecard into the editor.
  useEffect(() => {
    if (!detail || newMode || detail.id !== selectedId) return;
    const d: Draft = {
      name: detail.name,
      pass_threshold: detail.pass_threshold,
      process_brief: detail.process_brief ?? "",
      items: detail.items.map((i) => ({ ...i, guidance: i.guidance ?? "" })),
      metrics: (detail.metrics ?? []).map(toDraftMetric),
      call_types: copyTypes(detail.call_types ?? []),
    };
    setDraft(d);
    setBaseline(JSON.stringify(clean(d)));
    setOpenGuidance(new Set());
  }, [detail, newMode, selectedId]);

  useEffect(() => {
    const onDoc = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, []);

  const startNew = (d: Draft) => {
    setNewMode(true);
    setSelectedId(null);
    setDraft(d);
    setBaseline("");
    setOpenGuidance(new Set());
    setMenuOpen(false);
  };
  const fromTemplate = (t: ScorecardTemplate) =>
    startNew({
      name: t.name,
      pass_threshold: t.pass_threshold,
      process_brief: t.process_brief ?? "",
      items: t.items.map((i) => ({ ...i, guidance: i.guidance ?? "" })),
      metrics: (t.metrics ?? []).map(toDraftMetric),
      call_types: copyTypes(t.call_types ?? defaultTypes),
    });
  const openExisting = (id: string) => {
    setNewMode(false);
    setDraft(null);
    setSelectedId(id);
  };

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["scorecards", portfolioId] });
    qc.invalidateQueries({ queryKey: ["scorecard", portfolioId] });
  };

  const save = useMutation({
    mutationFn: async () => {
      const body = clean(draft!);
      return newMode || !selectedId
        ? api.createScorecard(portfolioId, body)
        : api.updateScorecard(portfolioId, selectedId, body);
    },
    onSuccess: (saved) => {
      const versioned = !newMode && saved.id !== selectedId;
      setOfferReapply(versioned && saved.in_use);
      setNewMode(false);
      setDraft(null);
      setSelectedId(saved.id);
      refresh();
      push(
        versioned
          ? `Saved as version ${saved.version}. Calls already scored keep their earlier score until you apply it to them.`
          : newMode
            ? saved.in_use
              ? "Scorecard created and switched on. New calls will be scored with it."
              : "Scorecard created. Switch it on to score new calls with it."
            : "Scorecard saved.",
        "success",
      );
    },
    onError: (e) => push(errorText(e, "Could not save the scorecard."), "error"),
  });
  const inUse = useMutation({
    mutationFn: (on: boolean) => api.setScorecardInUse(portfolioId, selectedId!, on),
    onSuccess: (_d, on) => {
      refresh();
      push(
        on
          ? "Switched on. Calls processed from now are scored with this scorecard."
          : "Switched off. New calls will not be scored until a scorecard is switched on.",
        on ? "success" : "info",
      );
    },
    onError: (e) => push(errorText(e, "Could not change the setting."), "error"),
  });
  const del = useMutation({
    mutationFn: () => api.deleteScorecard(portfolioId, selectedId!),
    onSuccess: () => {
      setSelectedId(null);
      setDraft(null);
      refresh();
      push("Scorecard deleted. Calls it already scored keep their scores.", "info");
    },
    onError: (e) => push(errorText(e, "Could not delete the scorecard."), "error"),
  });

  const totals = useMemo(() => {
    const items = draft?.items ?? [];
    const sum = (xs: ScorecardItemModel[]) => xs.reduce((a, i) => a + (Number(i.weight) || 0), 0);
    return {
      count: items.length,
      total: sum(items),
      fromCall: sum(items.filter((i) => i.auditable && i.scored !== false)),
      monitor: items.filter((i) => i.auditable && i.scored === false).length,
      hrd: items.filter((i) => i.severity === "HRD").length,
      subjective: items.filter((i) => i.scoring === "SUBJECTIVE").length,
      nonAuditable: items.filter((i) => !i.auditable).length,
    };
  }, [draft]);

  const update = (idx: number, patch: Partial<ScorecardItemModel>) =>
    setDraft((d) => d && { ...d, items: d.items.map((it, i) => (i === idx ? { ...it, ...patch } : it)) });
  const move = (idx: number, delta: number) =>
    setDraft((d) => {
      if (!d) return d;
      const to = idx + delta;
      if (to < 0 || to >= d.items.length) return d;
      const items = [...d.items];
      [items[idx], items[to]] = [items[to], items[idx]];
      return { ...d, items };
    });
  const toggleGuidance = (idx: number) =>
    setOpenGuidance((prev) => {
      const next = new Set(prev);
      next.has(idx) ? next.delete(idx) : next.add(idx);
      return next;
    });

  const onImport = async (file: File) => {
    try {
      startNew(parseImport(await file.text(), defaultTypes));
      push("Scorecard loaded from the file. Review it, then create it.", "info");
    } catch (e) {
      push(`Could not read that file: ${e instanceof Error ? e.message : "invalid JSON"}`, "error");
    }
  };
  const onExport = () => {
    if (!draft) return;
    const blob = new Blob([JSON.stringify(clean(draft), null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${draft.name.replace(/[^\w.-]+/g, "_") || "scorecard"}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const problems: string[] = [];
  if (draft) {
    if (!draft.name.trim()) problems.push("Give the scorecard a name.");
    if (draft.items.length === 0) problems.push("Add at least one item.");
    if (draft.items.some((i) => !i.text.trim())) problems.push("Every item needs its wording.");
    if (draft.items.some((i) => !(Number(i.weight) > 0))) problems.push("Every item needs points above 0.");
    const metricNames = draft.metrics.map((m) => m.text.trim().toLowerCase());
    if (metricNames.some((n) => !n)) problems.push("Every tracked metric needs a name.");
    else if (new Set(metricNames).size !== metricNames.length)
      problems.push("Two tracked metrics have the same name.");
    const typeNames = draft.call_types.map((c) => c.name.trim().replace(/\s+/g, " ").toLowerCase());
    if (typeNames.some((n) => !n)) problems.push("Every call type needs a name.");
    else if (new Set(typeNames).size !== typeNames.length)
      problems.push("Two call types have the same name.");
    else if (typeNames.some((n) => ["not classified", "other", "none", "unclassified"].includes(n)))
      problems.push("“Not classified” is reserved for calls that fit no type: pick another name.");
  }
  const dirty = !!draft && (newMode || JSON.stringify(clean(draft)) !== baseline);
  const current = scorecards?.find((s) => s.id === selectedId);
  const allGuidanceOpen = !!draft && draft.items.length > 0 && openGuidance.size === draft.items.length;
  const btn = "rounded-lg border border-gray-300 bg-white px-3 py-1.5 text-sm hover:bg-gray-50 disabled:opacity-40";
  const field = "rounded-lg border border-gray-300 bg-white px-2 py-1.5 text-sm text-ink";

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-6">
      {/* toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button onClick={onClose} className="text-sm text-[#c0567f] hover:underline">
          ← Back
        </button>
        <div className="flex flex-wrap items-center gap-2">
          {dirty && !problems.length && <span className="text-xs text-amber-600">Unsaved changes</span>}
          <input
            ref={jsonInput}
            type="file"
            accept=".json,application/json"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) onImport(f);
              e.target.value = "";
            }}
          />
          {caps.canManage && (
            <button className={btn} onClick={() => jsonInput.current?.click()} title="Load a scorecard from a .json file as a new scorecard">
              Import JSON
            </button>
          )}
          <button className={btn} onClick={onExport} disabled={!draft} title="Download this scorecard as JSON (re-importable into any process)">
            Export JSON
          </button>
          {caps.canManage && (
            <button
              onClick={() => save.mutate()}
              disabled={!draft || !dirty || problems.length > 0 || save.isPending}
              title={problems[0]}
              className="rounded-lg bg-[#8c3a55] px-4 py-1.5 text-sm font-medium text-white hover:brightness-110 disabled:opacity-40"
            >
              {save.isPending ? "Saving…" : newMode ? "Create scorecard" : "Save"}
            </button>
          )}
        </div>
      </div>

      <div>
        <h2 className="text-lg font-semibold text-ink">QA scorecard</h2>
        <p className="text-sm text-gray-500">
          The short, weighted scorecard behind each call's QA score. The AI marks every item Yes /
          No / Partial / N/A; the score is the points earned out of the points that applied.
        </p>
      </div>

      {/* which scorecard */}
      <div className={`${CARD} flex flex-wrap items-center gap-2 p-3`}>
        <span className={SECTION_TITLE}>Scorecard</span>
        <select
          className={`${field} max-w-xs disabled:opacity-60`}
          value={newMode ? "" : selectedId ?? ""}
          onChange={(e) => e.target.value && openExisting(e.target.value)}
          disabled={newMode || !scorecards?.length}
        >
          {newMode && <option value="">(new scorecard, not saved yet)</option>}
          {!newMode && !scorecards?.length && <option value="">No scorecards yet</option>}
          {(scorecards ?? []).map((s) => (
            <option key={s.id} value={s.id}>
              {s.name} · v{s.version}
              {s.in_use ? " (in use)" : ""}
            </option>
          ))}
        </select>
        {caps.canManage && (
          <div ref={menuRef} className="relative">
            <button
              onClick={() => setMenuOpen((v) => !v)}
              className="rounded-lg border border-[#dd9aa6] px-2.5 py-1.5 text-sm font-medium text-[#8c3a55] hover:bg-[#dd9aa6]/10"
            >
              + New scorecard ▾
            </button>
            {menuOpen && (
              <div className="absolute left-0 z-40 mt-1 w-72 overflow-hidden rounded-xl border border-gray-200 bg-white shadow-2xl">
                <div className="border-b border-gray-100 px-3 py-2 text-xs font-semibold uppercase tracking-wide text-gray-400">
                  Start from a template
                </div>
                {templates.map((t) => (
                  <button key={t.key} onClick={() => fromTemplate(t)} className="block w-full px-3 py-2 text-left hover:bg-gray-50">
                    <span className="block text-sm font-medium text-ink">{t.name}</span>
                    <span className="block text-xs text-gray-500">
                      {t.group ? `${t.group} · ` : ""}
                      {t.items.length} items · {t.items.filter((i) => i.severity === "HRD").length} HRD
                    </span>
                  </button>
                ))}
                <button
                  onClick={() =>
                    startNew({
                      name: "",
                      pass_threshold: 70,
                      process_brief: "",
                      items: [blankItem()],
                      metrics: [],
                      call_types: copyTypes(defaultTypes),
                    })
                  }
                  className="block w-full border-t border-gray-100 px-3 py-2 text-left text-sm font-medium text-ink hover:bg-gray-50"
                >
                  Blank scorecard
                </button>
              </div>
            )}
          </div>
        )}
        {newMode && scorecards && scorecards.length > 0 && (
          <button className="text-sm text-gray-500 hover:underline" onClick={() => openExisting(scorecards[0].id)}>
            Cancel
          </button>
        )}
        {!newMode && current && (
          <>
            <label className="ml-auto flex items-center gap-2 text-sm text-gray-700" title="Only one scorecard scores new calls at a time">
              <Toggle
                checked={current.in_use}
                disabled={!caps.canManage || inUse.isPending}
                onChange={(on) => inUse.mutate(on)}
                label="Score new calls with this scorecard"
              />
              {current.in_use ? "Scoring new calls" : "Not in use"}
            </label>
            {caps.isSuperAdmin && (
              <button
                onClick={() => {
                  if (window.confirm(`Delete “${current.name}”? Calls it already scored keep their scores.`))
                    del.mutate();
                }}
                disabled={del.isPending}
                className="rounded-lg border border-red-300 px-2.5 py-1.5 text-sm text-red-600 hover:bg-red-50 disabled:opacity-50"
              >
                Delete
              </button>
            )}
          </>
        )}
      </div>

      {/* nothing yet: lead with the templates */}
      {!draft && !isLoading && !selectedId && (
        <div className={`${CARD} p-5`}>
          <p className="text-sm font-medium text-ink">Start from a ready-made scorecard</p>
          <p className="mt-0.5 text-sm text-gray-500">
            Pick the process closest to yours. You can change every item, weight and rule before
            saving.
          </p>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            {templates.map((t) => (
              <button
                key={t.key}
                onClick={() => fromTemplate(t)}
                disabled={!caps.canManage}
                className="rounded-xl border border-gray-200 bg-white p-3 text-left transition hover:border-[#dd9aa6] hover:bg-[#dd9aa6]/5 disabled:opacity-50"
              >
                <span className="block text-sm font-semibold text-ink">{t.name}</span>
                <span className="block text-xs text-gray-500">
                  {t.group ? `${t.group} · ` : ""}
                  {t.items.length} items · {fmtPts(t.items.reduce((a, i) => a + i.weight, 0))} points ·{" "}
                  {t.items.filter((i) => i.severity === "HRD").length} high-risk
                  {t.metrics?.length ? ` · ${t.metrics.length} tracked metrics` : ""}
                </span>
              </button>
            ))}
          </div>
        </div>
      )}

      {offerReapply && !newMode && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-900">
          <span>
            The new version scores calls processed from now on. Calls already audited keep
            their earlier score unless you apply it to them. Nothing is uploaded again.
          </span>
          <span className="flex shrink-0 gap-2">
            <button
              onClick={() => setReapplyOpen(true)}
              className="rounded-lg bg-[#8c3a55] px-3 py-1.5 text-sm font-medium text-white hover:brightness-110"
            >
              Apply to past calls…
            </button>
            <button
              onClick={() => setOfferReapply(false)}
              className="rounded-lg border border-emerald-300 bg-white px-3 py-1.5 text-sm text-emerald-900 hover:bg-emerald-50"
            >
              Not now
            </button>
          </span>
        </div>
      )}
      {reapplyOpen && (
        <ReapplyDialog
          portfolioId={portfolioId}
          filters={{}}
          scope="all time"
          onClose={() => {
            setReapplyOpen(false);
            setOfferReapply(false);
          }}
        />
      )}

      {draft && (
        <>
          {!newMode && current?.used && (
            <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              This scorecard has already scored calls. Saving a change publishes it as version{" "}
              {current.version + 1}. Calls already scored keep their score until you choose to apply
              the new version to them; changing only points, severity, the pass mark or
              scored / monitor-only then needs no AI, and a new tracked metric is the only
              thing the AI is asked about.
            </p>
          )}

          <div className="flex flex-wrap items-end gap-3">
            <label className="min-w-[16rem] flex-1 text-sm">
              <span className="text-gray-500">Name</span>
              <input
                className={`${field} mt-1 w-full`}
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                placeholder="e.g. Key2 Recovery QA Scorecard"
              />
            </label>
            <label className="text-sm">
              <span className="text-gray-500">Pass mark</span>
              <span className="mt-1 flex items-center gap-1">
                <input
                  type="number"
                  min={0}
                  max={100}
                  className={`${field} w-20 text-right`}
                  value={draft.pass_threshold}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      pass_threshold: Math.max(0, Math.min(100, Math.round(Number(e.target.value) || 0))),
                    })
                  }
                />
                <span className="text-gray-500">%</span>
              </span>
            </label>
            <p className="pb-1.5 text-xs text-gray-500">
              A call at or above the pass mark shows green.
            </p>
          </div>

          <label className="block text-sm">
            <span className="text-gray-500">
              About this process{" "}
              <span className="text-xs text-gray-400">
                (the AI reads this next to the items: what the calls are, the terms your team
                uses, any rule special to this process)
              </span>
            </span>
            <textarea
              rows={3}
              className={`${field} mt-1 w-full resize-y text-sm leading-relaxed`}
              value={draft.process_brief}
              maxLength={6000}
              onChange={(e) => setDraft({ ...draft, process_brief: e.target.value })}
              placeholder="e.g. Inbound support calls for a broadband provider. A good call fixes the fault or books an engineer. Agents must verify the account holder before discussing the account."
            />
          </label>

          <CallTypesEditor
            callTypes={draft.call_types}
            onChange={(call_types) => setDraft({ ...draft, call_types })}
            defaults={defaultTypes}
            disabled={!caps.canManage}
          />

          {/* totals */}
          <div className={`${CARD} flex flex-wrap items-center gap-x-5 gap-y-1 px-4 py-2.5 text-sm`}>
            <span>
              <b className="text-ink">{totals.count}</b> <span className="text-gray-500">items</span>
            </span>
            <span>
              <b className="text-ink">{fmtPts(totals.total)}</b> <span className="text-gray-500">points in total</span>
            </span>
            <span>
              <b className="text-ink">{fmtPts(totals.fromCall)}</b>{" "}
              <span className="text-gray-500">points scored from the call</span>
            </span>
            {totals.monitor > 0 && (
              <span>
                <b className="text-ink">{totals.monitor}</b>{" "}
                <span className="text-gray-500">monitor only</span>
              </span>
            )}
            <span>
              <b className="text-rose-700">{totals.hrd}</b> <span className="text-gray-500">HRD</span>
            </span>
            <span>
              <b className="text-ink">{totals.subjective}</b> <span className="text-gray-500">subjective</span>
            </span>
            <span className="text-xs text-gray-400">
              Points need not add up to 100. The score is always a % of the points that applied.
            </span>
          </div>

          {/* items */}
          <div className="flex items-center justify-between">
            <h3 className={SECTION_TITLE}>Items</h3>
            <button
              onClick={() =>
                setOpenGuidance(allGuidanceOpen ? new Set() : new Set(draft.items.map((_, i) => i)))
              }
              className="text-xs font-medium text-[#c0567f] hover:underline"
            >
              {allGuidanceOpen ? "Hide all AI guidance" : "Show all AI guidance"}
            </button>
          </div>
          <div className="space-y-2">
            {draft.items.map((it, idx) => {
              const guidanceOpen = openGuidance.has(idx);
              return (
                <div
                  key={idx}
                  className={`rounded-xl border bg-white p-3 shadow-sm ${
                    it.auditable ? "border-gray-200" : "border-dashed border-gray-300 bg-gray-50/60"
                  }`}
                >
                  <div className="flex items-start gap-2">
                    <div className="flex flex-col items-center pt-1 text-gray-400">
                      <button onClick={() => move(idx, -1)} disabled={idx === 0} className="text-xs hover:text-ink disabled:opacity-30" aria-label="Move up">
                        ▲
                      </button>
                      <span className="text-[0.7rem] tabular-nums">{idx + 1}</span>
                      <button onClick={() => move(idx, 1)} disabled={idx === draft.items.length - 1} className="text-xs hover:text-ink disabled:opacity-30" aria-label="Move down">
                        ▼
                      </button>
                    </div>
                    <div className="min-w-0 flex-1 space-y-2">
                      <div className="flex items-start gap-2">
                        <textarea
                          rows={1}
                          className={`${field} min-h-[2.25rem] flex-1 resize-y`}
                          value={it.text}
                          onChange={(e) => update(idx, { text: e.target.value })}
                          placeholder="What is being checked? e.g. Did the agent state the Mini-Miranda?"
                        />
                        <label className="flex shrink-0 items-center gap-1 text-xs text-gray-500" title="Points this item is worth">
                          <input
                            type="number"
                            min={0}
                            step="0.5"
                            className={`${field} w-16 text-right`}
                            value={it.weight}
                            onChange={(e) => update(idx, { weight: Number(e.target.value) })}
                          />
                          pts
                        </label>
                        <button
                          onClick={() => setDraft({ ...draft, items: draft.items.filter((_, i) => i !== idx) })}
                          className="mt-0.5 rounded-md p-1.5 text-gray-400 hover:bg-red-50 hover:text-red-600"
                          title="Remove this item"
                        >
                          <IconTrash />
                        </button>
                      </div>
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        <select
                          aria-label="Severity"
                          className="rounded-md border border-gray-300 bg-white px-1.5 py-1"
                          value={it.severity}
                          onChange={(e) => update(idx, { severity: e.target.value as Severity })}
                        >
                          {SEVERITIES.map((s) => (
                            <option key={s.value} value={s.value}>
                              {s.label}
                            </option>
                          ))}
                        </select>
                        <select
                          aria-label="How it is scored"
                          className="rounded-md border border-gray-300 bg-white px-1.5 py-1 disabled:opacity-50"
                          value={it.scoring}
                          disabled={!it.auditable}
                          onChange={(e) => update(idx, { scoring: e.target.value as ScoringType })}
                        >
                          {SCORINGS.map((s) => (
                            <option key={s.value} value={s.value}>
                              {s.label}
                            </option>
                          ))}
                        </select>
                        <label
                          className="flex items-center gap-1.5 rounded-md border border-gray-300 bg-white px-2 py-1"
                          title="Untick for things that cannot be heard on a call (CRM notes, dispositions). They are shown as Non-auditable and never affect the score."
                        >
                          <input
                            type="checkbox"
                            checked={it.auditable}
                            onChange={(e) => update(idx, { auditable: e.target.checked })}
                          />
                          Can be judged from the call
                        </label>
                        <label
                          className={`flex items-center gap-1.5 rounded-md border border-gray-300 bg-white px-2 py-1 ${
                            it.auditable ? "" : "opacity-50"
                          }`}
                          title="Untick to monitor this item without scoring it: the AI still judges it and you see the result in the audit and in Insights, but it never changes the score or the HRD count."
                        >
                          <input
                            type="checkbox"
                            checked={it.auditable && it.scored !== false}
                            disabled={!it.auditable}
                            onChange={(e) => update(idx, { scored: e.target.checked })}
                          />
                          Counts in the score
                        </label>
                        <button
                          onClick={() => toggleGuidance(idx)}
                          className="font-medium text-[#c0567f] hover:underline"
                        >
                          {guidanceOpen ? "Hide AI guidance" : (it.guidance ?? "").trim() ? "AI guidance" : "+ Add AI guidance"}
                        </button>
                        {!it.auditable && (
                          <span className="italic text-gray-500">
                            Not scored: shown as “Non-auditable” for a human to check.
                          </span>
                        )}
                        {it.auditable && it.scored === false && (
                          <span className="italic text-gray-500">
                            Monitor only: judged and shown, never counted.
                          </span>
                        )}
                      </div>
                      {guidanceOpen && (
                        <textarea
                          rows={3}
                          className={`${field} w-full resize-y text-xs leading-relaxed text-gray-700`}
                          value={it.guidance ?? ""}
                          onChange={(e) => update(idx, { guidance: e.target.value })}
                          placeholder="Tell the AI how to judge this: what counts as Yes, when it is N/A, what is acceptable wording…"
                        />
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <button
              onClick={() => setDraft({ ...draft, items: [...draft.items, blankItem()] })}
              className="rounded-lg border border-dashed border-gray-400 px-3 py-2 text-sm text-gray-600 hover:bg-gray-50"
            >
              + Add item
            </button>
            {problems.length > 0 && <span className="text-xs text-rose-600">{problems[0]}</span>}
          </div>

          <MetricsEditor
            metrics={draft.metrics}
            onChange={(metrics) => setDraft({ ...draft, metrics })}
            disabled={!caps.canManage}
          />
        </>
      )}
    </div>
  );
}
