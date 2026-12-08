// Shared building blocks for the QA scorecard screens (short audit, dashboard, insights,
// builder). One place decides what "good / partly / bad / not counted" look like, so a colour
// means the same thing on every screen.
import type { AuditFilters, AuditOutcome, Severity } from "../../lib/api";

export type Tone = "good" | "warn" | "bad" | "muted";

export const TONE_PILL: Record<Tone, string> = {
  good: "bg-emerald-100 text-emerald-800 ring-1 ring-inset ring-emerald-600/20",
  warn: "bg-amber-100 text-amber-800 ring-1 ring-inset ring-amber-600/20",
  bad: "bg-rose-100 text-rose-800 ring-1 ring-inset ring-rose-600/20",
  muted: "bg-slate-100 text-slate-600 ring-1 ring-inset ring-slate-500/15",
};
export const TONE_TEXT: Record<Tone, string> = {
  good: "text-emerald-700",
  warn: "text-amber-700",
  bad: "text-rose-700",
  muted: "text-slate-500",
};
const TONE_STROKE: Record<Tone, string> = {
  good: "#059669",
  warn: "#d97706",
  bad: "#e11d48",
  muted: "#94a3b8",
};

/** Green at or above the pass mark, red below it, grey when the call could not be scored. */
export function scoreTone(score: number | null, threshold: number): Tone {
  if (score == null) return "muted";
  return score >= threshold ? "good" : "bad";
}

export const fmtPct = (v: number | null | undefined, digits = 0): string =>
  v == null ? "–" : `${v.toFixed(digits).replace(/\.0+$/, "")}%`;

export const fmtPts = (v: number): string => String(Math.round(v * 100) / 100);

