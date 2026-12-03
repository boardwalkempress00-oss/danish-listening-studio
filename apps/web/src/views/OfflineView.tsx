import type { Lesson } from "@dls/shared";
import { useCallback, useEffect, useState } from "react";
import { Icon } from "../components/Icon.tsx";
import { ACCESS_LOGOUT_PATH, type Download, forgetEverything } from "../lib/db.ts";
import { formatBytes } from "../lib/format.ts";
import { requestPersistence, type StorageInfo, storageInfo } from "../lib/offline.ts";
import { lessonHref } from "../router.ts";
import { useOnline, useSession, useSyncStatus } from "../session.tsx";

interface Row {
  download: Download;
  lesson: Lesson | undefined;
}

export function syncDescription(status: ReturnType<typeof useSyncStatus>, online: boolean): string {
  if (!online || status.state === "offline") {
    return status.pending > 0
      ? `Offline: ${status.pending} change(s) will sync when you are back online.`
      : "Offline: changes are saved on this device and sync later.";
  }
  if (status.state === "syncing") return "Syncing…";
  if (status.state === "signed-out") {
    return status.pending > 0
      ? `Your session has expired: ${status.pending} change(s) wait until you sign in again.`
      : "Your session has expired: sign in again to sync.";
  }
  if (status.state === "error") return `Sync failed: ${status.message ?? "unknown error"}`;
  if (status.pending > 0) return `${status.pending} change(s) waiting to sync.`;
  return status.lastSyncedAt === null
    ? "Not synced yet."
    : `Synced at ${new Date(status.lastSyncedAt).toLocaleTimeString()}.`;
}

/** Signs out and removes all private data (downloads, progress, vocabulary) from this device. */
function SignOutPanel() {
  const { db, me, sync } = useSession();
  const online = useOnline();
  const status = useSyncStatus();
  const [step, setStep] = useState<"idle" | "confirm" | "working">("idle");
  const [pending, setPending] = useState(0);
  const devAuth = me?.dev_auth === true;

  const start = async () => {
    setStep("working");
    if (online) {
      await sync.sync();
    }
    setPending(await sync.pendingCount());
    setStep("confirm");
  };

  const finish = async () => {
    setStep("working");
    await forgetEverything(db);
    if (devAuth) {
      // Local development authentication cannot sign out; start again with an empty device.
      window.location.hash = "#/";
      window.location.reload();
    } else {
      window.location.assign(ACCESS_LOGOUT_PATH);
    }
  };

  return (
    <section className="panel" aria-labelledby="account-heading">
      <h2 id="account-heading">Account</h2>
      <p>
        {me?.email !== null && me?.email !== undefined ? (
          <>
            Signed in as <strong>{me.email}</strong>.
          </>
        ) : (
          "Offline: signed in on this device earlier."
        )}
      </p>
      {step === "confirm" ? (
        <div className="confirm" role="alertdialog" aria-labelledby="signout-question">
          <p id="signout-question">
            {pending > 0 ? (
              <strong>{pending} change(s) have not reached the server and will be lost. </strong>
            ) : null}
            Remove all downloads, progress and vocabulary from this device
            {devAuth ? "" : " and sign out"}? Synchronized data stays on the server.
          </p>
          <button type="button" className="button small danger" onClick={() => void finish()}>
            {devAuth ? "Remove local data" : "Sign out and remove"}
          </button>
          <button type="button" className="button small" onClick={() => setStep("idle")}>
            Cancel
          </button>
        </div>
      ) : (
        <button
          type="button"
          className="button small"
          disabled={step === "working" || status.state === "syncing"}
          onClick={() => void start()}
        >
          {devAuth ? "Remove local data from this device" : "Sign out and remove local data"}
        </button>
      )}
      {devAuth && (
        <p className="muted small">
          Local development mode signs in automatically, so this only clears the device.
        </p>
      )}
    </section>
  );
}

