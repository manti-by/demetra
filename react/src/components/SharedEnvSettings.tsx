import { memo, useCallback } from "react";
import {
  UserEnvironmentEntry,
  getUserEnvironment,
  upsertUserEnvironment,
  deleteUserEnvironment,
} from "../services/api";
import { EnvSettingsModal } from "./EnvSettingsModal";

interface SharedEnvSettingsProps {
  isOpen: boolean;
  onClose: () => void;
}

export const SharedEnvSettings = memo(function SharedEnvSettings({
  isOpen,
  onClose,
}: SharedEnvSettingsProps) {
  const loadEntries = useCallback(() => getUserEnvironment(), []);
  const upsertEntry = useCallback(
    (key: string, value: string, type: "text" | "encrypted", previousKey?: string) =>
      upsertUserEnvironment(key, value, type, previousKey),
    [],
  );
  const deleteEntry = useCallback((key: string) => deleteUserEnvironment(key), []);

  return (
    <EnvSettingsModal<UserEnvironmentEntry>
      isOpen={isOpen}
      onClose={onClose}
      title="Shared Environment"
      emptyMessage="No shared environment variables yet. Add your first one!"
      loadErrorMessage="Failed to load shared environment"
      loadEntries={loadEntries}
      upsertEntry={upsertEntry}
      deleteEntry={deleteEntry}
    />
  );
});
