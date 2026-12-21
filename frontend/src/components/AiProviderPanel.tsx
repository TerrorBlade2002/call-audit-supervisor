import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, ApiError, type AiBackend, type AiProviderState } from "../lib/api";
import { Option, Section } from "./ProcessSettingsPage";

// Admin: which Google service runs the AI steps. Provider names are fine here: admin-only.
// The keys live on the server (Railway variables); this page only chooses among the services
// that have one, and the server checks the service answers before it switches.

const NAMES: Record<AiBackend, string> = {
  developer: "Gemini API",
  vertex: "Vertex AI",
};

const LOCATION_CHOICES: Record<string, { label: string; description: string }> = {
  global: {
    label: "Global",
    description: "The cheapest. Google runs each request wherever it has capacity.",
  },
  us: {
    label: "United States",
    description: "Requests are processed only in the US. Costs 10% more.",
  },
};

const where = (location: string) => LOCATION_CHOICES[location]?.label ?? location;
const describe = (p: { backend: AiBackend; location: string } | null) =>
  p ? (p.backend === "vertex" ? `${NAMES.vertex}, ${where(p.location)}` : NAMES.developer) : "none";

const detailOf = (e: unknown, fallback: string) => {
  if (e instanceof ApiError) {
    if (e.status === 403) return "Only an admin can change the AI provider.";
    try {
      return String(JSON.parse(e.message).detail ?? fallback);
    } catch {
      return `${fallback} (${e.status})`;
    }
  }
  return fallback;
};

