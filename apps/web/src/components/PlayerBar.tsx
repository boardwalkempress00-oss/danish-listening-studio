import { useId, useState, useSyncExternalStore } from "react";
import { formatRate, formatTime, spokenTime } from "../lib/format.ts";
import {
  PLAYBACK_RATES,
  type PlayerController,
  SKIP_BACK_MS,
  SKIP_FORWARD_MS,
} from "../lib/player.ts";
import { Icon } from "./Icon.tsx";

interface Props {
  player: PlayerController;
  durationHintMs: number;
  onPrevious: () => void;
  onNext: () => void;
  onToggleRepeat: () => void;
  onRate: (rate: number) => void;
}

function Scrubber({
  player,
  durationHintMs,
}: {
  player: PlayerController;
  durationHintMs: number;
}) {
  const current = useSyncExternalStore(player.subscribe, () => player.getSnapshot().currentMs);
  const loaded = useSyncExternalStore(player.subscribe, () => player.getSnapshot().durationMs);
  const duration = loaded > 0 ? loaded : durationHintMs;
  // While dragging, show the drag position instead of fighting the clock.
  const [dragging, setDragging] = useState<number | null>(null);
  const shown = dragging ?? current;
  const percent = duration > 0 ? (shown / duration) * 100 : 0;
  return (
    <div className="scrubber">
      <span className="time" aria-hidden="true">
        {formatTime(shown)}
      </span>
      <input
        type="range"
        aria-label="Position"
        aria-valuetext={`${spokenTime(shown)} of ${spokenTime(duration)}`}
        min={0}
        max={Math.max(duration, 1)}
        step={100}
        value={Math.min(shown, Math.max(duration, 1))}
        style={{ "--progress": `${percent}%` } as React.CSSProperties}
        onChange={(event) => setDragging(Number(event.currentTarget.value))}
        onPointerUp={(event) => {
          player.seek(Number(event.currentTarget.value));
          setDragging(null);
        }}
        onKeyUp={(event) => {
          player.seek(Number(event.currentTarget.value));
          setDragging(null);
        }}
        onBlur={() => setDragging(null)}
      />
      <span className="time" aria-hidden="true">
        {formatTime(duration)}
      </span>
    </div>
  );
}

export function PlayerBar({
  player,
  durationHintMs,
  onPrevious,
  onNext,
  onToggleRepeat,
  onRate,
}: Props) {
  const status = useSyncExternalStore(player.subscribe, () => player.getSnapshot().status);
  const rate = useSyncExternalStore(player.subscribe, () => player.getSnapshot().rate);
  const repeating = useSyncExternalStore(
    player.subscribe,
    () => player.getSnapshot().repeat !== null,
  );
  const error = useSyncExternalStore(player.subscribe, () => player.getSnapshot().error);
  const rateId = useId();
  const playing = status === "playing";
  return (
    <section className="player-bar" aria-label="Player">
      {error !== null && (
        <p className="player-error" role="alert">
          {error}
        </p>
      )}
      <Scrubber player={player} durationHintMs={durationHintMs} />
      <div className="controls">
        <button
          type="button"
          className={`icon-button toggle${repeating ? " on" : ""}`}
          aria-pressed={repeating}
          aria-label="Repeat sentence"
          title="Repeat sentence (R)"
          onClick={onToggleRepeat}
        >
          <Icon name="repeat" />
        </button>
        <button
          type="button"
          className="icon-button"
          aria-label="Previous sentence"
          title="Previous sentence (↑)"
          onClick={onPrevious}
        >
          <Icon name="previous" />
        </button>
        <button
          type="button"
          className="icon-button"
          aria-label={`Back ${SKIP_BACK_MS / 1000} seconds`}
          title={`Back ${SKIP_BACK_MS / 1000} s (←)`}
          onClick={() => player.skip(-SKIP_BACK_MS)}
        >
          <Icon name="back" />
          <span className="skip-label">{SKIP_BACK_MS / 1000}</span>
        </button>
        <button
          type="button"
          className="play-button"
          aria-label={playing ? "Pause" : "Play"}
          title={playing ? "Pause (Space)" : "Play (Space)"}
          disabled={status === "idle" || status === "error"}
          onClick={() => player.toggle()}
        >
          <Icon name={playing ? "pause" : "play"} size={28} />
        </button>
        <button
          type="button"
          className="icon-button"
          aria-label={`Forward ${SKIP_FORWARD_MS / 1000} seconds`}
          title={`Forward ${SKIP_FORWARD_MS / 1000} s (→)`}
          onClick={() => player.skip(SKIP_FORWARD_MS)}
        >
          <span className="skip-label">{SKIP_FORWARD_MS / 1000}</span>
          <Icon name="forward" />
        </button>
        <button
          type="button"
          className="icon-button"
          aria-label="Next sentence"
          title="Next sentence (↓)"
          onClick={onNext}
        >
          <Icon name="next" />
        </button>
        <label className="rate" htmlFor={rateId}>
          <span className="visually-hidden">Playback speed</span>
          <select
            id={rateId}
            value={String(rate)}
            onChange={(event) => onRate(Number(event.currentTarget.value))}
          >
            {PLAYBACK_RATES.map((value) => (
              <option key={value} value={String(value)}>
                {formatRate(value)}
              </option>
            ))}
          </select>
        </label>
      </div>
    </section>
  );
}
