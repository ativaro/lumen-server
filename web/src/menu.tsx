import { useLayoutEffect, useRef, type ReactNode } from "react";
import "./menu.css";

export type MenuTarget = { id: string; opener: HTMLElement; x: number; y: number };
/** A menu below `opener`, for callers without a pointer position. */
export function menuBelow(id: string, opener: HTMLElement): MenuTarget {
  const rect = opener.getBoundingClientRect();
  return { id, opener, x: rect.left, y: rect.bottom + 6 };
}

export function Menu({ target, close, label, children }: { target: MenuTarget; close: () => void; label: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const node = ref.current!;
    target.opener.focus({ preventScroll: true });
    node.showPopover();
    const position = () => {
      const rect = node.getBoundingClientRect();
      node.style.left = Math.max(8, Math.min(target.x, innerWidth - rect.width - 8)) + "px";
      node.style.top = Math.max(8, Math.min(target.y, innerHeight - rect.height - 8)) + "px";
    };
    const observer = new ResizeObserver(position); observer.observe(node);
    position(); window.addEventListener("resize", position);
    node.querySelector<HTMLElement>('[role^="menuitem"]:not(:disabled)')?.focus();
    return () => { observer.disconnect(); window.removeEventListener("resize", position); if (node.matches(":popover-open")) node.hidePopover(); };
  }, [target]);
  return <div ref={ref} popover="auto" className="lf-menu" role="menu" aria-label={label}
    onToggle={event => { if (event.target === event.currentTarget && event.newState === "closed") close(); }}
    onClick={event => { if ((event.target as HTMLElement).closest('[role^="menuitem"]')) { ref.current?.hidePopover(); close(); } }}
    onKeyDown={event => {
      if (event.key === "Tab") { ref.current?.hidePopover(); close(); return; }
      const group = (document.activeElement as HTMLElement)?.closest("details");
      if (group && event.key === "ArrowRight") { event.preventDefault(); group.open = true; group.querySelector<HTMLElement>('[role^="menuitem"]:not(:disabled)')?.focus(); return; }
      if (group && event.key === "ArrowLeft") { event.preventDefault(); group.open = false; group.querySelector("summary")?.focus(); return; }
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const items = [...ref.current!.querySelectorAll<HTMLElement>('[role^="menuitem"]:not(:disabled), summary')].filter(item => item.getClientRects().length);
      const current = items.indexOf(document.activeElement as HTMLElement);
      const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : (current + (event.key === "ArrowUp" ? -1 : 1) + items.length) % items.length;
      items[next]?.focus();
    }}>{children}</div>;
}
