import { useState, useCallback, useEffect, useMemo, useRef } from "react";
import { EnvFileUploadButton } from "./EnvFileUploadButton";
import { EnvSettingsForm, EMPTY_DRAFT, type EnvDraft } from "./EnvSettingsForm";
import { Loader } from "./Loader";
import { isSensitiveKey, validateEnvKey, type EnvFileEntry } from "../utils/envFile";

export interface EnvEntry {
  id: string;
  key: string;
  value: string;
  type: "text" | "encrypted";
}

interface EnvSettingsModalProps<E extends EnvEntry> {
  isOpen: boolean;
  onClose: () => void;
  title: string;
  emptyMessage: string;
  loadErrorMessage: string;
  loadEntries: () => Promise<E[]>;
  upsertEntry: (
    key: string,
    value: string,
    type: "text" | "encrypted",
    previousKey?: string,
  ) => Promise<E>;
  deleteEntry: (key: string) => Promise<void>;
}

const CloseIcon = () => (
  <svg
    width="20"
    height="20"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
  >
    <line x1="18" y1="6" x2="6" y2="18" />
    <line x1="6" y1="6" x2="18" y2="18" />
  </svg>
);

const TrashIcon = () => (
  <svg
    width="16"
    height="16"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
  >
    <polyline points="3,6 5,6 21,6" />
    <path d="M19,6v14a2,2 0 0,1-2,2H7a2,2 0 0,1-2-2V6m3,0V4a2,2 0 0,1,2-2h4a2,2 0 0,1,2 2v2" />
  </svg>
);

const PencilIcon = () => (
  <svg
    width="16"
    height="16"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
  >
    <path d="M17 3a2.8 2.8 0 0 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z" />
  </svg>
);

function formatValue(entry: EnvEntry): string {
  if (!entry.value) {
    return "(empty)";
  }
  if (entry.type === "encrypted") {
    return "••••••••";
  }
  return entry.value;
}

function sortByKey<T extends { key: string }>(entries: T[]): T[] {
  return [...entries].sort((a, b) => a.key.localeCompare(b.key));
}

function draftValueFor(entry: EnvEntry): string {
  const isMasked = entry.value === "********" || isSensitiveKey(entry.key);
  return entry.type === "encrypted" || isMasked ? "" : entry.value;
}

function sameEntries<E extends EnvEntry>(left: E[], right: E[]): boolean {
  return (
    left.length === right.length &&
    left.every((entry, index) => {
      const other = right[index];
      return (
        entry.id === other.id &&
        entry.key === other.key &&
        entry.value === other.value &&
        entry.type === other.type
      );
    })
  );
}

function mergeByKey<E extends { key: string }>(entries: E[], entry: E): E[] {
  const index = entries.findIndex((existing) => existing.key === entry.key);
  const next = entries.slice();
  if (index === -1) {
    next.push(entry);
  } else {
    next[index] = entry;
  }
  return sortByKey(next);
}

