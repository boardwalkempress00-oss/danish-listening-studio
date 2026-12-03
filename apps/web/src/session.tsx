/**
 * App session: who is signed in, the per-user local database, sync and downloads.
 *
 * Online, `/me` identifies the user; the browser is then claimed for that user (another
 * user's local data is deleted first). Offline, the last user of this browser continues
 * with their downloaded lessons; nothing is fetched until the network returns.
 */
import type { Me } from "@dls/shared";
import {
  createContext,
  type ReactNode,
  useContext,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import { type Api, api as defaultApi, NetworkError, SessionExpiredError } from "./lib/api.ts";
import { claimDevice, LocalDb, lastUser } from "./lib/db.ts";
import { OfflineLibrary } from "./lib/offline.ts";
import { SyncEngine, type SyncStatus } from "./lib/sync.ts";

export interface Session {
  me: Me | null;
  db: LocalDb;
  sync: SyncEngine;
  offline: OfflineLibrary;
  api: Api;
  /** Increments whenever synchronized data changed, so views can reload. */
  revision: number;
}

type Boot =
  | { state: "loading" }
  | { state: "booted"; me: Me | null; db: LocalDb }
  | { state: "ready"; session: Omit<Session, "revision"> }
  | { state: "signed-out" }
  | { state: "offline-first-use" }
  | { state: "error"; message: string };

const SessionContext = createContext<Session | null>(null);

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (session === null) {
    throw new Error("useSession outside SessionProvider");
  }
  return session;
}

function subscribeOnline(listener: () => void): () => void {
  window.addEventListener("online", listener);
  window.addEventListener("offline", listener);
  return () => {
    window.removeEventListener("online", listener);
    window.removeEventListener("offline", listener);
  };
}

export function useOnline(): boolean {
  return useSyncExternalStore(subscribeOnline, () => navigator.onLine);
}

export function useSyncStatus(): SyncStatus {
  const { sync } = useSession();
  return useSyncExternalStore(sync.subscribe, sync.getStatus);
}

async function boot(client: Api): Promise<Boot> {
  let me: Me | null = null;
  let userKey: string | null;
  try {
    me = await client.me();
    userKey = me.user_key;
    await claimDevice(userKey);
  } catch (error) {
    if (error instanceof SessionExpiredError) {
      return { state: "signed-out" };
    }
    if (!(error instanceof NetworkError)) {
      return { state: "error", message: error instanceof Error ? error.message : String(error) };
    }
    userKey = lastUser();
    if (userKey === null) {
      return { state: "offline-first-use" };
    }
  }
  return { state: "booted", me, db: await LocalDb.open(userKey) };
}

export function SessionProvider({
  children,
  client = defaultApi,
}: {
  children: ReactNode;
  client?: Api;
}) {
  const [booted, setBooted] = useState<Boot>({ state: "loading" });
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let cancelled = false;
    void boot(client).then((result) => {
      if (cancelled) {
        return;
      }
      if (result.state === "booted") {
        const { me, db } = result;
        const sync = new SyncEngine(db, client, () => setRevision((r) => r + 1));
        const offline = new OfflineLibrary(db, client);
        setBooted({ state: "ready", session: { me, db, api: client, sync, offline } });
      } else {
        setBooted(result);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const base = booted.state === "ready" ? booted.session : null;

  // Sync on start, when the network returns, when the app becomes visible, and every minute.
  useEffect(() => {
    if (base === null) {
      return;
    }
    const run = () => {
      if (navigator.onLine) {
        void base.sync.sync();
      }
    };
    run();
    void base.offline.verify();
    const visible = () => {
      if (document.visibilityState === "visible") run();
    };
    window.addEventListener("online", run);
    document.addEventListener("visibilitychange", visible);
    const interval = window.setInterval(run, 60_000);
    return () => {
      window.removeEventListener("online", run);
      document.removeEventListener("visibilitychange", visible);
      window.clearInterval(interval);
    };
  }, [base]);

  const session = useMemo(() => (base === null ? null : { ...base, revision }), [base, revision]);

  if (booted.state === "loading" || booted.state === "booted") {
    return (
      <div className="center-screen" role="status">
        <div className="spinner" aria-hidden="true" />
        <p>Loading…</p>
      </div>
    );
  }
  if (booted.state === "signed-out") {
    return (
      <div className="center-screen">
        <h1>Sign in required</h1>
        <p>Your session has expired or you are not signed in.</p>
        <button type="button" className="button primary" onClick={() => window.location.reload()}>
          Sign in
        </button>
      </div>
    );
  }
  if (booted.state === "offline-first-use") {
    return (
      <div className="center-screen">
        <h1>You are offline</h1>
        <p>Connect to the internet once to sign in. Downloaded lessons then work offline.</p>
        <button type="button" className="button primary" onClick={() => window.location.reload()}>
          Try again
        </button>
      </div>
    );
  }
  if (booted.state === "error") {
    return (
      <div className="center-screen">
        <h1>Something went wrong</h1>
        <p>{booted.message}</p>
        <button type="button" className="button primary" onClick={() => window.location.reload()}>
          Reload
        </button>
      </div>
    );
  }
  return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>;
}
