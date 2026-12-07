/**
 * Per-user local database (IndexedDB) for offline use.
 *
 * Every user gets a separate database `dls-<user_key>` and media cache
 * `dls-media-<user_key>` (user_key comes from `/api/v1/me`, a hash of the Access identity),
 * so one person's downloads, progress and vocabulary are never read under another identity.
 * When a different user signs in on the same browser, the previous user's data is deleted
 * (see `claimDevice`).
 */
import type { Lesson, Transcript, VocabularyEntry } from "@dls/shared";

const VERSION = 1;
const LAST_USER_KEY = "dls.lastUser";

export interface LocalProgress {
  lesson_id: string;
  position_ms: number;
  completed: boolean;
  client_updated_at: number;
  /** Changed locally and not yet confirmed by the server. */
  dirty: boolean;
}

export interface LocalVocabulary extends VocabularyEntry {
  dirty: boolean;
  /** Deleted locally; removed for good once the server confirms. */
  deleted: boolean;
}

export interface Download {
  lesson_id: string;
  bytes: number;
  downloaded_at: number;
  audio_sha256: string;
}

interface Stores {
  lessons: Lesson;
  /** `sha256`: the version (server ETag) held; absent for downloads made before editing existed. */
  transcripts: { lesson_id: string; transcript: Transcript; sha256?: string };
  downloads: Download;
  progress: LocalProgress;
  vocabulary: LocalVocabulary;
}

type StoreName = keyof Stores;

const KEYS: Record<StoreName, string> = {
  lessons: "id",
  transcripts: "lesson_id",
  downloads: "lesson_id",
  progress: "lesson_id",
  vocabulary: "id",
};

function promised<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("IndexedDB request failed"));
  });
}

function completed(transaction: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error ?? new Error("IndexedDB failed"));
    transaction.onabort = () => reject(transaction.error ?? new Error("IndexedDB aborted"));
  });
}

/** Resolves when deleted, or when blocked (the deletion then completes once connections close). */
function deleteDatabase(name: string): Promise<void> {
  return new Promise((resolve) => {
    const request = indexedDB.deleteDatabase(name);
    request.onsuccess = () => resolve();
    request.onerror = () => resolve();
    request.onblocked = () => resolve();
  });
}

export const USER_KEY = /^[0-9a-f]{16}$/;

export function databaseName(userKey: string): string {
  return `dls-${userKey}`;
}

export function mediaCacheName(userKey: string): string {
  return `dls-media-${userKey}`;
}

function openDatabase(name: string): Promise<IDBDatabase> {
  const request = indexedDB.open(name, VERSION);
  request.onupgradeneeded = () => {
    const db = request.result;
    for (const [store, keyPath] of Object.entries(KEYS)) {
      if (!db.objectStoreNames.contains(store)) {
        db.createObjectStore(store, { keyPath });
      }
    }
  };
  return promised(request);
}

export class LocalDb {
  private connection: Promise<IDBDatabase> | null;

  private constructor(
    readonly userKey: string,
    db: IDBDatabase,
  ) {
    this.connection = Promise.resolve(this.watch(db));
  }

  /** Another tab or a user switch is deleting or upgrading the database: let it proceed. */
  private watch(db: IDBDatabase): IDBDatabase {
    db.onversionchange = () => {
      db.close();
      this.connection = null;
    };
    return db;
  }

  /** The open connection, reopened if it was closed. */
  private database(): Promise<IDBDatabase> {
    this.connection ??= openDatabase(databaseName(this.userKey)).then((db) => this.watch(db));
    return this.connection;
  }

  private async transaction(store: StoreName, mode: IDBTransactionMode): Promise<IDBTransaction> {
    return (await this.database()).transaction(store, mode);
  }

  static async open(userKey: string): Promise<LocalDb> {
    if (!USER_KEY.test(userKey)) {
      throw new Error("Invalid user key");
    }
    return new LocalDb(userKey, await openDatabase(databaseName(userKey)));
  }

  async get<S extends StoreName>(store: S, key: string): Promise<Stores[S] | undefined> {
    const tx = await this.transaction(store, "readonly");
    return (await promised(tx.objectStore(store).get(key))) as Stores[S] | undefined;
  }

  async all<S extends StoreName>(store: S): Promise<Stores[S][]> {
    const tx = await this.transaction(store, "readonly");
    return (await promised(tx.objectStore(store).getAll())) as Stores[S][];
  }

  async put<S extends StoreName>(store: S, ...values: Stores[S][]): Promise<void> {
    const tx = await this.transaction(store, "readwrite");
    const objects = tx.objectStore(store);
    for (const value of values) {
      objects.put(value);
    }
    await completed(tx);
  }

  async delete(store: StoreName, key: string): Promise<void> {
    const tx = await this.transaction(store, "readwrite");
    tx.objectStore(store).delete(key);
    await completed(tx);
  }

  /** Replaces the whole content of `store`. */
  async replace<S extends StoreName>(store: S, values: Stores[S][]): Promise<void> {
    const tx = await this.transaction(store, "readwrite");
    const objects = tx.objectStore(store);
    objects.clear();
    for (const value of values) {
      objects.put(value);
    }
    await completed(tx);
  }

  close(): void {
    const connection = this.connection;
    this.connection = null;
    void connection?.then((db) => db.close());
  }
}

export function lastUser(): string | null {
  try {
    const value = localStorage.getItem(LAST_USER_KEY);
    return value !== null && USER_KEY.test(value) ? value : null;
  } catch {
    return null;
  }
}

/** Deletes every user's local database and media cache except `keep` (null: all). */
export async function removeLocalData(keep: string | null): Promise<void> {
  const names = new Set<string>();
  if (typeof indexedDB.databases === "function") {
    for (const info of await indexedDB.databases()) {
      if (info.name?.startsWith("dls-") === true) {
        names.add(info.name);
      }
    }
  }
  const previous = lastUser();
  if (previous !== null) {
    names.add(databaseName(previous));
  }
  for (const name of names) {
    if (keep === null || name !== databaseName(keep)) {
      await deleteDatabase(name);
    }
  }
  if (typeof caches !== "undefined") {
    for (const name of await caches.keys()) {
      if (name.startsWith("dls-media-") && (keep === null || name !== mediaCacheName(keep))) {
        await caches.delete(name);
      }
    }
  }
}

/**
 * Records `userKey` as this browser's user. If someone else used it before, their local
 * data is deleted first, so cached private lessons never cross identities.
 */
export async function claimDevice(userKey: string): Promise<void> {
  const previous = lastUser();
  if (previous !== userKey) {
    await removeLocalData(userKey);
  }
  try {
    localStorage.setItem(LAST_USER_KEY, userKey);
  } catch {
    // Storage disabled: nothing persists, so nothing can leak either.
  }
}

export function forgetDevice(): void {
  try {
    localStorage.removeItem(LAST_USER_KEY);
  } catch {
    // ignore
  }
}

/**
 * Removes everything this app stored on the device for any user (databases, downloaded audio,
 * the last-user marker). Used by sign-out; `db` is closed first so deletion is not blocked.
 */
export async function forgetEverything(db: LocalDb): Promise<void> {
  db.close();
  await removeLocalData(null);
  forgetDevice();
}

/** Cloudflare Access ends the session for the application at this path on its hostname. */
export const ACCESS_LOGOUT_PATH = "/cdn-cgi/access/logout";
