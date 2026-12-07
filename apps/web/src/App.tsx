import { useEffect } from "react";
import { Icon, type IconName } from "./components/Icon.tsx";
import { setPreferences, type Theme, usePreferences } from "./lib/prefs.ts";
import { useRoute } from "./router.ts";
import { useOnline, useSession, useSyncStatus } from "./session.tsx";
import { LessonView } from "./views/LessonView.tsx";
import { LibraryView } from "./views/LibraryView.tsx";
import { OfflineView } from "./views/OfflineView.tsx";
import { VocabularyView } from "./views/VocabularyView.tsx";

const THEMES: Array<[Theme, IconName, string]> = [
  ["system", "auto", "System theme"],
  ["light", "sun", "Light theme"],
  ["dark", "moon", "Dark theme"],
];

function useTheme(theme: Theme): void {
  useEffect(() => {
    const root = document.documentElement;
    if (theme === "system") {
      root.removeAttribute("data-theme");
    } else {
      root.setAttribute("data-theme", theme);
    }
  }, [theme]);
}

function SyncBadge() {
  const online = useOnline();
  const status = useSyncStatus();
  let label: string;
  let tone = "";
  if (!online || status.state === "offline") {
    label = status.pending > 0 ? `Offline · ${status.pending} to sync` : "Offline";
    tone = "warn";
  } else if (status.state === "syncing") {
    label = "Syncing";
  } else if (status.state === "signed-out") {
    label = "Sign in to sync";
    tone = "warn";
  } else if (status.state === "error") {
    label = "Sync error";
    tone = "error";
  } else if (status.pending > 0) {
    label = `${status.pending} to sync`;
  } else {
    label = "Synced";
    tone = "ok";
  }
  return (
    <a
      href="#/offline"
      className={`sync-badge ${tone}`}
      title={`${label}: offline and sync status`}
      aria-label={`Sync status: ${label}`}
    >
      <Icon name={!online ? "cloudOff" : "sync"} size={14} />
      <span>{label}</span>
    </a>
  );
}

function Header() {
  const route = useRoute();
  const prefs = usePreferences();
  const index = THEMES.findIndex(([value]) => value === prefs.theme);
  const [, icon, label] = THEMES[index] ?? THEMES[0] ?? ["system", "auto", "System theme"];
  const nextTheme = (THEMES[(index + 1) % THEMES.length] ?? THEMES[0])?.[0] ?? "system";
  const nav: Array<[string, string, boolean]> = [
    ["#/", "Library", route.name === "library" || route.name === "lesson"],
    ["#/vocabulary", "Vocabulary", route.name === "vocabulary"],
    ["#/offline", "Offline", route.name === "offline"],
  ];
  return (
    <header className="app-header">
      <a className="brand" href="#/">
        <img src="/icons/icon.svg" alt="" width={28} height={28} />
        <span>Lytte</span>
      </a>
      <nav aria-label="Main">
        {nav.map(([href, text, current]) => (
          <a key={href} href={href} aria-current={current ? "page" : undefined}>
            {text}
          </a>
        ))}
      </nav>
      <div className="header-tools">
        <SyncBadge />
        <button
          type="button"
          className="icon-button small"
          aria-label={`${label} (change theme)`}
          title={label}
          onClick={() => setPreferences({ theme: nextTheme })}
        >
          <Icon name={icon} size={18} />
        </button>
      </div>
    </header>
  );
}

function DevBanner() {
  const { me } = useSession();
  if (me?.dev_auth !== true) return null;
  return (
    <div className="dev-banner" role="note">
      Local development mode · signed in as {me.email} without Cloudflare Access
    </div>
  );
}

export function App() {
  const route = useRoute();
  const prefs = usePreferences();
  useTheme(prefs.theme);
  // biome-ignore lint/correctness/useExhaustiveDependencies: scroll to the top on every page change
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [route.name]);
  return (
    <div className={`app${route.name === "lesson" ? " with-player" : ""}`}>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <DevBanner />
      <Header />
      <main id="main">
        {route.name === "library" && <LibraryView />}
        {route.name === "lesson" && <LessonView id={route.id} startMs={route.startMs} />}
        {route.name === "vocabulary" && <VocabularyView />}
        {route.name === "offline" && <OfflineView />}
        {route.name === "not-found" && (
          <div className="center-block">
            <h1>Page not found</h1>
            <a className="button" href="#/">
              Go to the library
            </a>
          </div>
        )}
      </main>
      <footer className="app-footer">
        <p>
          English translations by{" "}
          <a href="https://github.com/Helsinki-NLP/Opus-MT" target="_blank" rel="noreferrer">
            OPUS-MT
          </a>{" "}
          (Helsinki-NLP), licensed under{" "}
          <a
            href="https://creativecommons.org/licenses/by/4.0/"
            target="_blank"
            rel="noreferrer license"
          >
            CC-BY-4.0
          </a>
          ; English for sentences you correct by M2M100 (Meta) on Cloudflare Workers AI. Danish
          transcripts by Whisper. Machine output may contain errors.
        </p>
      </footer>
    </div>
  );
}
