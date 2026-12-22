import { useEffect, useMemo, useRef, useState } from "react";
import {
  Cable,
  CircuitBoard,
  LogOut,
  MessageSquare,
  MoreHorizontal,
  Pencil,
  Settings,
  Trash2,
  Unlink,
  UserRound,
  X,
} from "lucide-react";

export function WorkspaceSectionBadge({ sections, compact = false, className = "" }) {
  const normalized = {
    chat: Boolean(sections?.chat),
    architecture: Boolean(sections?.architecture),
    connections: Boolean(sections?.connections),
  };
  const count = Object.values(normalized).filter(Boolean).length;
  if (!count) return null;

  return (
    <span
      className={`workspace-section-badge ${compact ? "is-compact" : ""} ${className}`.trim()}
      title={`Connected across ${count} Maverick section${count === 1 ? "" : "s"}`}
      aria-label={`Connected across ${count} Maverick section${count === 1 ? "" : "s"}`}
    >
      <span className={normalized.chat ? "active" : ""}><MessageSquare size={compact ? 10 : 11} /></span>
      <span className={normalized.architecture ? "active" : ""}><CircuitBoard size={compact ? 10 : 11} /></span>
      <span className={normalized.connections ? "active" : ""}><Cable size={compact ? 10 : 11} /></span>
      <strong>{count}</strong>
    </span>
  );
}

export function ItemActionsMenu({
  label = "item",
  onRename,
  onDelete,
  onDelink,
  canDelink = false,
  disabled = false,
  align = "right",
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);
  const triggerRef = useRef(null);
  const [menuPosition, setMenuPosition] = useState(null);

  useEffect(() => {
    if (!open) return undefined;
    const close = (event) => {
      if (!rootRef.current?.contains(event.target)) setOpen(false);
    };
    const closeOnEscape = (event) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", close);
    window.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", close);
      window.removeEventListener("keydown", closeOnEscape);
    };
  }, [open]);

  const run = (callback) => {
    setOpen(false);
    callback?.();
  };

  const toggleMenu = () => {
    if (open) {
      setOpen(false);
      return;
    }
    const rect = triggerRef.current?.getBoundingClientRect();
    if (rect) {
      const menuWidth = 164;
      const menuHeight = canDelink ? 126 : 88;
      const gap = 6;
      const top =
        rect.bottom + gap + menuHeight <= window.innerHeight
          ? rect.bottom + gap
          : Math.max(8, rect.top - menuHeight - gap);
      const preferredLeft = align === "left" ? rect.left : rect.right - menuWidth;
      const left = Math.min(
        window.innerWidth - menuWidth - 8,
        Math.max(8, preferredLeft),
      );
      setMenuPosition({ top, left });
    }
    setOpen(true);
  };

  return (
    <div
      ref={rootRef}
      className={`workspace-item-actions align-${align}`}
      onPointerDown={(event) => event.stopPropagation()}
      onClick={(event) => event.stopPropagation()}
    >
      <button
        ref={triggerRef}
        type="button"
        className="workspace-item-actions-trigger"
        onClick={toggleMenu}
        aria-label={`More actions for ${label}`}
        aria-expanded={open}
        disabled={disabled}
      >
        <MoreHorizontal size={16} />
      </button>

      {open ? (
        <div
          className="workspace-item-actions-menu"
          role="menu"
          style={menuPosition || undefined}
        >
          <button type="button" role="menuitem" onClick={() => run(onRename)}>
            <Pencil size={14} />
            Rename
          </button>
          {canDelink ? (
            <button type="button" role="menuitem" onClick={() => run(onDelink)}>
              <Unlink size={14} />
              Delink
            </button>
          ) : null}
          <button type="button" role="menuitem" className="is-destructive" onClick={() => run(onDelete)}>
            <Trash2 size={14} />
            Delete
          </button>
        </div>
      ) : null}
    </div>
  );
}

