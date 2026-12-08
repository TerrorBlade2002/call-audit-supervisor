import { create } from "zustand";
import { DEFAULT_RANGE, type RangeState } from "../components/qa/shared";

// The dashboard's filters, sort and page, kept per portfolio OUTSIDE the component: a manager
// who filters to one agent, opens a call and comes back expects to land on the same list, not
// on a reset one. (Session-only on purpose: a fresh sign-in starts from the defaults.)
export interface DashState {
  range: RangeState;
  agentId: string;
  result: string;
  callType: string;
  search: string;
  sort: "date" | "score" | "hrd" | "agent" | "filename";
  dir: "asc" | "desc";
  offset: number;
}

export const DEFAULT_DASH: DashState = {
  range: DEFAULT_RANGE,
  agentId: "",
  result: "",
  callType: "",
  search: "",
  sort: "date",
  dir: "desc",
  offset: 0,
};

interface QaViewStore {
  dash: Record<string, DashState>;
  patchDash: (pid: string, patch: Partial<DashState>) => void;
  reset: () => void;
}

export const useQaView = create<QaViewStore>((set) => ({
  dash: {},
  patchDash: (pid, patch) =>
    set((s) => ({ dash: { ...s.dash, [pid]: { ...(s.dash[pid] ?? DEFAULT_DASH), ...patch } } })),
  reset: () => set({ dash: {} }),
}));
