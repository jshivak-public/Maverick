import { useRef, useState } from "react";
import { FileText, LoaderCircle, Paperclip, Plus, X } from "lucide-react";
import { apiFetch, apiUrl } from "./apiConfig";

function formatBytes(value) {
  const bytes = Number(value) || 0;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export default function AttachmentPicker({
  attachments = [],
  onChange,
  scope = "chat",
  ownerId = "",
  disabled = false,
  compact = false,
  label = "Attach PDF",
  showList = true,
}) {
  const inputRef = useRef(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const safeAttachments = Array.isArray(attachments) ? attachments : [];

  const chooseFiles = () => {
    if (disabled || uploading) return;
    inputRef.current?.click();
  };

  const uploadFiles = async (event) => {
    const files = Array.from(event.target.files || []);
    event.target.value = "";
    if (!files.length) return;
    setUploading(true);
    setError("");
    const next = [...safeAttachments];
    try {
      for (const file of files) {
        if (file.type !== "application/pdf" && !file.name.toLowerCase().endsWith(".pdf")) {
          throw new Error(`${file.name} is not a PDF.`);
        }
        const form = new FormData();
        form.append("file", file);
        form.append("scope", scope);
        if (ownerId) form.append("owner_id", ownerId);
        const response = await apiFetch(apiUrl("api/documents/upload"), {
          method: "POST",
          body: form,
        });
        const payload = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(payload?.error || `Upload failed (HTTP ${response.status}).`);
        }
        const attachment = payload?.attachment;
        if (attachment?.attachment_id && !next.some((item) => item.attachment_id === attachment.attachment_id)) {
          next.push({ ...attachment, evidence_record: payload?.evidence_record || null });
        }
      }
      onChange?.(next);
    } catch (uploadError) {
      setError(uploadError?.message || "The PDF could not be uploaded.");
    } finally {
      setUploading(false);
    }
  };

  const removeAttachment = (attachmentId) => {
    onChange?.(safeAttachments.filter((item) => item?.attachment_id !== attachmentId));
  };

  return (
    <div className={`attachment-picker ${compact ? "is-compact" : ""}`}>
      <input
        ref={inputRef}
        className="attachment-picker-input"
        type="file"
        accept="application/pdf,.pdf"
        multiple
        onChange={uploadFiles}
        disabled={disabled || uploading}
      />
      <button
        type="button"
        className="attachment-picker-button"
        onClick={chooseFiles}
        disabled={disabled || uploading}
        title="Attach one or more PDF datasheets"
        aria-label={label}
      >
        {uploading ? <LoaderCircle size={16} className="spin" /> : compact ? <Plus size={18} /> : <Paperclip size={16} />}
        {!compact ? <span>{uploading ? "Uploading…" : label}</span> : null}
      </button>
      {showList && safeAttachments.length ? (
        <div className="attachment-picker-list" aria-label="Attached documents">
          {safeAttachments.map((attachment) => (
            <div className="attachment-chip" key={attachment.attachment_id} title={attachment.filename}>
              <FileText size={13} />
              <span>{attachment.filename || "PDF"}</span>
              <em>{attachment.page_count ? `${attachment.page_count}p` : formatBytes(attachment.size_bytes)}</em>
              <button
                type="button"
                onClick={() => removeAttachment(attachment.attachment_id)}
                disabled={disabled || uploading}
                aria-label={`Remove ${attachment.filename || "attachment"}`}
              >
                <X size={12} />
              </button>
            </div>
          ))}
        </div>
      ) : null}
      {error ? <p className="attachment-picker-error">{error}</p> : null}
    </div>
  );
}
