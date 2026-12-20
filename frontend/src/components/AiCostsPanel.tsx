import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type AiCosts } from "../lib/api";

// Admin: what the AI costs. Built from one stored row per billed request (transcription or
// Gemini), priced when it ran. Model names are fine here: this page is admin-only.

const usd = (v: number | null | undefined, digits = 4) =>
  v == null ? "—" : `$${v.toFixed(v !== 0 && Math.abs(v) < 0.01 ? Math.max(digits, 4) : 2)}`;
const pct = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(0)}%`);
const num = (v: number) => v.toLocaleString();
const mins = (v: number | null | undefined) =>
  v == null ? "—" : v < 10 ? `${v.toFixed(1)} min` : `${Math.round(v).toLocaleString()} min`;

const STEP_LABELS: Record<string, string> = {
  transcription: "Transcription",
  quick_audit: "QA audit",
  merged: "Feedback + checklist (merged)",
  checklist: "Checklist",
  feedback: "Feedback",
  ideal: "Ideal conversation",
  ask_ai: "Ask AI",
  kb_check: "Knowledge-base check",
};

const RANGES = [
  { days: 7, label: "7 days" },
  { days: 30, label: "30 days" },
  { days: 90, label: "90 days" },
  { days: 0, label: "All time" },
];

function Tile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-xl border border-gray-200 bg-white/80 px-4 py-3" title={hint}>
      <div className="text-xs font-medium text-gray-500">{label}</div>
      <div className="mt-1 text-xl font-semibold tabular-nums text-ink">{value}</div>
      {hint && <div className="mt-0.5 text-[0.7rem] leading-snug text-gray-400">{hint}</div>}
    </div>
  );
}

export function AiCostsPanel({ onClose }: { onClose: () => void }) {
  const [days, setDays] = useState(30);
  const { data, isLoading, isError } = useQuery({
    queryKey: ["ai-costs", days],
    queryFn: () => api.getAiCosts(days),
    refetchInterval: 15000,
  });

  return (
    <div className="mx-auto max-w-6xl p-6">
      <button onClick={onClose} className="mb-4 text-sm text-[#c0567f] hover:underline">
        ← Back
      </button>
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-ink">AI costs</h2>
          <p className="text-xs text-gray-500">
            Transcription and AI cost of every request, priced when it ran
            {data ? ` (list prices checked ${data.prices_checked})` : ""}. Estimates from list
            prices; the provider's bill is the final word.
          </p>
        </div>
        <div className="flex gap-1 rounded-lg border border-gray-200 bg-white/70 p-0.5 text-sm">
          {RANGES.map((r) => (
            <button
              key={r.days}
              onClick={() => setDays(r.days)}
              className={`rounded-md px-2.5 py-1 ${
                days === r.days ? "bg-[#dd9aa6]/25 font-medium text-ink" : "text-gray-600 hover:bg-gray-50"
              }`}
            >
              {r.label}
            </button>
          ))}
        </div>
      </div>

      {isLoading && <p className="text-sm text-gray-400">Loading…</p>}
      {isError && <p className="text-sm text-rose-600">Couldn't load AI costs.</p>}
      {data && <Body data={data} />}
    </div>
  );
}

function Body({ data }: { data: AiCosts }) {
  const t = data.totals;
  if (t.requests === 0)
    return (
      <p className="rounded-xl border border-gray-200 bg-white/70 p-6 text-sm text-gray-500">
        No AI requests recorded in this period. Costs are recorded for calls processed from now on.
      </p>
    );
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Tile label="Avg cost per call" value={usd(t.cost_per_call)}
          hint={`Transcription ${usd(t.transcription_per_call)} + AI ${usd(t.ai_per_call)}`} />
        <Tile label="Cost per audio minute" value={usd(t.cost_per_minute)}
          hint={`${mins(t.audio_minutes)} of call audio`} />
        <Tile label="Total spent" value={usd(t.cost, 2)}
          hint={`${num(t.calls)} calls${t.other_cost ? ` + ${usd(t.other_cost)} Ask AI / KB checks` : ""}`} />
        <Tile label="Saved by caching" value={usd(t.saved)}
          hint={t.saved_pct != null ? `${pct(t.saved_pct)} less than without caching` : undefined} />
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Tile label="Cache hit rate" value={pct(t.cache_hit_pct)}
          hint="Share of AI input tokens served from cache" />
        <Tile label="Cached tokens" value={num(t.cached_tokens)} hint={`of ${num(t.input_tokens)} input tokens`} />
        <Tile label="Output + thinking tokens" value={num(t.output_tokens + t.thinking_tokens)}
          hint={`${num(t.thinking_tokens)} of them thinking`} />
        <Tile label="Requests" value={num(t.requests)} hint="AI and transcription requests billed" />
      </div>

      <section className="rounded-xl border border-gray-200 bg-white/80">
        <h3 className="border-b border-gray-100 px-4 py-2 text-sm font-semibold text-ink">By process</h3>
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-gray-500">
            <tr>
              <th className="px-4 py-1.5 font-medium">Process</th>
              <th className="px-2 py-1.5 text-right font-medium">Calls</th>
              <th className="px-2 py-1.5 text-right font-medium">Audio</th>
              <th className="px-2 py-1.5 text-right font-medium">Per call</th>
              <th className="px-2 py-1.5 text-right font-medium">Per minute</th>
              <th className="px-2 py-1.5 text-right font-medium">Cache hit</th>
              <th className="px-2 py-1.5 text-right font-medium">Saved</th>
              <th className="px-4 py-1.5 text-right font-medium">Total</th>
            </tr>
          </thead>
          <tbody>
            {data.by_process.map((p) => (
              <tr key={p.portfolio_id ?? "none"} className="border-t border-gray-100">
                <td className="px-4 py-1.5">{p.name ?? <span className="text-gray-400">Deleted process</span>}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">{num(p.calls)}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">{mins(p.audio_minutes)}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">{usd(p.cost_per_call)}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">{usd(p.cost_per_minute)}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">{pct(p.cache_hit_pct)}</td>
                <td className="px-2 py-1.5 text-right tabular-nums">{usd(p.saved)}</td>
                <td className="px-4 py-1.5 text-right font-medium tabular-nums">{usd(p.cost, 2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <div className="grid gap-5 md:grid-cols-2">
        <section className="rounded-xl border border-gray-200 bg-white/80">
          <h3 className="border-b border-gray-100 px-4 py-2 text-sm font-semibold text-ink">By step</h3>
          <table className="w-full text-sm">
            <tbody>
              {data.by_step.map((s) => (
                <tr key={`${s.provider}-${s.step}`} className="border-t border-gray-100 first:border-0">
                  <td className="px-4 py-1.5">{STEP_LABELS[s.step] ?? s.step}</td>
                  <td className="px-2 py-1.5 text-right text-xs text-gray-500 tabular-nums">
                    {num(s.requests)} req
                  </td>
                  <td className="px-4 py-1.5 text-right font-medium tabular-nums">{usd(s.cost)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
        <section className="rounded-xl border border-gray-200 bg-white/80">
          <h3 className="border-b border-gray-100 px-4 py-2 text-sm font-semibold text-ink">By model</h3>
          <table className="w-full text-sm">
            <tbody>
              {data.by_model.map((m) => (
                <tr key={`${m.model}-${m.thinking_level}`} className="border-t border-gray-100 first:border-0">
                  <td className="px-4 py-1.5">
                    {m.model}
                    {m.thinking_level && (
                      <span className="ml-1.5 text-xs text-gray-400">{m.thinking_level.toLowerCase()}</span>
                    )}
                  </td>
                  <td className="px-2 py-1.5 text-right text-xs text-gray-500 tabular-nums">
                    {num(m.requests)} req
                  </td>
                  <td className="px-4 py-1.5 text-right font-medium tabular-nums">{usd(m.cost)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </div>

      <section className="rounded-xl border border-gray-200 bg-white/80">
        <h3 className="border-b border-gray-100 px-4 py-2 text-sm font-semibold text-ink">Recent calls</h3>
        <div className="max-h-[28rem] overflow-auto">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-white text-left text-xs text-gray-500">
              <tr>
                <th className="px-4 py-1.5 font-medium">Call</th>
                <th className="px-2 py-1.5 font-medium">Process</th>
                <th className="px-2 py-1.5 text-right font-medium">Audio</th>
                <th className="px-2 py-1.5 text-right font-medium">Transcription</th>
                <th className="px-2 py-1.5 text-right font-medium">AI</th>
                <th className="px-2 py-1.5 text-right font-medium">Cache hit</th>
                <th className="px-4 py-1.5 text-right font-medium">Total</th>
              </tr>
            </thead>
            <tbody>
              {data.recent_calls.map((c) => (
                <tr key={c.call_id} className="border-t border-gray-100">
                  <td className="max-w-[16rem] truncate px-4 py-1.5" title={c.filename ?? c.call_id}>
                    {c.filename ?? <span className="font-mono text-xs">{c.call_id.slice(0, 8)}</span>}
                    <div className="text-[0.7rem] text-gray-400">
                      {[c.ai_model, c.thinking_level?.toLowerCase(), c.transcription_model].filter(Boolean).join(" · ")}
                    </div>
                  </td>
                  <td className="px-2 py-1.5 text-gray-600">{c.process ?? "—"}</td>
                  <td className="px-2 py-1.5 text-right tabular-nums">{mins(c.audio_minutes)}</td>
                  <td className="px-2 py-1.5 text-right tabular-nums">{usd(c.transcription_cost)}</td>
                  <td className="px-2 py-1.5 text-right tabular-nums">{usd(c.ai_cost)}</td>
                  <td className="px-2 py-1.5 text-right tabular-nums">{pct(c.cache_hit_pct)}</td>
                  <td className="px-4 py-1.5 text-right font-medium tabular-nums">{usd(c.cost)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
