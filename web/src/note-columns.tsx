import { Children, useLayoutEffect, useRef, useState, type HTMLAttributes, type KeyboardEvent, type PointerEvent } from "react";
import { tr } from "./i18n";

type Pane = "navigation" | "list";
type Widths = { navigation?: number; list?: number; compactList?: number };
const storageKey = "lumen.notes.column-widths.v1";
const grip = 12;
const clamp = (n: number, min: number, max: number) => Math.min(max, Math.max(min, Math.round(n)));

function readWidths(): Widths {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || "{}");
    return Object.fromEntries(["navigation", "list", "compactList"]
      .filter(key => Number.isFinite(saved?.[key]) && saved[key] > 0)
      .map(key => [key, saved[key]]));
  } catch { return {}; }
}

export function NoteColumns({ children, ...attrs }: HTMLAttributes<HTMLDivElement>) {
  const grid = useRef<HTMLDivElement>(null);
  const drag = useRef<{ id: number; pane: Pane; startX: number; width: number } | null>(null);
  const [space, setSpace] = useState({ width: 0, viewport: 0 });
  const [widths, setWidths] = useState(readWidths);
  const latest = useRef(widths);
  const [navigation, notes, editor] = Children.toArray(children);

  useLayoutEffect(() => {
    const node = grid.current!;
    const measure = () => {
      const width = node.clientWidth, viewport = window.innerWidth;
      setSpace(old => old.width === width && old.viewport === viewport ? old : { width, viewport });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    window.addEventListener("resize", measure);
    return () => { observer.disconnect(); window.removeEventListener("resize", measure); };
  }, []);

  const wide = space.viewport > 1200 && space.width >= 1000;
  const stacked = space.viewport <= 760 || space.width < 650;
  const layout = stacked ? "stacked" : wide ? "wide" : "compact";
  const usable = space.width - (wide ? 2 : 1) * grip;
  const navMin = 168, listMin = 208, editorMin = 340;
  // Wide defaults follow Panorama: navigation 224, list 356; both stay adjustable.
  const nav = wide ? clamp(widths.navigation ?? 224, navMin, usable - listMin - editorMin) : 0;
  const listKey = wide ? "list" : "compactList";
  const list = clamp(widths[listKey] ?? (wide ? 356 : clamp(usable * .37, 290, 480)), listMin, usable - nav - editorMin);

  function change(next: Widths, persist: boolean) {
    latest.current = next;
    setWidths(next);
    if (persist) {
      try { localStorage.setItem(storageKey, JSON.stringify(next)); } catch { /* Resizing also works without storage. */ }
    }
  }
  function divider(pane: Pane) {
    const first = pane === "navigation";
    const current = first ? nav : list;
    const min = first ? navMin : listMin;
    const max = first ? nav + list - listMin : usable - nav - editorMin;
    const resize = (value: number, persist: boolean) => {
      const size = clamp(value, min, max);
      change(first ? { ...latest.current, navigation: size, list: nav + list - size } :
        { ...latest.current, [listKey]: size }, persist);
    };
    const reset = () => {
      const next = { ...latest.current };
      if (first) { delete next.navigation; delete next.list; }
      else delete next[listKey];
      change(next, true);
    };
    const keyDown = (e: KeyboardEvent<HTMLDivElement>) => {
      if (e.key === "Enter") reset();
      else if (e.key === "Home") resize(min, true);
      else if (e.key === "End") resize(max, true);
      else if (e.key === "ArrowLeft" || e.key === "ArrowRight") resize(current + (e.key === "ArrowLeft" ? -16 : 16), true);
      else return;
      e.preventDefault();
    };
    const finish = (e: PointerEvent<HTMLDivElement>) => {
      if (drag.current?.id !== e.pointerId) return;
      drag.current = null;
      change(latest.current, true);
    };
    return <div role="separator" tabIndex={0} aria-orientation="vertical"
      aria-label={tr(first ? "Breite der Sammlungen" : "Breite der Notizliste")}
      aria-controls={first ? "notes-navigation-pane" : "notes-list-pane"} aria-valuemin={min}
      aria-valuemax={max} aria-valuenow={current} aria-valuetext={current + " px"}
      title={tr("Breite ändern: ziehen oder Pfeiltasten verwenden. Doppelklick oder Eingabetaste setzt zurück.")}
      className="note-column-divider" onKeyDown={keyDown} onDoubleClick={reset}
      onPointerDown={e => {
        if (e.button !== 0 || !e.isPrimary) return;
        e.currentTarget.focus();
        e.currentTarget.setPointerCapture(e.pointerId);
        drag.current = { id: e.pointerId, pane, startX: e.clientX, width: current };
        e.preventDefault();
      }}
      onPointerMove={e => {
        const active = drag.current;
        if (active?.id === e.pointerId && active.pane === pane) resize(active.width + e.clientX - active.startX, false);
      }}
      onPointerUp={finish} onLostPointerCapture={finish} onPointerCancel={finish} />;
  }
  return <div {...attrs} ref={grid} data-note-layout={layout}
    style={stacked ? undefined : { gridTemplateColumns: (wide ? nav + "px " + grip + "px " : "") + list + "px " + grip + "px minmax(0, 1fr)" }}>
    {navigation}{wide && !stacked && divider("navigation")}{notes}{!stacked && divider("list")}{editor}
  </div>;
}