export function fmtDateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function fmtDuration(sec: number | null): string | null {
  if (sec == null) return null;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function fmtOffset(sec: number | null): string | null {
  if (sec == null || sec < 0) return null;
  return fmtDuration(sec);
}

export function Pill({
  tone,
  children,
  className = "",
  title,
}: {
  tone: Tone;
  children: React.ReactNode;
  className?: string;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-semibold ${TONE_PILL[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

const OUTCOME: Record<AuditOutcome, { label: string; tone: Tone; hint: string }> = {
  YES: { label: "Yes", tone: "good", hint: "Met — full marks" },
  NO: { label: "No", tone: "bad", hint: "Missed — no marks" },
  PARTIAL: { label: "Partial", tone: "warn", hint: "Partly met — half marks" },
  NA: { label: "N/A", tone: "muted", hint: "Did not apply on this call — not counted" },
  NON_AUDITABLE: {
    label: "Non-auditable",
    tone: "muted",
    hint: "Cannot be judged from a recording — not counted",
  },
};

export function OutcomePill({ outcome }: { outcome: AuditOutcome }) {
  const o = OUTCOME[outcome] ?? OUTCOME.NA;
  return (
    <Pill tone={o.tone} title={o.hint}>
      {o.label}
    </Pill>
  );
}

const SEVERITY: Record<Severity, { cls: string; title: string }> = {
  HRD: { cls: "border-rose-300 bg-rose-50 text-rose-700", title: "High-risk defect" },
  MRD: { cls: "border-amber-300 bg-amber-50 text-amber-700", title: "Medium-risk defect" },
  LRD: { cls: "border-slate-300 bg-slate-50 text-slate-600", title: "Low-risk defect" },
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  const s = SEVERITY[severity] ?? SEVERITY.LRD;
  return (
    <span
      title={s.title}
      className={`inline-block rounded border px-1.5 py-px text-[0.65rem] font-bold tracking-wide ${s.cls}`}
    >
      {severity}
    </span>
  );
}

const HANDLING: Record<string, { label: string; tone: Tone }> = {
  WELL: { label: "Handled well", tone: "good" },
  PARTIAL: { label: "Partly handled", tone: "warn" },
  FAILED: { label: "Not handled", tone: "bad" },
};

export function HandlingPill({ handling }: { handling: string }) {
  const h = HANDLING[(handling || "").toUpperCase()] ?? HANDLING.FAILED;
  return <Pill tone={h.tone}>{h.label}</Pill>;
}

/** The unified score as a ring: the one number a supervisor reads first. */
export function ScoreRing({
  score,
  threshold,
  size = 112,
  onClick,
}: {
  score: number | null;
  threshold: number;
  size?: number;
  onClick?: () => void;
}) {
  const tone = scoreTone(score, threshold);
  const stroke = 9;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const filled = score == null ? 0 : Math.max(0, Math.min(100, score)) / 100;
  const body = (
    <span className="relative inline-flex items-center justify-center" style={{ width: size, height: size }}>
      <svg width={size} height={size} className="-rotate-90" aria-hidden>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="#e5e7eb" strokeWidth={stroke} />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke={TONE_STROKE[tone]}
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={`${c * filled} ${c}`}
        />
      </svg>
      <span className="absolute flex flex-col items-center leading-none">
        <span className={`text-[1.7rem] font-bold tabular-nums ${TONE_TEXT[tone]}`}>
          {score == null ? "–" : Math.round(score)}
          {score != null && <span className="text-base font-semibold">%</span>}
        </span>
        <span className="mt-1 text-[0.62rem] font-semibold uppercase tracking-wider text-gray-400">
          {score == null ? "not scored" : "QA score"}
        </span>
      </span>
    </span>
  );
  if (!onClick) return body;
  return (
    <button
      onClick={onClick}
      title="See the scorecard behind this score"
      className="rounded-full outline-none transition hover:scale-[1.03] focus-visible:ring-2 focus-visible:ring-[#c0567f]"
    >
      {body}
    </button>
  );
}

/** Compact score for table rows: coloured number + a thin bar against the pass mark. */
export function ScoreCell({ score, threshold }: { score: number | null; threshold: number }) {
  const tone = scoreTone(score, threshold);
  if (score == null)
    return (
      <span className="text-xs text-gray-400" title="Nothing on the scorecard applied to this call">
        Not scored
      </span>
    );
  return (
    <span className="inline-flex items-center gap-2">
      <span className={`w-10 text-right text-sm font-bold tabular-nums ${TONE_TEXT[tone]}`}>
        {Math.round(score)}%
      </span>
      <span className="relative h-1.5 w-16 overflow-hidden rounded-full bg-gray-200">
        <span
          className="absolute inset-y-0 left-0 rounded-full"
          style={{ width: `${Math.max(3, Math.min(100, score))}%`, background: TONE_STROKE[tone] }}
        />
      </span>
    </span>
  );
}

/** "1/6" HRD chip: red the moment one high-risk item failed, green when all were clear. */
// Call types take their colour from their position in the process's list, so the same
// type looks the same on every screen. The defaults read naturally: right party green,
// third party amber, wrong number red.
const CALL_TYPE_PILL = [
  "bg-emerald-50 text-emerald-800 ring-emerald-600/25",
  "bg-amber-50 text-amber-800 ring-amber-600/25",
  "bg-rose-50 text-rose-800 ring-rose-600/25",
  "bg-sky-50 text-sky-800 ring-sky-600/25",
  "bg-violet-50 text-violet-800 ring-violet-600/25",
  "bg-teal-50 text-teal-800 ring-teal-600/25",
  "bg-orange-50 text-orange-800 ring-orange-600/25",
  "bg-indigo-50 text-indigo-800 ring-indigo-600/25",
];
const CALL_TYPE_BAR = [
  "bg-emerald-500",
  "bg-amber-400",
  "bg-rose-500",
  "bg-sky-500",
  "bg-violet-500",
  "bg-teal-500",
  "bg-orange-400",
  "bg-indigo-500",
];
export const NOT_CLASSIFIED_LABEL = "Not classified";

/** Colour slot of a call type: its position in `order`; -1 = not classified. */
export function callTypeSlot(name: string | null, order: (string | null)[]): number {
  if (name == null) return -1;
  const i = order.indexOf(name);
  return i < 0 ? order.length : i;
}

export function callTypeBar(slot: number): string {
  return slot < 0 ? "bg-slate-300" : CALL_TYPE_BAR[slot % CALL_TYPE_BAR.length];
}

export function CallTypePill({
  name,
  slot,
  title,
}: {
  name: string | null;
  slot: number;
  title?: string;
}) {
  const cls =
    slot < 0
      ? "bg-slate-50 text-slate-500 ring-slate-400/25"
      : CALL_TYPE_PILL[slot % CALL_TYPE_PILL.length];
  return (
    <span
      title={title}
      className={`inline-flex whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${cls}`}
    >
      {name ?? NOT_CLASSIFIED_LABEL}
    </span>
  );
}

export function HrdChip({
  failed,
  total,
  onClick,
  long = false,
}: {
  failed: number;
  total: number;
  onClick?: () => void;
  long?: boolean;
}) {
  if (total === 0)
    return (
      <Pill tone="muted" title="No high-risk item applied on this call">
        {long ? "HRD · none applied" : "–"}
      </Pill>
    );
  const tone: Tone = failed > 0 ? "bad" : "good";
  const text = long
    ? failed > 0
      ? `HRD failed ${failed} of ${total}`
      : `HRD clear · 0 of ${total} failed`
    : `${failed}/${total}`;
  const title = `${failed} of ${total} high-risk (HRD) item(s) failed`;
  if (!onClick) return <Pill tone={tone} title={title}>{text}</Pill>;
  return (
    <button onClick={onClick} title={`${title} — show them`} className="rounded-full transition hover:brightness-95">
      <Pill tone={tone}>{text}</Pill>
    </button>
  );
}

// ---- the date-range control shared by the dashboard and insights ----
export const DAY_PRESETS: { label: string; days: number | null }[] = [
  { label: "7 days", days: 7 },
  { label: "15 days", days: 15 },
  { label: "30 days", days: 30 },
  { label: "60 days", days: 60 },
  { label: "All time", days: null },
];

export interface RangeState {
  mode: "preset" | "custom";
  days: number | null; // preset: null = all time
  from: string; // custom: YYYY-MM-DD
  to: string;
}

export const DEFAULT_RANGE: RangeState = { mode: "preset", days: 30, from: "", to: "" };

export function rangeToFilter(r: RangeState): Pick<AuditFilters, "days" | "dateFrom" | "dateTo"> {
  if (r.mode === "custom") return { days: null, dateFrom: r.from || null, dateTo: r.to || null };
  return { days: r.days, dateFrom: null, dateTo: null };
}

export function rangeLabel(r: RangeState): string {
  if (r.mode === "custom") {
    if (r.from && r.to) return `${r.from} to ${r.to}`;
    if (r.from) return `since ${r.from}`;
    if (r.to) return `up to ${r.to}`;
    return "all time";
  }
  return r.days == null ? "all time" : `last ${r.days} days`;
}

export function RangePicker({ value, onChange }: { value: RangeState; onChange: (v: RangeState) => void }) {
  const seg = (active: boolean) =>
    `px-2.5 py-1 text-xs font-medium transition ${
      active ? "bg-[#8c3a55] text-white" : "text-gray-600 hover:bg-gray-100"
    }`;
  return (
    <div className="flex flex-wrap items-center gap-2">
      <div className="inline-flex overflow-hidden rounded-lg border border-gray-300 bg-white">
        {DAY_PRESETS.map((p) => (
          <button
            key={p.label}
            onClick={() => onChange({ ...value, mode: "preset", days: p.days })}
            className={seg(value.mode === "preset" && value.days === p.days)}
          >
            {p.label}
          </button>
        ))}
        <button
          onClick={() => onChange({ ...value, mode: "custom" })}
          className={seg(value.mode === "custom")}
        >
          Custom
        </button>
      </div>
      {value.mode === "custom" && (
        <span className="inline-flex items-center gap-1.5 text-xs text-gray-500">
          <input
            type="date"
            aria-label="From date"
            value={value.from}
            max={value.to || undefined}
            onChange={(e) => onChange({ ...value, from: e.target.value })}
            className="rounded-lg border border-gray-300 bg-white px-2 py-1 text-xs text-ink"
          />
          to
          <input
            type="date"
            aria-label="To date"
            value={value.to}
            min={value.from || undefined}
            onChange={(e) => onChange({ ...value, to: e.target.value })}
            className="rounded-lg border border-gray-300 bg-white px-2 py-1 text-xs text-ink"
          />
        </span>
      )}
    </div>
  );
}

export const CARD = "rounded-xl border border-gray-200/80 bg-white/80 shadow-sm";
export const SECTION_TITLE = "text-xs font-semibold uppercase tracking-wider text-gray-500";

export function Empty({ children }: { children: React.ReactNode }) {
  return <p className="px-4 py-6 text-center text-sm text-gray-400">{children}</p>;
}