export function OfflineView() {
  const { db, offline, sync } = useSession();
  const online = useOnline();
  const status = useSyncStatus();
  const [rows, setRows] = useState<Row[] | null>(null);
  const [storage, setStorage] = useState<StorageInfo | null>(null);
  const [confirmAll, setConfirmAll] = useState(false);
  const [persistResult, setPersistResult] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const downloads = await offline.downloads();
    const result: Row[] = [];
    for (const download of downloads) {
      result.push({ download, lesson: await db.get("lessons", download.lesson_id) });
    }
    setRows(result.sort((a, b) => b.download.downloaded_at - a.download.downloaded_at));
    setStorage(await storageInfo());
  }, [db, offline]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const total = rows?.reduce((sum, row) => sum + row.download.bytes, 0) ?? 0;
  return (
    <div className="offline-page">
      <div className="page-heading">
        <h1>Offline</h1>
      </div>

      <section className="panel" aria-labelledby="sync-heading">
        <h2 id="sync-heading">Sync</h2>
        <p>{syncDescription(status, online)}</p>
        <button
          type="button"
          className="button small"
          disabled={!online || status.state === "syncing"}
          onClick={() => void sync.sync()}
        >
          <Icon name="sync" size={16} /> Sync now
        </button>
        {status.state === "signed-out" && online && (
          <button
            type="button"
            className="button small primary"
            onClick={() => window.location.reload()}
          >
            Sign in again
          </button>
        )}
        {status.state === "signed-out" && (
          <p className="muted small">
            Your changes are kept on this device and sync after you sign in.
          </p>
        )}
      </section>

      <section className="panel" aria-labelledby="storage-heading">
        <h2 id="storage-heading">Storage on this device</h2>
        <p>
          Downloads: <strong>{formatBytes(total)}</strong> in {rows?.length ?? 0} lesson(s).
          {storage?.usage !== null && storage?.usage !== undefined && (
            <>
              {" "}
              This site uses {formatBytes(storage.usage)}
              {storage.quota !== null && <> of about {formatBytes(storage.quota)} available</>}.
            </>
          )}
        </p>
        <p className="muted">
          {storage?.persisted === true
            ? "The browser has agreed to keep this data unless you remove it."
            : "The browser may remove downloads when the device runs low on space or the app is not used for a while (Safari can do this after a few weeks). Lessons are checked at start-up and missing ones are shown as not downloaded."}
        </p>
        {storage?.persisted !== true && (
          <button
            type="button"
            className="button small"
            onClick={async () => {
              const result = await requestPersistence();
              setPersistResult(
                result === true
                  ? "Granted: the browser will try to keep downloads."
                  : result === false
                    ? "The browser declined. Downloads still work but may be removed."
                    : "This browser does not support persistent storage requests.",
              );
              setStorage(await storageInfo());
            }}
          >
            Ask to keep downloads
          </button>
        )}
        {persistResult !== null && <p role="status">{persistResult}</p>}
      </section>

      <section className="panel" aria-labelledby="downloads-heading">
        <h2 id="downloads-heading">Downloaded lessons</h2>
        {rows === null ? (
          <div className="spinner" aria-hidden="true" />
        ) : rows.length === 0 ? (
          <p className="muted">
            No downloads. Open a lesson and choose <strong>Download</strong> to listen offline.
          </p>
        ) : (
          <>
            <ul className="download-list">
              {rows.map(({ download, lesson }) => (
                <li key={download.lesson_id}>
                  <a href={lessonHref(download.lesson_id)}>{lesson?.title ?? download.lesson_id}</a>
                  <span className="muted">{formatBytes(download.bytes)}</span>
                  <button
                    type="button"
                    className="icon-button small"
                    aria-label={`Remove download of ${lesson?.title ?? "lesson"}`}
                    onClick={async () => {
                      await offline.remove(download.lesson_id);
                      await refresh();
                    }}
                  >
                    <Icon name="trash" size={18} />
                  </button>
                </li>
              ))}
            </ul>
            {confirmAll ? (
              <div className="confirm">
                <p>Remove all downloads from this device? Progress and vocabulary are kept.</p>
                <button
                  type="button"
                  className="button small danger"
                  onClick={async () => {
                    await offline.removeAll();
                    setConfirmAll(false);
                    await refresh();
                  }}
                >
                  Remove all
                </button>
                <button type="button" className="button small" onClick={() => setConfirmAll(false)}>
                  Cancel
                </button>
              </div>
            ) : (
              <button type="button" className="button small" onClick={() => setConfirmAll(true)}>
                Remove all downloads
              </button>
            )}
          </>
        )}
      </section>
      <SignOutPanel />

      <p className="muted small">
        Downloads, progress and vocabulary on this device belong to the signed-in user. If someone
        else signs in on this browser, they are deleted from the device first.
      </p>
    </div>
  );
}
