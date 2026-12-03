import { memo, useCallback } from "react";
import {
  ProjectEnvironmentEntry,
  getProjectEnvironment,
  upsertProjectEnvironment,
  deleteProjectEnvironment,
} from "../services/api";
import { EnvSettingsModal } from "./EnvSettingsModal";

interface EnvSettingsProps {
  isOpen: boolean;
  onClose: () => void;
  projectId: string;
  projectName: string;
}

export const EnvSettings = memo(function EnvSettings({
  isOpen,
  onClose,
  projectId,
  projectName,
}: EnvSettingsProps) {
  const loadEntries = useCallback(
    () => getProjectEnvironment(projectId),
    [projectId],
  );
  const upsertEntry = useCallback(
    (key: string, value: string, type: "text" | "encrypted", previousKey?: string) =>
      upsertProjectEnvironment(projectId, key, value, type, previousKey),
    [projectId],
  );
  const deleteEntry = useCallback(
    (key: string) => deleteProjectEnvironment(projectId, key),
    [projectId],
  );

  return (
    <EnvSettingsModal<ProjectEnvironmentEntry>
      isOpen={isOpen}
      onClose={onClose}
      title={`Environment - ${projectName}`}
      emptyMessage="No environment variables yet. Add your first one!"
      loadErrorMessage="Failed to load environment"
      loadEntries={loadEntries}
      upsertEntry={upsertEntry}
      deleteEntry={deleteEntry}
    />
  );
});
