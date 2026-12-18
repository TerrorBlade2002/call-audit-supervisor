import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  api,
  ApiError,
  NO_TRANSCRIPTION,
  type PiiMode,
  type ProcessingChoice,
  type ProcessSettings,
} from "../lib/api";

// A process's processing settings (super admin): transcription model, AI model and PII
// redaction. The only screen that names models; everywhere else stays model-neutral.
// Changes are made as a draft and saved together, so combinations that only work together
// (e.g. PII off + no transcription) can be chosen in one step.

const PII_CHOICES: { value: PiiMode; label: string; description: string }[] = [
  { value: "OFF", label: "Off", description: "Nothing is redacted." },
  {
    value: "TRANSCRIPT",
    label: "Transcript only",
    description:
      "Personal details are replaced in the transcript. The stored recording is kept as it is, " +
      "so the AI still hears names when auditing.",
  },
  {
    value: "TRANSCRIPT_AND_RECORDING",
    label: "Transcript + recording",
    description:
      "Also replaces the stored recording with a beeped copy once the audit has finished.",
  },
];

type Draft = Pick<ProcessSettings, "transcription_model" | "ai_model" | "pii_mode">;

const detailOf = (e: unknown, fallback: string) => {
  if (e instanceof ApiError) {
    if (e.status === 403) return "Only an admin can change process settings.";
    try {
      return String(JSON.parse(e.message).detail ?? fallback);
    } catch {
      return `${fallback} (${e.status})`;
    }
  }
  return fallback;
};

export function ProcessSettingsPage({
  portfolioId,
  onClose,
}: {
  portfolioId: string;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const { data, isLoading, error } = useQuery({
    queryKey: ["process-settings", portfolioId],
    queryFn: () => api.getProcessSettings(portfolioId),
    retry: false,
  });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saved, setSaved] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (data)
      setDraft({
        transcription_model: data.transcription_model,
        ai_model: data.ai_model,
        pii_mode: data.pii_mode,
      });
  }, [data]);

  const save = useMutation({
    mutationFn: (body: Draft) => api.updatePortfolioSettings(portfolioId, body),
    onSuccess: (next) => {
      qc.setQueryData(["process-settings", portfolioId], next);
      qc.invalidateQueries({ queryKey: ["portfolios"] });
      setSaveError(null);
      setSaved(true);
    },
    onError: (e) => setSaveError(detailOf(e, "Couldn't save the settings.")),
  });

  const back = (
    <button onClick={onClose} className="mb-4 text-sm text-[#c0567f] hover:underline">
      ← Back
    </button>
  );

  if (isLoading || (!error && !draft))
    return (
      <div className="mx-auto max-w-3xl p-6">
        {back}
        <p className="text-sm text-gray-500">Loading settings…</p>
      </div>
    );
  if (error || !data || !draft)
    return (
      <div className="mx-auto max-w-3xl p-6">
        {back}
        <p className="text-sm text-rose-700">{detailOf(error, "Couldn't load the settings.")}</p>
      </div>
    );

  const dirty =
    draft.transcription_model !== data.transcription_model ||
    draft.ai_model !== data.ai_model ||
    draft.pii_mode !== data.pii_mode;
  const noTranscript = draft.transcription_model === NO_TRANSCRIPTION;
  const redacting = draft.pii_mode !== "OFF";
  const change = (next: Partial<Draft>) => {
    setDraft({ ...draft, ...next });
    setSaved(false);
    setSaveError(null);
  };

  return (
    <div className="mx-auto max-w-3xl p-6 pb-28">
      {back}
      <h2 className="text-lg font-semibold text-ink">Process settings</h2>
      <p className="mb-5 text-sm text-gray-500">
        <span className="font-medium text-gray-700">{data.name}</span> · Changes apply to calls
        processed after you save. Calls already processed keep their results.
      </p>

      <Section
        title="Transcription"
        hint="How each recording is turned into a transcript before the audit."
      >
        {data.choices.transcription.map((c) => (
          <Option
            key={c.value}
            name="transcription"
            choice={c}
            checked={draft.transcription_model === c.value}
            onSelect={() => change({ transcription_model: c.value })}
            disabledReason={
              c.value === NO_TRANSCRIPTION && redacting
                ? "Turn PII redaction off first: redaction is done by the transcription service."
                : undefined
            }
          />
        ))}
      </Section>

      <Section
        title="AI model"
        hint="Used for every AI step: audits, reports, Ask AI and knowledge-base checks."
      >
        {data.choices.ai_models.map((c) => (
          <Option
            key={c.value}
            name="ai-model"
            choice={c}
            checked={draft.ai_model === c.value}
            onSelect={() => change({ ai_model: c.value })}
          />
        ))}
      </Section>

      <Section title="PII redaction" hint="Applies to the transcript and, if chosen, the recording.">
        {PII_CHOICES.map((c) => (
          <Option
            key={c.value}
            name="pii"
            choice={{ ...c, default: c.value === "OFF" }}
            checked={draft.pii_mode === c.value}
            onSelect={() => change({ pii_mode: c.value })}
            disabledReason={
              c.value !== "OFF" && noTranscript
                ? "Needs a transcription model: redaction is done by the transcription service."
                : undefined
            }
          />
        ))}
      </Section>

      {/* Sticky save bar: visible while scrolling, so a change is never left unsaved unseen. */}
      <div className="sticky bottom-4 mt-6 flex flex-wrap items-center justify-end gap-3 rounded-xl border border-gray-200 bg-white/90 px-4 py-3 shadow-sm backdrop-blur">
        <span className="mr-auto text-sm">
          {saveError ? (
            <span className="text-rose-700">{saveError}</span>
          ) : saved && !dirty ? (
            <span className="text-emerald-700">Saved. New calls will use these settings.</span>
          ) : dirty ? (
            <span className="text-amber-700">Unsaved changes</span>
          ) : (
            <span className="text-gray-400">No changes</span>
          )}
        </span>
        <button
          disabled={!dirty || save.isPending}
          onClick={() =>
            change({
              transcription_model: data.transcription_model,
              ai_model: data.ai_model,
              pii_mode: data.pii_mode,
            })
          }
          className="rounded-lg border border-gray-300 px-3 py-1.5 text-sm text-gray-700 disabled:opacity-40"
        >
          Discard
        </button>
        <button
          disabled={!dirty || save.isPending}
          onClick={() => save.mutate(draft)}
          className="rounded-lg bg-[#c0567f] px-4 py-1.5 text-sm font-semibold text-white shadow-sm disabled:opacity-40"
        >
          {save.isPending ? "Saving…" : "Save changes"}
        </button>
      </div>
    </div>
  );
}

