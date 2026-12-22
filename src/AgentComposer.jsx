import { useEffect, useRef } from "react";
import { ArrowUp, FileText, Square, X } from "lucide-react";
import AttachmentPicker from "./AttachmentPicker";

function attachmentLabel(attachment) {
  if (attachment?.page_count) return `${attachment.page_count}p`;
  const bytes = Number(attachment?.size_bytes) || 0;
  if (!bytes) return "PDF";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export default function AgentComposer({
  value = "",
  onChange,
  onSubmit,
  placeholder = "Ask Maverick",
  attachments = [],
  onAttachmentsChange,
  attachmentScope = "chat",
  attachmentOwnerId = "",
  disabled = false,
  busy = false,
  onStop,
  ariaLabel = "Message Maverick",
  className = "",
  inputRef = null,
}) {
  const internalTextareaRef = useRef(null);
  const textareaRef = inputRef || internalTextareaRef;
  const safeAttachments = Array.isArray(attachments) ? attachments : [];

  useEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.style.height = "0px";
    textarea.style.height = `${Math.min(132, Math.max(28, textarea.scrollHeight))}px`;
  }, [value]);

  const removeAttachment = (attachmentId) => {
    onAttachmentsChange?.(
      safeAttachments.filter((attachment) => attachment?.attachment_id !== attachmentId),
    );
  };

  const submit = (event) => {
    event?.preventDefault?.();
    if (disabled || busy || !String(value || "").trim()) return;
    onSubmit?.();
  };

  return (
    <form className={`gpt-agent-composer ${className}`.trim()} onSubmit={submit}>
      {safeAttachments.length ? (
        <div className="gpt-agent-composer-files" aria-label="Attached PDF datasheets">
          {safeAttachments.map((attachment) => (
            <div className="gpt-agent-file-chip" key={attachment.attachment_id} title={attachment.filename}>
              <FileText size={14} />
              <span>
                <strong>{attachment.filename || "Datasheet.pdf"}</strong>
                <em>{attachmentLabel(attachment)}</em>
              </span>
              <button
                type="button"
                onClick={() => removeAttachment(attachment.attachment_id)}
                disabled={disabled || busy}
                aria-label={`Remove ${attachment.filename || "attachment"}`}
              >
                <X size={13} />
              </button>
            </div>
          ))}
        </div>
      ) : null}

      <div className="gpt-agent-composer-row">
        <AttachmentPicker
          attachments={safeAttachments}
          onChange={onAttachmentsChange}
          scope={attachmentScope}
          ownerId={attachmentOwnerId}
          disabled={disabled || busy}
          compact
          showList={false}
          label="Add PDF"
        />
        <textarea
          ref={textareaRef}
          rows={1}
          value={value}
          onChange={(event) => onChange?.(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              submit(event);
            }
          }}
          placeholder={placeholder}
          disabled={disabled}
          aria-label={ariaLabel}
        />
        {busy && onStop ? (
          <button type="button" className="gpt-agent-send-button is-stop" onClick={onStop} aria-label="Stop thinking" title="Stop thinking">
            <Square size={13} fill="currentColor" />
          </button>
        ) : (
          <button type="submit" className="gpt-agent-send-button" disabled={disabled || busy || !String(value || "").trim()} aria-label="Send message">
            <ArrowUp size={18} />
          </button>
        )}
      </div>
    </form>
  );
}
