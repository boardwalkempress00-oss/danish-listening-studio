import type { TranscriptSegment } from "@dls/shared";
import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { Icon } from "./Icon.tsx";

export interface SavedWord {
  danish: string;
  english: string | null;
  note: string | null;
}

interface Props {
  segment: TranscriptSegment;
  onSave: (word: SavedWord) => Promise<void>;
  onClose: () => void;
}

/** Strips punctuation that Whisper attaches to words ("hej," → "hej"). */
export function cleanWord(text: string): string {
  return text.trim().replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
}

export function SaveWordDialog({ segment, onSave, onClose }: Props) {
  const [selected, setSelected] = useState<number[]>([]);
  const [danish, setDanish] = useState("");
  const [english, setEnglish] = useState("");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const titleId = useId();
  const first = useRef<HTMLButtonElement>(null);
  const opener = useRef<Element | null>(null);

  useEffect(() => {
    opener.current = document.activeElement;
    first.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      if (opener.current instanceof HTMLElement) opener.current.focus();
    };
  }, [onClose]);

  const toggle = (index: number) => {
    const next = selected.includes(index)
      ? selected.filter((i) => i !== index)
      : [...selected, index].sort((a, b) => a - b);
    setSelected(next);
    setDanish(
      next
        .map((i) => cleanWord(segment.words[i]?.text ?? ""))
        .filter(Boolean)
        .join(" "),
    );
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (danish.trim().length === 0) {
      setError("Choose or type the Danish word first.");
      return;
    }
    setSaving(true);
    try {
      await onSave({
        danish: danish.trim(),
        english: english.trim() === "" ? null : english.trim(),
        note: note.trim() === "" ? null : note.trim(),
      });
      onClose();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Saving failed.");
      setSaving(false);
    }
  };

  const sentenceTranslation = segment.translations.en?.text;
  return (
    <div className="modal-backdrop">
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby={titleId}>
        <header className="modal-header">
          <h2 id={titleId}>Save a word</h2>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose}>
            <Icon name="close" />
          </button>
        </header>
        <form onSubmit={submit}>
          <p className="hint">Tap the word (or words) to save:</p>
          <div className="word-picker" lang="da">
            {segment.words.map((word, index) => (
              <button
                // biome-ignore lint/suspicious/noArrayIndexKey: words never reorder
                key={index}
                ref={index === 0 ? first : undefined}
                type="button"
                className={`chip${selected.includes(index) ? " selected" : ""}`}
                aria-pressed={selected.includes(index)}
                onClick={() => toggle(index)}
              >
                {cleanWord(word.text) || word.text}
              </button>
            ))}
          </div>
          <label className="field">
            <span>Danish</span>
            <input
              lang="da"
              value={danish}
              maxLength={200}
              onChange={(event) => setDanish(event.currentTarget.value)}
              required
            />
          </label>
          <label className="field">
            <span>Your meaning (optional)</span>
            <input
              value={english}
              maxLength={500}
              placeholder="e.g. breakfast"
              onChange={(event) => setEnglish(event.currentTarget.value)}
            />
          </label>
          <label className="field">
            <span>Note (optional)</span>
            <textarea
              value={note}
              maxLength={1000}
              rows={2}
              onChange={(event) => setNote(event.currentTarget.value)}
            />
          </label>
          <div className="context-box">
            <p className="context-label">Sentence</p>
            <p lang="da">{segment.text.trim()}</p>
            {sentenceTranslation !== undefined && (
              <>
                <p className="context-label">
                  Machine translation of the whole sentence, not a definition of the word
                </p>
                <p lang="en" className="muted">
                  {sentenceTranslation}
                </p>
              </>
            )}
          </div>
          {error !== null && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
          <div className="modal-actions">
            <button type="button" className="button" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="button primary" disabled={saving}>
              {saving ? "Saving…" : "Save word"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
