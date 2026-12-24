import { ALLOWED_ATTACHMENT_TYPES } from '../api/investigate'
import { formatBytes, typeLabel } from '../lib/format'

const INPUT_ID = 'workspace-attachments'

export interface AttachmentPickerProps {
  files: readonly File[]
  disabled?: boolean
  onAdd: (files: File[]) => void
  onRemove: (index: number) => void
}

/**
 * Hidden file input behind a real control so the OS picker opens on click,
 * with each staged file shown as a chip the user can take back off.
 */
export function AttachmentPicker({ files, disabled = false, onAdd, onRemove }: AttachmentPickerProps) {
  function handleChange(event: React.ChangeEvent<HTMLInputElement>) {
    const chosen = Array.from(event.target.files ?? [])
    event.target.value = ''
    if (chosen.length > 0) onAdd(chosen)
  }

  return (
    <div className="attachment-picker">
      <input
        id={INPUT_ID}
        className="attachment-input"
        type="file"
        multiple
        aria-label="Attach files"
        accept={ALLOWED_ATTACHMENT_TYPES.join(',')}
        disabled={disabled}
        onChange={handleChange}
      />
      <label className="attach-control" htmlFor={INPUT_ID}>
        Attach files
      </label>

      {files.length > 0 && (
        <ul className="attachment-list">
          {files.map((file, index) => (
            <li className="attachment-chip" key={`${file.name}-${index}`}>
              <span className="attachment-name">{file.name}</span>
              <span className="attachment-meta">
                {typeLabel(file.type)} · {formatBytes(file.size)}
              </span>
              <button
                type="button"
                className="attachment-remove"
                aria-label={`Remove ${file.name}`}
                disabled={disabled}
                onClick={() => onRemove(index)}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