function Section({
  title,
  hint,
  children,
}: {
  title: string;
  hint: string;
  children: React.ReactNode;
}) {
  return (
    <fieldset className="mb-5 rounded-xl border border-gray-200 bg-white/70 p-4">
      <legend className="sr-only">{title}</legend>
      <h3 className="text-sm font-semibold text-ink">{title}</h3>
      <p className="mb-3 text-xs text-gray-500">{hint}</p>
      <div className="grid gap-2">{children}</div>
    </fieldset>
  );
}

function Option({
  name,
  choice,
  checked,
  onSelect,
  disabledReason,
}: {
  name: string;
  choice: Pick<ProcessingChoice, "label" | "description" | "default">;
  checked: boolean;
  onSelect: () => void;
  disabledReason?: string;
}) {
  const disabled = !!disabledReason && !checked;
  return (
    <label
      className={`flex gap-3 rounded-lg border px-3 py-2.5 transition ${
        checked
          ? "border-[#c0567f] bg-[#fdf2f5]"
          : disabled
            ? "cursor-not-allowed border-gray-200 bg-gray-50/60 opacity-60"
            : "cursor-pointer border-gray-200 bg-white hover:border-[#dd9aa6]"
      }`}
    >
      <input
        type="radio"
        name={name}
        checked={checked}
        disabled={disabled}
        onChange={onSelect}
        className="mt-1 accent-[#c0567f]"
      />
      <span className="min-w-0">
        <span className="flex items-center gap-2 text-sm font-medium text-ink">
          {choice.label}
          {choice.default && (
            <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[0.65rem] font-medium text-gray-500">
              Default
            </span>
          )}
        </span>
        <span className="block text-xs text-gray-500">{choice.description}</span>
        {disabled && disabledReason && (
          <span className="mt-0.5 block text-xs text-amber-700">{disabledReason}</span>
        )}
      </span>
    </label>
  );
}
