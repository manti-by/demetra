import { useCallback } from "react";
import { Loader } from "./Loader";

export interface EnvDraft {
  key: string;
  value: string;
  encrypted: boolean;
  editingKey: string | null;
}

export const EMPTY_DRAFT: EnvDraft = {
  key: "",
  value: "",
  encrypted: false,
  editingKey: null,
};

interface EnvSettingsFormProps {
  draft: EnvDraft;
  editingType: "text" | "encrypted" | null;
  saving: boolean;
  onChange: (patch: Partial<EnvDraft>) => void;
  onFocusChange: (focused: boolean) => void;
  onSubmit: () => void;
  onCancel: () => void;
}

export function EnvSettingsForm({
  draft,
  editingType,
  saving,
  onChange,
  onFocusChange,
  onSubmit,
  onCancel,
}: EnvSettingsFormProps) {
  const isEditing = draft.editingKey !== null;
  const canKeepValue = editingType === "encrypted";
  const valuePlaceholder =
    isEditing && draft.encrypted && canKeepValue
      ? "leave blank to keep current value"
      : "Value";

  const handleBlur = useCallback(
    (event: React.FocusEvent<HTMLDivElement>) => {
      if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
        onFocusChange(false);
      }
    },
    [onFocusChange],
  );

  return (
    <div className={`env-form-wrapper${isEditing ? " editing" : ""}`}>
      {isEditing && (
        <div className="env-form-editing-label">Editing {draft.editingKey}</div>
      )}
      <div
        className="env-form"
        onFocus={() => onFocusChange(true)}
        onBlur={handleBlur}
      >
        <input
          type="text"
          placeholder="Key"
          value={draft.key}
          onChange={(e) => onChange({ key: e.target.value })}
          className="form-input env-key-input"
        />
        <input
          type={draft.encrypted ? "password" : "text"}
          placeholder={valuePlaceholder}
          value={draft.value}
          onChange={(e) => onChange({ value: e.target.value })}
          className="form-input env-value-input"
        />
        <label className="env-encrypted-label">
          <input
            type="checkbox"
            checked={draft.encrypted}
            onChange={(e) => onChange({ encrypted: e.target.checked })}
          />
          Encrypted
        </label>
        {isEditing ? (
          <>
            <button
              className="btn-primary"
              onClick={onSubmit}
              disabled={saving || !draft.key.trim()}
            >
              {saving ? <Loader size={18} /> : "Save"}
            </button>
            <button
              className="btn-secondary"
              onClick={onCancel}
              disabled={saving}
            >
              Cancel
            </button>
          </>
        ) : (
          <button
            className="btn-primary"
            onClick={onSubmit}
            disabled={saving || !draft.key.trim()}
          >
            {saving ? <Loader size={18} /> : "Add"}
          </button>
        )}
      </div>
    </div>
  );
}