export function AiProviderPanel({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const { data, isLoading, error } = useQuery({
    queryKey: ["ai-provider"],
    queryFn: api.getAiProvider,
    retry: false,
  });
  const [backend, setBackend] = useState<AiBackend>("developer");
  const [location, setLocation] = useState("global");
  const [done, setDone] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (data) {
      setBackend(data.backend);
      setLocation(data.backend === "vertex" ? data.location : "global");
    }
  }, [data]);

  const save = useMutation({
    mutationFn: () => api.setAiProvider(backend, backend === "vertex" ? location : "global"),
    onSuccess: (next: AiProviderState) => {
      qc.setQueryData(["ai-provider"], next);
      setSaveError(null);
      setDone(true);
    },
    onError: (e) => setSaveError(detailOf(e, "Couldn't switch the AI provider.")),
  });

  const back = (
    <button onClick={onClose} className="mb-4 text-sm text-[#c0567f] hover:underline">
      ← Back
    </button>
  );
  if (isLoading) return <div className="mx-auto max-w-3xl p-6">{back}<p className="text-sm text-gray-400">Loading…</p></div>;
  if (error || !data)
    return (
      <div className="mx-auto max-w-3xl p-6">
        {back}
        <p className="text-sm text-rose-700">{detailOf(error, "Couldn't load the AI provider.")}</p>
      </div>
    );

  const pickLocation = backend === "vertex" ? location : "global";
  const savedLocation = data.backend === "vertex" ? data.location : "global";
  const dirty = backend !== data.backend || pickLocation !== savedLocation;
  const change = (next: { backend?: AiBackend; location?: string }) => {
    if (next.backend) setBackend(next.backend);
    if (next.location) setLocation(next.location);
    setDone(false);
    setSaveError(null);
  };
  const fallback =
    data.in_use &&
    (data.in_use.backend !== data.backend ||
      (data.backend === "vertex" && data.in_use.location !== data.location));
  const project = data.vertex_project ? ` (project ${data.vertex_project})` : "";
  const missingKey = (b: AiBackend) =>
    data.available[b]
      ? undefined
      : b === "vertex"
        ? "No key on the server yet: add GOOGLE_SERVICE_ACCOUNT_JSON to both Railway services (API and worker)."
        : "No key on the server: add GEMINI_API_KEY to both Railway services (API and worker).";

  return (
    <div className="mx-auto max-w-3xl p-6 pb-28">
      {back}
      <h2 className="text-lg font-semibold text-ink">AI provider</h2>
      <p className="mb-2 text-sm text-gray-500">
        Which Google service runs the AI steps: QA audits, reports, Ask AI and knowledge-base
        checks. The models, prompts and results are the same on both. A switch reaches new
        calls within about a minute; calls already being processed finish where they started.
      </p>
      <p className="mb-5 text-sm">
        <span className="text-gray-500">In use now: </span>
        <span className="font-medium text-ink">{describe(data.in_use)}</span>
        <span className="text-gray-400">
          {data.chosen_by_admin && data.updated_by
            ? ` · switched by ${data.updated_by}${
                data.updated_at ? ` on ${new Date(data.updated_at).toLocaleString()}` : ""
              }`
            : " · the server's default (not changed here yet)"}
        </span>
        {fallback && (
          <span className="mt-1 block text-amber-700">
            {describe({ backend: data.backend, location: data.location })} is chosen but has no
            key on this server, so {describe(data.in_use)} is being used instead.
          </span>
        )}
      </p>

      <Section
        title="Service"
        hint="Both are Google's Gemini with the same models. They differ in terms, sign-in and where requests run."
      >
        <Option
          name="ai-backend"
          choice={{
            label: NAMES.vertex,
            default: false,
            description:
              `Google Cloud, signed in with a service account${project}. Google Cloud's ` +
              "business terms and uptime commitment, and you choose where requests are processed.",
          }}
          checked={backend === "vertex"}
          onSelect={() => change({ backend: "vertex" })}
          disabledReason={missingKey("vertex")}
        />
        <Option
          name="ai-backend"
          choice={{
            label: NAMES.developer,
            default: false,
            description:
              "Google AI Studio, signed in with an API key. The same price as Vertex AI's " +
              "Global option, with no choice of where requests are processed.",
          }}
          checked={backend === "developer"}
          onSelect={() => change({ backend: "developer" })}
          disabledReason={missingKey("developer")}
        />
      </Section>

      {backend === "vertex" && (
        <Section
          title="Where it runs"
          hint="Only places where every AI model the processes can use is available."
        >
          {data.locations.map((loc) => (
            <Option
              key={loc}
              name="ai-location"
              choice={{
                label: LOCATION_CHOICES[loc]?.label ?? loc,
                description: LOCATION_CHOICES[loc]?.description ?? "",
                default: false,
              }}
              checked={location === loc}
              onSelect={() => change({ location: loc })}
            />
          ))}
        </Section>
      )}

      <div className="sticky bottom-4 mt-6 flex flex-wrap items-center justify-end gap-3 rounded-xl border border-gray-200 bg-white/90 px-4 py-3 shadow-sm backdrop-blur">
        <span className="mr-auto text-sm">
          {save.isPending ? (
            <span className="text-gray-500">
              Checking that {describe({ backend, location: pickLocation })} answers…
            </span>
          ) : saveError ? (
            <span className="text-rose-700">{saveError}</span>
          ) : done && !dirty ? (
            <span className="text-emerald-700">
              Switched to {describe(data.in_use)}. New calls use it within about a minute.
            </span>
          ) : dirty ? (
            <span className="text-amber-700">Not switched yet</span>
          ) : (
            <span className="text-gray-400">No changes</span>
          )}
        </span>
        <button
          disabled={!dirty || save.isPending}
          onClick={() => change({ backend: data.backend, location: savedLocation })}
          className="rounded-lg border border-gray-300 px-3 py-1.5 text-sm text-gray-700 disabled:opacity-40"
        >
          Discard
        </button>
        <button
          disabled={!dirty || save.isPending}
          onClick={() => save.mutate()}
          className="rounded-lg bg-[#c0567f] px-4 py-1.5 text-sm font-semibold text-white shadow-sm disabled:opacity-40"
        >
          {save.isPending ? "Checking…" : "Check and switch"}
        </button>
      </div>
    </div>
  );
}
