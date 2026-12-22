import { useEffect, useRef, useState } from "react";
import { Box, Check, ChevronDown, CircuitBoard, Code2 } from "lucide-react";

export const SYSTEM_DESIGN_ITEMS = Object.freeze([
  { id: "connections", label: "Schematic", icon: CircuitBoard },
  { id: "virtual_prototype", label: "Virtual Prototype", icon: Box },
  { id: "software_workspace", label: "Software Workspace", icon: Code2 },
]);

export function nextMenuIndex(currentIndex, key, itemCount) {
  if (!itemCount) return -1;
  if (key === "ArrowDown") return (currentIndex + 1 + itemCount) % itemCount;
  if (key === "ArrowUp") return (currentIndex - 1 + itemCount) % itemCount;
  if (key === "Home") return 0;
  if (key === "End") return itemCount - 1;
  return currentIndex;
}

export default function WorkspaceNavigation({ currentSection, onSectionChange, className = "mode-switch mode-switch-three", compact = false }) {
  const [open, setOpen] = useState(false);
  const [focusedIndex, setFocusedIndex] = useState(-1);
  const rootRef = useRef(null);
  const closeTimerRef = useRef(null);
  const openTimerRef = useRef(null);
  const itemRefs = useRef([]);
  const systemDesignActive = ["connections", "virtual_prototype", "software_workspace"].includes(currentSection);

  const clearTimers = () => {
    window.clearTimeout(closeTimerRef.current);
    window.clearTimeout(openTimerRef.current);
  };

  const scheduleOpen = () => {
    clearTimers();
    openTimerRef.current = window.setTimeout(() => setOpen(true), 120);
  };

  const scheduleClose = () => {
    clearTimers();
    closeTimerRef.current = window.setTimeout(() => {
      setOpen(false);
      setFocusedIndex(-1);
    }, 180);
  };

  const choose = (id) => {
    onSectionChange?.(id);
    setOpen(false);
    setFocusedIndex(-1);
  };

  useEffect(() => {
    const onPointerDown = (event) => {
      if (rootRef.current && !rootRef.current.contains(event.target)) setOpen(false);
    };
    const onKeyDown = (event) => {
      if (event.key === "Escape") {
        setOpen(false);
        setFocusedIndex(-1);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
      clearTimers();
    };
  }, []);

  useEffect(() => {
    if (focusedIndex >= 0) itemRefs.current[focusedIndex]?.focus();
  }, [focusedIndex]);

  const onSystemKeyDown = (event) => {
    if (["Enter", " ", "ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      setOpen(true);
      setFocusedIndex(event.key === "ArrowUp" ? SYSTEM_DESIGN_ITEMS.length - 1 : 0);
    }
  };

  const onItemKeyDown = (event, index) => {
    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      setFocusedIndex(nextMenuIndex(index, event.key, SYSTEM_DESIGN_ITEMS.length));
    } else if (event.key === "Escape") {
      event.preventDefault();
      setOpen(false);
      setFocusedIndex(-1);
      rootRef.current?.querySelector(".system-design-trigger")?.focus();
    } else if (event.key === "Tab") {
      setOpen(false);
    }
  };

  const navigationClassName = ["mode-switch", className, "workspace-primary-navigation", compact ? "is-compact" : ""].filter(Boolean).join(" ");

  return (
    <nav className={navigationClassName} aria-label="Maverick workspace sections" onPointerDown={(event) => event.stopPropagation()} onClick={(event) => event.stopPropagation()}>
      <button type="button" className={currentSection === "chat" ? "active" : ""} aria-current={currentSection === "chat" ? "page" : undefined} onClick={() => choose("chat")}>Chat</button>
      <button type="button" className={currentSection === "architecture" ? "active" : ""} aria-current={currentSection === "architecture" ? "page" : undefined} onClick={() => choose("architecture")}>Architecture</button>
      <div ref={rootRef} className={`system-design-nav ${open ? "open" : ""}`} onPointerEnter={scheduleOpen} onPointerLeave={scheduleClose}>
        <button
          type="button"
          className={`system-design-trigger ${systemDesignActive ? "active" : ""}`}
          aria-expanded={open}
          aria-haspopup="menu"
          aria-current={systemDesignActive ? "page" : undefined}
          onClick={() => setOpen((value) => !value)}
          onKeyDown={onSystemKeyDown}
        >
          <span>System Design</span><ChevronDown size={14} />
        </button>
        {open ? (
          <div className="system-design-menu" role="menu" aria-label="System Design">
            {SYSTEM_DESIGN_ITEMS.map((item, index) => {
              const Icon = item.icon;
              const active = currentSection === item.id;
              return (
                <button
                  key={item.id}
                  ref={(element) => { itemRefs.current[index] = element; }}
                  type="button"
                  role="menuitem"
                  className={active ? "active" : ""}
                  tabIndex={focusedIndex === index ? 0 : -1}
                  onClick={() => choose(item.id)}
                  onKeyDown={(event) => onItemKeyDown(event, index)}
                  onPointerEnter={() => setFocusedIndex(index)}
                >
                  <Icon size={15} /><span>{item.label}</span>{active ? <Check size={14} /> : null}
                </button>
              );
            })}
          </div>
        ) : null}
      </div>
    </nav>
  );
}
