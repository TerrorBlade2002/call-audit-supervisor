import type { MetricModel } from "../../lib/api";
import { IconTrash } from "../ui";
import { CARD, SECTION_TITLE } from "./shared";

export const blankMetric = (): MetricModel => ({ text: "", guidance: "", reasons: [] });

/**
 * The tracked metrics of a scorecard: outcomes the AI records on every call (did it happen:
 * yes / no / did not apply) with the reason when it did not. They are never scored. What a
 * metric means, when it applies and which reasons the AI may choose from are all set here, so
 * a new process gets its own metrics without a code change.
 */
export function MetricsEditor({
  metrics,
  onChange,
  disabled = false,
}: {
  metrics: MetricModel[];
  onChange: (next: MetricModel[]) => void;
  disabled?: boolean;
}) {
  const update = (idx: number, patch: Partial<MetricModel>) =>
    onChange(metrics.map((m, i) => (i === idx ? { ...m, ...patch } : m)));
  const field = "rounded-lg border border-gray-300 bg-white px-2 py-1.5 text-sm text-ink";
  const label = "text-xs font-medium text-gray-500";

  return (
    <section className={`${CARD} p-4`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className={SECTION_TITLE}>
            Tracked metrics{" "}
            <span className="ml-1 rounded border border-slate-300 px-1.5 py-px text-[0.6rem] font-semibold normal-case tracking-normal text-slate-500">
              never scored
            </span>
          </h3>
          <p className="mt-1 max-w-3xl text-xs text-gray-500">
            Outcomes the AI records on every call, with the reason when one is missed. They never
            change a score, an HRD count or pass / fail. Managers see each metric's rate and what
            is driving it in Insights; agents do not see them.
          </p>
        </div>
      </div>

      <div className="mt-3 space-y-3">
        {metrics.map((m, idx) => (
          <div key={idx} className="rounded-lg border border-gray-200 bg-white p-3">
            <div className="flex items-end gap-2">
              <label className="min-w-0 flex-1">
                <span className={label}>Metric</span>
                <input
                  className={`${field} mt-1 w-full font-medium`}
                  value={m.text}
                  disabled={disabled}
                  onChange={(e) => update(idx, { text: e.target.value })}
                  placeholder="e.g. Right party reached"
                />
              </label>
              <button
                onClick={() => onChange(metrics.filter((_, i) => i !== idx))}
                disabled={disabled}
                title="Remove this metric"
                aria-label="Remove this metric"
                className="rounded-lg border border-gray-300 bg-white p-2 text-gray-500 hover:bg-gray-50 hover:text-rose-600 disabled:opacity-40"
              >
                <IconTrash />
              </button>
            </div>
            <div className="mt-2 grid gap-3 md:grid-cols-2">
              <label className="block">
                <span className={label}>What counts as achieved, and when it does not apply</span>
                <textarea
                  rows={6}
                  className={`${field} mt-1 w-full resize-y text-xs leading-relaxed text-gray-700`}
                  value={m.guidance ?? ""}
                  disabled={disabled}
                  onChange={(e) => update(idx, { guidance: e.target.value })}
                  placeholder="YES when…  NO when…  Does not apply when…"
                />
              </label>
              <label className="block">
                <span className={label}>
                  Reasons when it was not achieved, one per line
                </span>
                <textarea
                  rows={6}
                  className={`${field} mt-1 w-full resize-y text-xs leading-relaxed text-gray-700`}
                  value={m.reasons.join("\n")}
                  disabled={disabled}
                  onChange={(e) => update(idx, { reasons: e.target.value.split("\n") })}
                  placeholder={"Gatekeeper would not put the customer on\nWrong number"}
                />
                <span className="mt-0.5 block text-[0.7rem] text-gray-400">
                  The AI picks one of these for every miss, so they can be counted. “Other” is
                  always available.
                </span>
              </label>
            </div>
          </div>
        ))}
        {metrics.length === 0 && (
          <p className="rounded-lg border border-dashed border-gray-300 px-3 py-4 text-center text-sm text-gray-400">
            No tracked metrics. Add one to follow a rate (a conversion, a resolution) and see why
            it is missed.
          </p>
        )}
      </div>

      <button
        onClick={() => onChange([...metrics, blankMetric()])}
        disabled={disabled || metrics.length >= 12}
        className="mt-3 rounded-lg border border-dashed border-gray-400 px-3 py-2 text-sm text-gray-600 hover:bg-gray-50 disabled:opacity-40"
      >
        + Add tracked metric
      </button>
    </section>
  );
}
