import { useMemo, useState } from "react";
import { Icon } from "../components/Icon.tsx";
import { formatDuration, formatTime } from "../lib/format.ts";
import { fraction, isInProgress, type LibraryItem, useLibrary } from "../lib/library.ts";
import { lessonHref } from "../router.ts";
import { useOnline } from "../session.tsx";

export type Filter = "all" | "in-progress" | "new" | "completed" | "downloaded";

const FILTERS: Array<[Filter, string]> = [
  ["all", "All"],
  ["in-progress", "In progress"],
  ["new", "Not started"],
  ["completed", "Finished"],
  ["downloaded", "Downloaded"],
];

function normalize(text: string): string {
  // Accent-insensitive, and Danish letters fold to ASCII so "kobenhavn" finds "København".
  return text
    .toLocaleLowerCase("da")
    .replaceAll("ø", "o")
    .replaceAll("æ", "ae")
    .normalize("NFKD")
    .replace(/\p{M}/gu, "");
}

export function filterItems(
  items: readonly LibraryItem[],
  query: string,
  filter: Filter,
  podcast: string,
): LibraryItem[] {
  const terms = normalize(query).split(/\s+/u).filter(Boolean);
  return items.filter((item) => {
    const { lesson } = item;
    if (podcast !== "" && (lesson.podcast ?? "") !== podcast) return false;
    if (filter === "in-progress" && !isInProgress(item)) return false;
    if (filter === "new" && (item.completed || item.positionMs >= 5_000)) return false;
    if (filter === "completed" && !item.completed) return false;
    if (filter === "downloaded" && !item.downloaded) return false;
    const haystack = normalize(
      [lesson.title, lesson.podcast ?? "", lesson.episode ?? ""].join(" "),
    );
    return terms.every((term) => haystack.includes(term));
  });
}

function LessonCard({ item, playable }: { item: LibraryItem; playable: boolean }) {
  const { lesson } = item;
  const done = fraction(item);
  const status = item.completed
    ? "Finished"
    : isInProgress(item)
      ? `${formatTime(item.positionMs)} of ${formatTime(lesson.duration_ms)}`
      : formatDuration(lesson.duration_ms);
  const content = (
    <>
      <div className="card-main">
        <h3>{lesson.title}</h3>
        <p className="muted">
          {[lesson.podcast, lesson.episode].filter(Boolean).join(" · ") || "No podcast"}
        </p>
      </div>
      <div className="card-meta">
        <span>{status}</span>
        {item.downloaded && (
          <span className="badge" title="Available offline">
            <Icon name="device" size={14} /> Offline
          </span>
        )}
      </div>
      <div
        className="progress"
        role="progressbar"
        aria-label="Listened"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(done * 100)}
      >
        <span style={{ width: `${done * 100}%` }} />
      </div>
    </>
  );
  return playable ? (
    <a className="card" href={lessonHref(lesson.id)}>
      {content}
    </a>
  ) : (
    <div className="card disabled" title="Not downloaded: available when online">
      {content}
    </div>
  );
}

export function LibraryView() {
  const library = useLibrary();
  const online = useOnline();
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [podcast, setPodcast] = useState("");
  const offline = library.status === "ready" && library.source === "device";

  const podcasts = useMemo(
    () =>
      [...new Set(library.items.map((i) => i.lesson.podcast).filter((p) => p !== null))].sort(
        (a, b) => a.localeCompare(b, "da"),
      ),
    [library.items],
  );
  const shown = useMemo(
    () => filterItems(library.items, query, filter, podcast),
    [library.items, query, filter, podcast],
  );
  const resume = useMemo(
    () =>
      library.items
        .filter(isInProgress)
        .filter((item) => !offline || item.downloaded)
        .sort((a, b) => (b.listenedAt ?? 0) - (a.listenedAt ?? 0))[0],
    [library.items, offline],
  );

  if (library.status === "loading" && library.items.length === 0) {
    return (
      <div className="center-block" role="status">
        <div className="spinner" aria-hidden="true" />
        <p>Loading your library…</p>
      </div>
    );
  }

  return (
    <div className="library">
      {library.status === "error" && (
        <div className="banner error" role="alert">
          <p>{library.message}</p>
          <button type="button" className="button small" onClick={library.reload}>
            Try again
          </button>
        </div>
      )}
      {(offline || !online) && (
        <div className="banner" role="status">
          <Icon name="cloudOff" size={18} />
          <p>Offline: downloaded lessons can be played.</p>
        </div>
      )}
      {resume !== undefined && (
        <a className="resume" href={lessonHref(resume.lesson.id)}>
          <span className="resume-icon">
            <Icon name="play" size={22} />
          </span>
          <span>
            <span className="eyebrow">Continue listening</span>
            <strong>{resume.lesson.title}</strong>
            <span className="muted">
              {formatTime(resume.positionMs)} of {formatTime(resume.lesson.duration_ms)}
            </span>
          </span>
        </a>
      )}
      <div className="library-tools">
        <label className="search">
          <Icon name="search" size={18} />
          <span className="visually-hidden">Search lessons</span>
          <input
            type="search"
            placeholder="Search titles and podcasts"
            value={query}
            onChange={(event) => setQuery(event.currentTarget.value)}
          />
        </label>
        {podcasts.length > 1 && (
          <label className="select">
            <span className="visually-hidden">Podcast</span>
            <select value={podcast} onChange={(event) => setPodcast(event.currentTarget.value)}>
              <option value="">All podcasts</option>
              {podcasts.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <fieldset className="chips" aria-label="Filter lessons">
        {FILTERS.map(([value, label]) => (
          <button
            key={value}
            type="button"
            className={`chip${filter === value ? " selected" : ""}`}
            aria-pressed={filter === value}
            onClick={() => setFilter(value)}
          >
            {label}
          </button>
        ))}
      </fieldset>
      {library.items.length === 0 ? (
        <div className="empty">
          <h2>No lessons yet</h2>
          <p>
            Process Danish audio with the audio processor and upload it; lessons appear here when
            they are ready.
          </p>
        </div>
      ) : shown.length === 0 ? (
        <div className="empty">
          <h2>No matching lessons</h2>
          <button
            type="button"
            className="button"
            onClick={() => {
              setQuery("");
              setFilter("all");
              setPodcast("");
            }}
          >
            Clear filters
          </button>
        </div>
      ) : (
        <ul className="cards">
          {shown.map((item) => (
            <li key={item.lesson.id}>
              <LessonCard item={item} playable={item.downloaded || (online && !offline)} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
