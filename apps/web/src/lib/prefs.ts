/** Playback and display preferences, kept in localStorage (device-specific, not private). */
import { useSyncExternalStore } from "react";

export type Theme = "system" | "light" | "dark";

export interface Preferences {
  rate: number;
  autoScroll: boolean;
  showEnglish: boolean;
  theme: Theme;
}

export const DEFAULT_PREFERENCES: Preferences = {
  rate: 1,
  autoScroll: true,
  showEnglish: true,
  theme: "system",
};

const KEY = "dls.preferences";
const listeners = new Set<() => void>();
let current: Preferences = load();

function load(): Preferences {
  try {
    const raw = localStorage.getItem(KEY);
    if (raw === null) {
      return DEFAULT_PREFERENCES;
    }
    const value = JSON.parse(raw) as Partial<Preferences>;
    return {
      rate:
        typeof value.rate === "number" && value.rate >= 0.5 && value.rate <= 2
          ? value.rate
          : DEFAULT_PREFERENCES.rate,
      autoScroll:
        typeof value.autoScroll === "boolean" ? value.autoScroll : DEFAULT_PREFERENCES.autoScroll,
      showEnglish:
        typeof value.showEnglish === "boolean"
          ? value.showEnglish
          : DEFAULT_PREFERENCES.showEnglish,
      theme:
        value.theme === "light" || value.theme === "dark" || value.theme === "system"
          ? value.theme
          : DEFAULT_PREFERENCES.theme,
    };
  } catch {
    return DEFAULT_PREFERENCES;
  }
}

export function getPreferences(): Preferences {
  return current;
}

export function setPreferences(patch: Partial<Preferences>): void {
  current = { ...current, ...patch };
  try {
    localStorage.setItem(KEY, JSON.stringify(current));
  } catch {
    // Private mode or storage full: preferences last for this session only.
  }
  for (const listener of listeners) {
    listener();
  }
}

/** Re-reads storage (tests, or another tab changed it). */
export function reloadPreferences(): void {
  current = load();
  for (const listener of listeners) {
    listener();
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function usePreferences(): Preferences {
  return useSyncExternalStore(subscribe, getPreferences);
}