export function EnvSettingsModal<E extends EnvEntry>({
  isOpen,
  onClose,
  title,
  emptyMessage,
  loadErrorMessage,
  loadEntries,
  upsertEntry,
  deleteEntry,
}: EnvSettingsModalProps<E>) {
  const [entries, setEntries] = useState<E[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [draft, setDraft] = useState<EnvDraft>(EMPTY_DRAFT);
  const [focused, setFocused] = useState(false);

  const sortedEntries = useMemo(() => sortByKey(entries), [entries]);

  const editingEntry = useMemo(
    () =>
      draft.editingKey === null
        ? null
        : entries.find((entry) => entry.key === draft.editingKey) ?? null,
    [draft.editingKey, entries],
  );

  const isDirty = useMemo(() => {
    if (editingEntry === null) {
      return draft.key !== "" || draft.value !== "" || draft.encrypted;
    }
    return (
      draft.key !== editingEntry.key ||
      draft.value !== draftValueFor(editingEntry) ||
      draft.encrypted !== (editingEntry.type === "encrypted")
    );
  }, [draft, editingEntry]);

  const pendingSnapshotRef = useRef<E[] | null>(null);
  const requestSeqRef = useRef(0);
  const loadedRef = useRef(false);
  const guardRef = useRef(false);
  const hasOpenedRef = useRef(false);

  useEffect(() => {
    guardRef.current = isDirty || focused;
  }, [isDirty, focused]);

  const fetchEnvironment = useCallback(async () => {
    const seq = ++requestSeqRef.current;
    if (!loadedRef.current) {
      setLoading(true);
    }
    try {
      const data = await loadEntries();
      if (seq !== requestSeqRef.current) {
        return;
      }
      const snapshot = sortByKey(data);
      if (guardRef.current) {
        pendingSnapshotRef.current = snapshot;
        return;
      }
      pendingSnapshotRef.current = null;
      setEntries((prev) => (sameEntries(prev, snapshot) ? prev : snapshot));
      setError(null);
    } catch (e) {
      if (seq !== requestSeqRef.current) {
        return;
      }
      setError(e instanceof Error ? e.message : loadErrorMessage);
    } finally {
      if (seq === requestSeqRef.current) {
        loadedRef.current = true;
        setLoading(false);
      }
    }
  }, [loadEntries, loadErrorMessage]);

  const fetchEnvironmentRef = useRef(fetchEnvironment);

  useEffect(() => {
    fetchEnvironmentRef.current = fetchEnvironment;
  }, [fetchEnvironment]);

  useEffect(() => {
    if (!isOpen) {
      pendingSnapshotRef.current = null;
      hasOpenedRef.current = false;
      return;
    }
    if (!hasOpenedRef.current) {
      hasOpenedRef.current = true;
      setDraft(EMPTY_DRAFT);
      setError(null);
    }
    fetchEnvironmentRef.current();
  }, [isOpen, loadEntries]);

  const beginMutation = useCallback(() => {
    requestSeqRef.current += 1;
    const pending = pendingSnapshotRef.current;
    pendingSnapshotRef.current = null;
    if (pending !== null) {
      setEntries(pending);
    }
  }, []);

  const reconcileSnapshot = useCallback(() => {
    const pending = pendingSnapshotRef.current;
    if (pending === null) return;
    pendingSnapshotRef.current = null;
    setEntries(pending);
  }, []);

  const updateDraft = useCallback((patch: Partial<EnvDraft>) => {
    setDraft((prev) => ({ ...prev, ...patch }));
  }, []);

  const beginEdit = useCallback((entry: E) => {
    setDraft({
      key: entry.key,
      value: draftValueFor(entry),
      encrypted: entry.type === "encrypted",
      editingKey: entry.key,
    });
    setError(null);
  }, []);

  const cancelEdit = useCallback(() => {
    setDraft(EMPTY_DRAFT);
    setError(null);
  }, []);

  const handleAddEntry = useCallback(async () => {
    const key = draft.key.trim();
    const validationError = validateEnvKey(key);
    if (validationError) {
      setError(validationError);
      return;
    }
    if (entries.some((entry) => entry.key === key)) {
      setError(`Environment key "${key}" already exists`);
      return;
    }
    if (draft.encrypted && !draft.value.trim()) {
      setError("Encrypted value cannot be empty");
      return;
    }

    setSaving(true);
    setError(null);
    try {
      const entry = await upsertEntry(
        key,
        draft.value,
        draft.encrypted ? "encrypted" : "text",
      );
      beginMutation();
      setEntries((prev) => mergeByKey(prev, entry));
      setDraft(EMPTY_DRAFT);
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "Failed to add environment variable",
      );
    } finally {
      setSaving(false);
    }
  }, [draft, entries, upsertEntry, beginMutation]);

  const handleSaveEdit = useCallback(async () => {
    const editingKey = draft.editingKey;
    if (editingKey === null) return;
    const key = draft.key.trim();
    const validationError = validateEnvKey(key);
    if (validationError) {
      setError(validationError);
      return;
    }
    if (entries.some((entry) => entry.key === key && entry.key !== editingKey)) {
      setError(`Environment key "${key}" already exists`);
      return;
    }
    const persisted = entries.find((entry) => entry.key === editingKey);
    if (persisted?.type === "encrypted" && !draft.encrypted && !draft.value.trim()) {
      setError("Enter a value to disable encryption");
      return;
    }
    if (persisted && draft.encrypted && !draft.value.trim() && persisted.type !== "encrypted") {
      setError("Enter a value when converting to encrypted");
      return;
    }
    const isMaskedText =
      persisted?.type === "text" &&
      (persisted.value === "********" || isSensitiveKey(persisted.key));
    if (isMaskedText && !draft.value.trim()) {
      setError("Enter a value for sensitive keys");
      return;
    }

    setSaving(true);
    setError(null);
    try {
      const entry = await upsertEntry(
        key,
        draft.value,
        draft.encrypted ? "encrypted" : "text",
        editingKey,
      );
      beginMutation();
      setEntries((prev) =>
        mergeByKey(
          prev.filter((existing) => existing.key !== editingKey),
          entry,
        ),
      );
      setDraft(EMPTY_DRAFT);
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "Failed to save environment variable",
      );
    } finally {
      setSaving(false);
    }
  }, [draft, entries, upsertEntry, beginMutation]);

  const handleSubmit = useCallback(() => {
    if (draft.editingKey === null) {
      void handleAddEntry();
    } else {
      void handleSaveEdit();
    }
  }, [draft.editingKey, handleAddEntry, handleSaveEdit]);

  const handleUpload = useCallback(
    async (fileEntries: EnvFileEntry[]) => {
      beginMutation();
      setSaving(true);
      setError(null);
      let upsertedCount = 0;
      try {
        for (const fileEntry of fileEntries) {
          const validationError = validateEnvKey(fileEntry.key);
          if (validationError) {
            const message = validationError;
            if (upsertedCount > 0) {
              setError(`Import partially completed: ${message}`);
            } else {
              setError(message);
            }
            break;
          }
          try {
            const entry = await upsertEntry(
              fileEntry.key,
              fileEntry.value,
              isSensitiveKey(fileEntry.key) ? "encrypted" : "text",
            );
            setEntries((prev) => mergeByKey(prev, entry));
            upsertedCount += 1;
          } catch (e) {
            const message =
              e instanceof Error
                ? e.message
                : "Failed to import environment variables";
            if (upsertedCount > 0) {
              setError(`Import partially completed: ${message}`);
            } else {
              setError(message);
            }
            break;
          }
        }
      } finally {
        setSaving(false);
      }
    },
    [upsertEntry, beginMutation],
  );

  const handleDeleteEntry = useCallback(
    async (key: string) => {
      setSaving(true);
      setError(null);
      beginMutation();
      try {
        await deleteEntry(key);
        setEntries((prev) => prev.filter((entry) => entry.key !== key));
        if (draft.editingKey === key) {
          cancelEdit();
        }
      } catch (e) {
        setError(
          e instanceof Error
            ? e.message
            : "Failed to delete environment variable",
        );
      } finally {
        setSaving(false);
      }
    },
    [deleteEntry, draft.editingKey, cancelEdit, beginMutation],
  );

  const handleClose = useCallback(() => {
    reconcileSnapshot();
    onClose();
  }, [reconcileSnapshot, onClose]);

  if (!isOpen) return null;

  return (
    <div className="modal-overlay" onClick={handleClose}>
      <div className="modal-content" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2>{title}</h2>
          <button className="modal-close" onClick={handleClose} aria-label="Close">
            <CloseIcon />
          </button>
        </div>
        <div className="modal-body">
          <p className="env-help-text">
            User-shared env is applied to all your projects. Project env
            overrides user-shared on key conflict.
          </p>
          {error && <div className="settings-error">{error}</div>}

          {loading ? (
            <Loader size={36} />
          ) : (
            <>
              <div className="env-list">
                {sortedEntries.length === 0 ? (
                  <p className="empty-message">{emptyMessage}</p>
                ) : (
                  sortedEntries.map((entry) => (
                    <div
                      key={entry.key}
                      className={`env-row${draft.editingKey === entry.key ? " editing" : ""}`}
                    >
                      <div className="env-row-main">
                        <span className="env-key">{entry.key}</span>
                        <span className={`env-type env-type-${entry.type}`}>
                          {entry.type}
                        </span>
                        <div className="env-row-actions">
                          <button
                            className="btn-icon edit-env"
                            onClick={() => beginEdit(entry)}
                            aria-label={`Edit ${entry.key}`}
                            disabled={saving}
                          >
                            <PencilIcon />
                          </button>
                          <button
                            className="btn-icon delete-env"
                            onClick={() => handleDeleteEntry(entry.key)}
                            aria-label={`Delete ${entry.key}`}
                            disabled={saving}
                          >
                            <TrashIcon />
                          </button>
                        </div>
                      </div>
                      <div className="env-value">{formatValue(entry)}</div>
                    </div>
                  ))
                )}
              </div>

              <EnvSettingsForm
                draft={draft}
                editingType={editingEntry?.type ?? null}
                saving={saving}
                onChange={updateDraft}
                onFocusChange={setFocused}
                onSubmit={handleSubmit}
                onCancel={cancelEdit}
              />

              <div className="env-upload-row">
                <EnvFileUploadButton onParsed={handleUpload} onError={setError} />
              </div>
            </>
          )}
        </div>
        <div className="modal-footer">
          <button className="btn-secondary" onClick={handleClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
}
