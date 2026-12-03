import { describe, expect, it, vi } from "vitest";
import { PlayerController } from "../src/lib/player.ts";
import { FakeAudio, ManualFrames } from "./fixtures.ts";

function setup(rate?: number) {
  const audio = new FakeAudio();
  const frames = new ManualFrames();
  const player = new PlayerController(audio, rate === undefined ? { frames } : { frames, rate });
  player.load("/audio", 0);
  audio.loaded(14_000);
  return { audio, frames, player };
}

describe("PlayerController", () => {
  it("defaults to the original speed with pitch preserved", () => {
    const { audio, player } = setup();
    expect(player.getSnapshot()).toMatchObject({ status: "ready", rate: 1, durationMs: 14_000 });
    expect(audio.playbackRate).toBe(1);
    expect(audio.preservesPitch).toBe(true);
  });

  it("uses the audio element as the clock while playing", async () => {
    const { audio, frames, player } = setup();
    await player.play();
    expect(player.getSnapshot().status).toBe("playing");
    expect(frames.pending).toBe(1);
    audio.currentTime = 1.234;
    frames.flush();
    expect(player.getSnapshot().currentMs).toBe(1_234);
    player.pause();
    expect(player.getSnapshot().status).toBe("paused");
    expect(frames.pending).toBe(0);
  });

  it("notifies subscribers only when something changed", () => {
    const { audio, player } = setup();
    const listener = vi.fn();
    player.subscribe(listener);
    audio.advanceTo(500);
    audio.advanceTo(500);
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("seeks and skips within the recording", () => {
    const { audio, player } = setup();
    player.seek(5_000);
    expect(audio.currentTime).toBe(5);
    player.skip(-10_000);
    expect(audio.currentTime).toBe(0);
    player.skip(100_000);
    expect(audio.currentTime).toBe(14);
    expect(player.getSnapshot().currentMs).toBe(14_000);
  });

  it("starts at the resume position once metadata is loaded", () => {
    const audio = new FakeAudio();
    const player = new PlayerController(audio, { frames: new ManualFrames() });
    player.load("/audio", 7_500);
    expect(player.getSnapshot().currentMs).toBe(7_500);
    audio.loaded(14_000);
    expect(audio.currentTime).toBe(7.5);
  });

  it("changes and clamps the playback speed", () => {
    const { audio, player } = setup(0.75);
    expect(audio.playbackRate).toBe(0.75);
    player.setRate(0.5);
    expect(audio.playbackRate).toBe(0.5);
    expect(audio.defaultPlaybackRate).toBe(0.5);
    player.setRate(9);
    expect(player.getSnapshot().rate).toBe(2);
    player.setRate(Number.NaN);
    expect(player.getSnapshot().rate).toBe(1);
  });

  it("loops the repeated segment without changing the speed", async () => {
    const { audio, frames, player } = setup(0.8);
    player.setRepeat({ segment: 1, startMs: 1_880, endMs: 3_650 });
    expect(audio.currentTime).toBe(1.88);
    await player.play();
    audio.currentTime = 3.0;
    frames.flush();
    expect(audio.currentTime).toBe(3.0);
    audio.currentTime = 3.64;
    frames.flush();
    expect(audio.currentTime).toBe(1.88);
    expect(player.getSnapshot().rate).toBe(0.8);
    // A seek far before the segment (for example the lock screen) is pulled back too.
    audio.currentTime = 0.5;
    frames.flush();
    expect(audio.currentTime).toBe(1.88);
    player.setRepeat(null);
    audio.currentTime = 3.7;
    frames.flush();
    expect(audio.currentTime).toBe(3.7);
  });

  it("restarts the repeated segment when the recording ends", async () => {
    const { audio, player } = setup();
    player.setRepeat({ segment: 2, startMs: 10_000, endMs: 14_000 });
    await player.play();
    audio.currentTime = 14;
    audio.dispatchEvent(new Event("ended"));
    expect(audio.currentTime).toBe(10);
    expect(audio.paused).toBe(false);
  });

  it("stops at the end without repeat", async () => {
    const { audio, player } = setup();
    await player.play();
    audio.paused = true;
    audio.dispatchEvent(new Event("ended"));
    expect(player.getSnapshot()).toMatchObject({ status: "paused", currentMs: 14_000 });
  });

  it("reports load errors and a refused autoplay", async () => {
    const { audio, player } = setup();
    audio.dispatchEvent(new Event("error"));
    expect(player.getSnapshot().status).toBe("error");
    audio.play = () => Promise.reject(new DOMException("blocked", "NotAllowedError"));
    await player.play();
    expect(player.getSnapshot().status).toBe("paused");
  });

  it("toggles play and pause and detaches on destroy", async () => {
    const { audio, player } = setup();
    player.toggle();
    await Promise.resolve();
    expect(audio.paused).toBe(false);
    player.toggle();
    expect(audio.paused).toBe(true);
    const listener = vi.fn();
    player.subscribe(listener);
    player.destroy();
    audio.advanceTo(3_000);
    expect(listener).not.toHaveBeenCalled();
  });
});
