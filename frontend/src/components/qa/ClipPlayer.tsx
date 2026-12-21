import { type RefObject, type SyntheticEvent, useCallback, useRef, useState } from "react";
import { api, ApiError } from "../../lib/api";

/**
 * Listening to the moments an audit points at, without leaving the page.
 *
 * Every piece of evidence carries the stretch of the recording it came from (start and end,
 * from the transcript's own timings). A {@link ClipChip} shows that stretch, and clicking it
 * plays exactly that part: the player jumps to the start and stops at the end, however long
 * the evidence is. The bar stays open so the supervisor can replay it or keep listening.
 *
 * When the recording can't be played here (removed under retention, no access, or a format
 * the browser doesn't support), the chips still show the times, so the moment can be found
 * in the downloaded recording.
 */

/** m:ss (or h:mm:ss). Starts round down and ends round up, so a clip never cuts a word. */
export function fmtClock(sec: number, round: "down" | "up" = "down"): string {
  const whole = Math.max(0, round === "up" ? Math.ceil(sec) : Math.floor(sec));
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = String(whole % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

export function fmtClip(start: number, end: number | null | undefined): string {
  const from = fmtClock(start);
  if (end == null || end - start < 1) return from;
  const to = fmtClock(end, "up");
  return to === from ? from : `${from}–${to}`;
}

export interface Clip {
  start: number;
  end: number | null;
}

type Status = "idle" | "loading" | "ready" | "unavailable";

export interface ClipPlayer {
  status: Status;
  clip: Clip | null;
  /** Why the recording can't be played here (when status is "unavailable"). */
  problem: string | null;
  play: (clip: Clip) => void;
  close: () => void;
  audioRef: RefObject<HTMLAudioElement>;
  /** Let the recording run on past the end of the clip. */
  playOn: () => void;
  /** Wired to the audio element: stops playback at the end of the clip. */
  onTimeUpdate: () => void;
}

export function useClipPlayer(portfolioId: string, callId: string): ClipPlayer {
  const audioRef = useRef<HTMLAudioElement>(null);
  const [status, setStatus] = useState<Status>("idle");
  const [clip, setClip] = useState<Clip | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const stopAt = useRef<number | null>(null);
  const loaded = useRef(false);

  const start = useCallback((c: Clip) => {
    const el = audioRef.current;
    if (!el) return;
    stopAt.current = c.end;
    el.currentTime = c.start;
    void el.play().catch(() => undefined); // a blocked autoplay leaves the controls to the user
  }, []);

  const play = useCallback(
    (c: Clip) => {
      setClip(c);
      if (status === "unavailable") return;
      const el = audioRef.current;
      if (loaded.current && el) {
        start(c);
        return;
      }
      setStatus("loading");
      api
        .downloadCallRecording(portfolioId, callId)
        .then(({ url }) => {
          const audio = audioRef.current;
          if (!audio) return;
          audio.onloadedmetadata = () => {
            loaded.current = true;
            setStatus("ready");
            start(c);
          };
          audio.onerror = () => {
            setStatus("unavailable");
            setProblem(
              "This recording can't be played in the browser. The times show where to listen in the downloaded recording.",
            );
          };
          audio.src = url;
          audio.load();
        })
        .catch((e) => {
          setStatus("unavailable");
          setProblem(
            e instanceof ApiError && e.status === 410
              ? "The recording was removed under the retention policy."
              : e instanceof ApiError && e.status === 403
                ? "You don't have access to recordings. The times show where the evidence is."
                : "The recording couldn't be opened. The times show where the evidence is.",
          );
        });
    },
    [portfolioId, callId, status, start],
  );

  // Stop at the end of the clip (once: pressing play again carries on from there).
  const onTimeUpdate = useCallback(() => {
    const el = audioRef.current;
    if (el && stopAt.current != null && el.currentTime >= stopAt.current) {
      stopAt.current = null;
      el.pause();
    }
  }, []);

  const close = useCallback(() => {
    audioRef.current?.pause();
    stopAt.current = null;
    setClip(null);
  }, []);

  const playOn = useCallback(() => {
    stopAt.current = null;
    void audioRef.current?.play().catch(() => undefined);
  }, []);

  return { status, clip, problem, play, close, audioRef, playOn, onTimeUpdate };
}

/** The stretch of the call a piece of evidence is on. Plays it when the recording can be. */
export function ClipChip({
  start,
  end,
  player,
  playable,
  label,
  inline = false,
}: {
  start: number | null | undefined;
  end?: number | null;
  player: ClipPlayer;
  /** False when the recording is gone: the time is shown, not offered as a button. */
  playable: boolean;
  label?: string;
  /** Inside another button (a row that expands): rendered as a span acting as a button. */
  inline?: boolean;
}) {
  if (start == null || start < 0) return null;
  const text = fmtClip(start, end);
  const active =
    player.clip != null && player.clip.start === start && player.clip.end === (end ?? null);
  if (!playable || player.status === "unavailable") {
    return (
      <span
        className="whitespace-nowrap rounded bg-gray-100 px-1.5 py-px text-xs font-medium tabular-nums text-gray-600"
        title="Where this is in the recording"
      >
        {label ? `${label} ` : ""}
        {text}
      </span>
    );
  }
  const play = (e: SyntheticEvent) => {
    e.stopPropagation();
    e.preventDefault();
    player.play({ start, end: end ?? null });
  };
  const props = {
    onClick: play,
    className: `inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded px-1.5 py-px text-xs font-medium tabular-nums ring-1 ring-inset transition ${
      active
        ? "bg-[#8c3a55] text-white ring-[#8c3a55]"
        : "bg-white text-[#8c3a55] ring-[#e7c3cf] hover:bg-[#fbeef2]"
    }`,
    title: end != null && end - start >= 1 ? "Play this part of the call" : "Play from here",
  };
  const content = (
    <>
      <span aria-hidden>▶</span>
      {label ? `${label} ` : ""}
      {text}
    </>
  );
  return inline ? (
    <span
      role="button"
      tabIndex={0}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && play(e)}
      {...props}
    >
      {content}
    </span>
  ) : (
    <button type="button" {...props}>
      {content}
    </button>
  );
}

/** The player itself: pinned to the bottom of the page while a clip is open. */
export function ClipBar({ player }: { player: ClipPlayer }) {
  const { clip, status, problem } = player;
  return (
    <div
      className={`sticky bottom-3 z-20 ${clip ? "" : "hidden"}`}
      aria-hidden={clip ? undefined : true}
    >
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-gray-200 bg-white/95 px-4 py-2.5 shadow-lg backdrop-blur">
        {status === "unavailable" ? (
          <p className="flex-1 text-sm text-gray-600">{problem}</p>
        ) : (
          <>
            <span className="text-sm text-gray-700">
              {status === "loading" ? "Opening the recording…" : "Playing"}{" "}
              {clip && <b className="tabular-nums">{fmtClip(clip.start, clip.end)}</b>}
              {clip?.end != null && status !== "loading" && (
                <span className="text-gray-400"> · stops at the end</span>
              )}
            </span>
            <audio
              ref={player.audioRef}
              controls
              preload="none"
              onTimeUpdate={player.onTimeUpdate}
              className="h-8 min-w-[16rem] flex-1"
            />
            {clip?.end != null && status === "ready" && (
              <button
                type="button"
                onClick={player.playOn}
                className="whitespace-nowrap text-xs font-medium text-[#c0567f] hover:underline"
              >
                Keep playing
              </button>
            )}
          </>
        )}
        <button
          type="button"
          onClick={player.close}
          className="text-lg leading-none text-gray-400 hover:text-gray-700"
          title="Close the player"
        >
          ×
        </button>
      </div>
    </div>
  );
}