export function ConfirmDialog({
  open,
  title = "Delete this item?",
  description = "This action cannot be undone.",
  confirmLabel = "Delete",
  cancelLabel = "Cancel",
  destructive = true,
  onConfirm,
  onCancel,
}) {
  const confirmRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const onKeyDown = (event) => {
      if (event.key === "Escape") onCancel?.();
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) onConfirm?.();
    };
    window.addEventListener("keydown", onKeyDown);
    requestAnimationFrame(() => confirmRef.current?.focus());
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onCancel, onConfirm]);

  if (!open) return null;

  return (
    <div
      className="workspace-confirm-backdrop"
      role="presentation"
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) onCancel?.();
      }}
    >
      <section className="workspace-confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="workspace-confirm-title">
        <button type="button" className="workspace-confirm-close" onClick={onCancel} aria-label="Close dialog">
          <X size={17} />
        </button>
        <div className={`workspace-confirm-icon ${destructive ? "is-destructive" : ""}`}>
          <CircuitBoard size={19} />
        </div>
        <h2 id="workspace-confirm-title">{title}</h2>
        <p>{description}</p>
        <div className="workspace-confirm-actions">
          <button type="button" className="secondary" onClick={onCancel}>{cancelLabel}</button>
          <button
            ref={confirmRef}
            type="button"
            className={destructive ? "destructive" : "primary"}
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </section>
    </div>
  );
}

export function TextInputDialog({
  open,
  title = "Rename",
  description = "Choose a new name.",
  initialValue = "",
  confirmLabel = "Save",
  onConfirm,
  onCancel,
}) {
  const [value, setValue] = useState(initialValue);
  const inputRef = useRef(null);

  useEffect(() => {
    if (!open) return;
    setValue(initialValue);
    requestAnimationFrame(() => {
      inputRef.current?.focus();
      inputRef.current?.select();
    });
  }, [open, initialValue]);

  if (!open) return null;

  const submit = (event) => {
    event.preventDefault();
    const next = value.trim();
    if (next) onConfirm?.(next);
  };

  return (
    <div
      className="workspace-confirm-backdrop"
      role="presentation"
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) onCancel?.();
      }}
    >
      <form className="workspace-confirm-dialog workspace-rename-dialog" onSubmit={submit} role="dialog" aria-modal="true">
        <button type="button" className="workspace-confirm-close" onClick={onCancel} aria-label="Close dialog">
          <X size={17} />
        </button>
        <div className="workspace-confirm-icon"><Pencil size={18} /></div>
        <h2>{title}</h2>
        <p>{description}</p>
        <input
          ref={inputRef}
          value={value}
          onChange={(event) => setValue(event.target.value)}
          maxLength={90}
          aria-label="New name"
        />
        <div className="workspace-confirm-actions">
          <button type="button" className="secondary" onClick={onCancel}>Cancel</button>
          <button type="submit" className="primary" disabled={!value.trim()}>{confirmLabel}</button>
        </div>
      </form>
    </div>
  );
}

export function WorkspaceAccount({ className = "", projectCount = 0 }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);
  const initials = useMemo(() => "JS", []);

  useEffect(() => {
    if (!open) return undefined;
    const close = (event) => {
      if (!rootRef.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [open]);

  return (
    <div ref={rootRef} className={`workspace-account ${className}`.trim()}>
      {open ? (
        <div className="workspace-account-popover">
          <div className="workspace-account-popover-heading">
            <span>{initials}</span>
            <div>
              <strong>Jim Shivak</strong>
              <small>Personal workspace</small>
            </div>
          </div>
          <button type="button" onClick={() => setOpen(false)}>
            <Settings size={15} />
            Workspace settings
          </button>
          <button type="button" onClick={() => setOpen(false)}>
            <UserRound size={15} />
            {projectCount} saved project{projectCount === 1 ? "" : "s"}
          </button>
          <div className="workspace-account-popover-note">Projects are stored locally in this browser.</div>
          <button type="button" className="muted" onClick={() => setOpen(false)}>
            <LogOut size={15} />
            Close menu
          </button>
        </div>
      ) : null}

      <button type="button" className="workspace-account-trigger" onClick={() => setOpen((value) => !value)} aria-expanded={open}>
        <span className="workspace-account-avatar">{initials}</span>
        <span className="workspace-account-copy">
          <strong>Jim Shivak</strong>
          <small>Personal workspace</small>
        </span>
        <span className="workspace-account-more">•••</span>
      </button>
    </div>
  );
}
