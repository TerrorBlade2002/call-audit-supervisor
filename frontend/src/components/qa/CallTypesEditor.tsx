import type { CallTypeModel } from "../../lib/api";
import { IconTrash } from "../ui";
import { CARD, SECTION_TITLE } from "./shared";

/**
 * The call types of a process: how every audited call is categorised (Right party, Third
 * party, Wrong number, ...). Each has a name and a short description the AI goes by. They are
 * counted and filterable on the Dashboard. A call that fits none is shown as "Not classified".
 */
export function CallTypesEditor({
  callTypes,
  onChange,
  defaults,
  disabled = false,
}: {
  callTypes: CallTypeModel[];
  onChange: (next: CallTypeModel[]) => void;
  /** The built-in starting list, offered back when the list has been changed. */
  defaults: CallTypeModel[];
  disabled?: boolean;
}) {
  const update = (idx: number, patch: Partial<CallTypeModel>) =>
    onChange(callTypes.map((c, i) => (i === idx ? { ...c, ...patch } : c)));
  const field = "rounded-lg border border-gray-300 bg-white px-2 py-1.5 text-sm text-ink";
  const isDefault =
    JSON.stringify(callTypes.map((c) => [c.name.trim(), c.description.trim()])) ===
    JSON.stringify(defaults.map((c) => [c.name, c.description]));

  return (
    <section className={`${CARD} p-4`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className={SECTION_TITLE}>Call types</h3>
          <p className="mt-1 max-w-3xl text-xs text-gray-500">
            Every audited call is put in one of these. The Dashboard counts them and can filter by
            them. The description is what the AI goes by, so say how this process decides (for
            example, which verification steps make a right-party call). A call that fits none is
            shown as “Not classified”.
          </p>
        </div>
        {!isDefault && defaults.length > 0 && (
          <button
            onClick={() => onChange(defaults.map((c) => ({ ...c })))}
            disabled={disabled}
            className="shrink-0 text-xs font-medium text-[#c0567f] hover:underline disabled:opacity-40"
          >
            Reset to the default types
          </button>
        )}
      </div>

      <div className="mt-3 space-y-2">
        {callTypes.map((c, idx) => (
          <div key={idx} className="flex items-start gap-2">
            <input
              className={`${field} w-44 shrink-0 font-medium`}
              value={c.name}
              maxLength={60}
              disabled={disabled}
              aria-label={`Call type ${idx + 1} name`}
              onChange={(e) => update(idx, { name: e.target.value })}
              placeholder="e.g. Voicemail"
            />
            <textarea
              rows={2}
              className={`${field} min-w-0 flex-1 resize-y text-xs leading-relaxed text-gray-700`}
              value={c.description}
              maxLength={600}
              disabled={disabled}
              aria-label={`Call type ${idx + 1} description`}
              onChange={(e) => update(idx, { description: e.target.value })}
              placeholder="When is a call this type? The AI goes by this."
            />
            <button
              onClick={() => onChange(callTypes.filter((_, i) => i !== idx))}
              disabled={disabled}
              title="Remove this call type"
              aria-label={`Remove call type ${c.name || idx + 1}`}
              className="rounded-lg border border-gray-300 bg-white p-2 text-gray-500 hover:bg-gray-50 hover:text-rose-600 disabled:opacity-40"
            >
              <IconTrash />
            </button>
          </div>
        ))}
        {callTypes.length === 0 && (
          <p className="rounded-lg border border-dashed border-gray-300 px-3 py-4 text-center text-sm text-gray-400">
            No call types: calls in this process are not categorised.
          </p>
        )}
      </div>

      <button
        onClick={() => onChange([...callTypes, { name: "", description: "" }])}
        disabled={disabled || callTypes.length >= 12}
        className="mt-3 rounded-lg border border-dashed border-gray-400 px-3 py-2 text-sm text-gray-600 hover:bg-gray-50 disabled:opacity-40"
      >
        + Add call type
      </button>
    </section>
  );
}
