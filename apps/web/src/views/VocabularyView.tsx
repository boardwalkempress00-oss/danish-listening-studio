import { useEffect, useMemo, useState } from "react";
import { Icon } from "../components/Icon.tsx";
import type { LocalVocabulary } from "../lib/db.ts";
import { lessonHref } from "../router.ts";
import { useSession } from "../session.tsx";

function useVocabulary(): { entries: LocalVocabulary[]; loading: boolean; refresh: () => void } {
  const { db, revision } = useSession();
  const [entries, setEntries] = useState<LocalVocabulary[]>([]);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  // biome-ignore lint/correctness/useExhaustiveDependencies: revision and tick trigger reloads
  useEffect(() => {
    let cancelled = false;
    void db.all("vocabulary").then((all) => {
      if (cancelled) return;
      setEntries(
        all
          .filter((entry) => !entry.deleted)
          .sort((a, b) => b.created_at.localeCompare(a.created_at)),
      );
      setLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [db, revision, tick]);
  return { entries, loading, refresh: () => setTick((t) => t + 1) };
}

function EditForm({ entry, onDone }: { entry: LocalVocabulary; onDone: () => void }) {
  const { sync } = useSession();
  const [danish, setDanish] = useState(entry.danish);
  const [english, setEnglish] = useState(entry.english ?? "");
  const [note, setNote] = useState(entry.note ?? "");
  return (
    <form
      className="vocab-edit"
      onSubmit={async (event) => {
        event.preventDefault();
        if (danish.trim() === "") return;
        await sync.saveVocabulary({
          ...entry,
          danish: danish.trim(),
          english: english.trim() === "" ? null : english.trim(),
          note: note.trim() === "" ? null : note.trim(),
        });
        onDone();
      }}
    >
      <label className="field">
        <span>Danish</span>
        <input
          lang="da"
          value={danish}
          maxLength={200}
          required
          onChange={(e) => setDanish(e.currentTarget.value)}
        />
      </label>
      <label className="field">
        <span>Your meaning</span>
        <input
          value={english}
          maxLength={500}
          onChange={(e) => setEnglish(e.currentTarget.value)}
        />
      </label>
      <label className="field">
        <span>Note</span>
        <textarea
          value={note}
          rows={2}
          maxLength={1000}
          onChange={(e) => setNote(e.currentTarget.value)}
        />
      </label>
      <div className="modal-actions">
        <button type="button" className="button" onClick={onDone}>
          Cancel
        </button>
        <button type="submit" className="button primary">
          Save
        </button>
      </div>
    </form>
  );
}

/** Danish sentence with the saved word emphasized (case-insensitive, first occurrence). */
function Context({ sentence, word }: { sentence: string; word: string }) {
  const at = sentence.toLocaleLowerCase("da").indexOf(word.toLocaleLowerCase("da"));
  if (at < 0 || word.length === 0) return <>{sentence}</>;
  return (
    <>
      {sentence.slice(0, at)}
      <mark>{sentence.slice(at, at + word.length)}</mark>
      {sentence.slice(at + word.length)}
    </>
  );
}

export function VocabularyView() {
  const { sync } = useSession();
  const { entries, loading, refresh } = useVocabulary();
  const [query, setQuery] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const shown = useMemo(() => {
    const term = query.trim().toLocaleLowerCase("da");
    return term === ""
      ? entries
      : entries.filter((entry) =>
          [entry.danish, entry.english ?? "", entry.note ?? "", entry.context_da ?? ""].some(
            (text) => text.toLocaleLowerCase("da").includes(term),
          ),
        );
  }, [entries, query]);

  if (loading) {
    return (
      <div className="center-block" role="status">
        <div className="spinner" aria-hidden="true" />
      </div>
    );
  }
  return (
    <div className="vocabulary">
      <div className="page-heading">
        <h1>Vocabulary</h1>
        <span className="muted">{entries.length} saved</span>
      </div>
      {entries.length > 0 && (
        <label className="search">
          <Icon name="search" size={18} />
          <span className="visually-hidden">Search vocabulary</span>
          <input
            type="search"
            placeholder="Search words, meanings and sentences"
            value={query}
            onChange={(e) => setQuery(e.currentTarget.value)}
          />
        </label>
      )}
      {entries.length === 0 ? (
        <div className="empty">
          <h2>No saved words yet</h2>
          <p>
            While listening, use the <Icon name="bookmark" size={16} /> button next to a sentence to
            save words with their context.
          </p>
        </div>
      ) : (
        <ul className="vocab-list">
          {shown.map((entry) => (
            <li key={entry.id} className="vocab-item">
              {editing === entry.id ? (
                <EditForm
                  entry={entry}
                  onDone={() => {
                    setEditing(null);
                    refresh();
                  }}
                />
              ) : (
                <>
                  <div className="vocab-head">
                    <h3 lang="da">{entry.danish}</h3>
                    <div className="vocab-actions">
                      <button
                        type="button"
                        className="icon-button small"
                        aria-label={`Edit ${entry.danish}`}
                        onClick={() => setEditing(entry.id)}
                      >
                        <Icon name="edit" size={18} />
                      </button>
                      {confirming === entry.id ? (
                        <>
                          <button
                            type="button"
                            className="button small danger"
                            onClick={async () => {
                              await sync.deleteVocabulary(entry.id);
                              setConfirming(null);
                              refresh();
                            }}
                          >
                            Delete
                          </button>
                          <button
                            type="button"
                            className="button small"
                            onClick={() => setConfirming(null)}
                          >
                            Keep
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="icon-button small"
                          aria-label={`Delete ${entry.danish}`}
                          onClick={() => setConfirming(entry.id)}
                        >
                          <Icon name="trash" size={18} />
                        </button>
                      )}
                    </div>
                  </div>
                  {entry.english !== null && <p className="vocab-meaning">{entry.english}</p>}
                  {entry.note !== null && <p className="muted">{entry.note}</p>}
                  {entry.context_da !== null && (
                    <blockquote className="vocab-context">
                      <p lang="da">
                        <Context sentence={entry.context_da} word={entry.danish} />
                      </p>
                      {entry.context_en !== null && (
                        <p lang="en" className="muted">
                          <span className="context-label">Sentence (machine translation): </span>
                          {entry.context_en}
                        </p>
                      )}
                    </blockquote>
                  )}
                  {entry.lesson_id !== null && (
                    <a className="link" href={lessonHref(entry.lesson_id)}>
                      Open lesson
                    </a>
                  )}
                  {entry.dirty && <span className="badge">Not yet synced</span>}
                </>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
