// Ported from Pictus 9c532102, web/src/components/VirtualGrid.tsx.
// A month begins a new row. Layout stores one offset per month, while
// rendering only the rows around the viewport (including nested scrollers).
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

export interface VirtualGridProps<T> {
  items: T[];
  monthOf: (item:T) => string;
  monthTitle: (month:string) => string;
  /** Stable identity for React's reconciler. */
  keyOf: (item: T) => string;
  /** Changes when the item is sorted elsewhere: it takes the view nowhere then. */
  placeOf: (item: T) => string;
  renderItem: (item: T, index: number) => React.ReactNode;
  /** Target tile width in px; the last column stretches to fill. */
  minTileWidth?: number;
  /** Tile aspect ratio (height / width). */
  aspect?: number;
  gap?: number;
  /** Rows rendered beyond the viewport, above and below. */
  overscanRows?: number;
  /** Called when the user scrolls near the end. */
  onEndReached?: () => void;
  /** Rendered under the grid — spinner, "that's everything", etc. */
  footer?: React.ReactNode;
  className?: string;
  restoreFocus?: { index: number; request: number };
}

export function VirtualGrid<T>({
  items, monthOf, monthTitle,
  keyOf,
  placeOf,
  renderItem,
  minTileWidth = 180,
  aspect = 1,
  gap = 8,
  overscanRows = 3,
  onEndReached,
  footer,
  className,
  restoreFocus,
}: VirtualGridProps<T>) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(0);
  // Rendering changes only when the viewport crosses a row boundary. Keeping
  // raw scroll pixels in React state made every scroll event reconcile every
  // visible tile even though the rendered slice had not changed.
  const [scrollRow, setScrollRow] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(0);
  const [focusTarget, setFocusTarget] = useState(restoreFocus);
  const appliedFocus = useRef<typeof restoreFocus>(undefined);
  useLayoutEffect(() => { if (restoreFocus) setFocusTarget(restoreFocus); }, [restoreFocus]);
  const scrollTopRef = useRef(0);
  const rowHeightRef = useRef(1);
  // Guards against firing onEndReached repeatedly for the same tail
  // while a page is still in flight.
  const endFiredFor = useRef(-1);

  // Track the container width so the column count follows the layout.
  useLayoutEffect(() => {
    const node = containerRef.current;
    if (!node) return;
    const measure = () => setWidth(node.clientWidth);
    measure();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }
    const ro = new ResizeObserver(measure);
    ro.observe(node);
    return () => ro.disconnect();
  }, []);

  // The scroll container is whatever wraps the grid. The Pictus
  // app layout pins the main panel to 100vh and lets the body
  // scroll inside <main>, so listening on `window` would never
  // fire — we have to find the nearest scrollable ancestor
  // (or <main>) and bind to IT. The header still sticks because
  // the parent layout owns positioning, not us.
  useEffect(() => {
    const node = containerRef.current;
    if (!node) return;

    // Walk up to the nearest element that actually scrolls. When
    // none is found (e.g. body-scroll pages, demos), fall back to
    // the window so the legacy code path keeps working.
    const findScroller = (): HTMLElement | Window => {
      let s: HTMLElement | null = node.parentElement;
      while (s && s !== document.body) {
        const oy = getComputedStyle(s).overflowY;
        if (oy === 'auto' || oy === 'scroll') return s;
        s = s.parentElement;
      }
      return window;
    };
    const scroller = findScroller();

    let frame: number | null = null;
    const measureScroll = () => {
      frame = null;
      if (!node) return;
      // The container's `getBoundingClientRect().top` flips negative
      // as the scroller moves down, regardless of WHICH element
      // is scrolling. So the same offset math works for both
      // window-scroll and nested-scroll layouts.
      const rect = node.getBoundingClientRect();
      const viewportTop = scroller === window ? 0 : (scroller as HTMLElement).getBoundingClientRect().top + (scroller as HTMLElement).clientTop;
      const nextScrollTop = Math.max(0, viewportTop - rect.top);
      const nextViewportHeight = scroller === window
        ? window.innerHeight
        : (scroller as HTMLElement).clientHeight;
      scrollTopRef.current = nextScrollTop;
      const nextRow = Math.floor(nextScrollTop / rowHeightRef.current);
      setScrollRow((current) => current === nextRow ? current : nextRow);
      setViewportHeight((current) => current === nextViewportHeight ? current : nextViewportHeight);
    };
    const onScroll = () => {
      if (frame !== null) return;
      frame = window.requestAnimationFrame(measureScroll);
    };
    measureScroll();
    scroller.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
    return () => {
      if (frame !== null) window.cancelAnimationFrame(frame);
      scroller.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
    };
  }, []);

  const compact = width > 0 && width < 520;
  const columns = compact ? 3 : Math.max(1, Math.floor((width + gap) / (minTileWidth + gap)));
  const tileWidth = width > 0 ? (width - gap * (columns - 1)) / columns : minTileWidth;
  const rowHeight = tileWidth * (compact ? 1 : aspect) + gap;
  const header = 48;
  const { sections, height } = useMemo(() => {
    const sections: {month:string; start:number; end:number; top:number; bottom:number}[] = [];
    let height = 0, start = 0;
    while (start < items.length) {
      const month = monthOf(items[start]);
      let end = start + 1;
      while (end < items.length && monthOf(items[end]) === month) end++;
      const top = height;
      height += header + Math.ceil((end - start) / columns) * rowHeight;
      sections.push({ month, start, end, top, bottom: height });
      start = end;
    }
    return { sections, height };
  }, [items, monthOf, columns, rowHeight]);

  useLayoutEffect(() => {
    const nextHeight = Math.max(1, rowHeight);
    rowHeightRef.current = nextHeight;
    const nextRow = Math.floor(scrollTopRef.current / nextHeight);
    setScrollRow((current) => current === nextRow ? current : nextRow);
  }, [rowHeight]);

  const from = Math.max(0, (scrollRow - overscanRows) * rowHeight);
  const to = (scrollRow + overscanRows + 1) * rowHeight + (viewportHeight || 800);
  const visible = sections.filter(s => s.bottom >= from && s.top <= to).map(s => {
    const first = Math.max(0, Math.floor((from - s.top - header) / rowHeight));
    const last = Math.max(1, Math.ceil((to - s.top - header) / rowHeight));
    return { ...s, offset: first * rowHeight, begin: s.start + first * columns, stop: Math.min(s.end, s.start + last * columns) };
  });
  const endIndex = visible.at(-1)?.stop ?? 0;

  // Ask for the next page once the rendered window reaches the tail.
  //
  // The guard tracks `items.length` (not the current endIndex) so a
  // page-load that grows the list can fire again. We also reset the
  // guard whenever the column count changes — the very first render
  // often sees width=0 (the layout hasn't measured yet), which means
  // columns=1, which would set the guard to items.length and then
  // trap us once the real column count is in. Forgetting that one
  // detail was a hard-to-spot bug: scroll a few hundred pixels, watch
  // the network panel, see one request and then nothing.
  const previousColumns = useRef(columns);
  useEffect(() => {
    if (previousColumns.current === columns) return;
    previousColumns.current = columns;
    endFiredFor.current = -1;
  }, [columns]);

  useEffect(() => {
    // A jump empties the list: the next one of the same length must ask again.
    if (items.length === 0) endFiredFor.current = -1;
    if (!onEndReached) return;
    if (width <= 0 || items.length === 0) return;
    if (endIndex < items.length - columns) return;
    if (endFiredFor.current === items.length) return;
    endFiredFor.current = items.length;
    onEndReached();
  }, [endIndex, items.length, columns, width, onEndReached]);

  // Photos that come in while she looks (an upload) leave the first row in sight where it is. The view is held by one
  // photo for as long as that one is in this row: taking the row's new beginning each time would wander up, upload by upload.
  const drawn = useRef<{items:T[]; sections:typeof sections; columns:number; rowHeight:number} | null>(null);
  const held = useRef({key:"", top:0});
  useLayoutEffect(() => {
    const old = drawn.current, now = {items, sections, columns, rowHeight}, node = containerRef.current;
    drawn.current = now;
    if (!node || !old || old.items === items || old.columns !== columns) return;
    let parent = node.parentElement;
    while (parent && parent !== document.body && !/auto|scroll/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement;
    const scroller = parent && parent !== document.body ? parent : null;
    const past = (scroller ? scroller.getBoundingClientRect().top + scroller.clientTop : 0) - node.getBoundingClientRect().top;
    const first = old.sections.find(s => s.bottom > past);
    if (past <= 0 || !first) return; // at the top, new photos show where they belong
    const place = (layout: typeof now, index: number) => {
      const s = layout.sections.find(s => index >= s.start && index < s.end)!;
      return s.top + header + Math.floor((index - s.start) / layout.columns) * layout.rowHeight;
    };
    // A photo holds the view only in its old place: one that got its capture date and moved takes nothing along.
    const at = new Map(items.map((item, index) => [placeOf(item), index]));
    let index = first.start;
    // Of a row only the gap below it left: it is not in sight any more.
    while (index < old.items.length && (!at.has(placeOf(old.items[index])) || place(old, index) + old.rowHeight - gap <= past)) index++;
    if (index === old.items.length) return;
    const kept = old.items.findIndex(item => placeOf(item) === held.current.key);
    const same = at.has(held.current.key) && kept >= 0 && place(old, kept) === place(old, index);
    if (same) index = kept;
    const key = placeOf(old.items[index]), seen = place(old, index) - past;
    // Browsers scroll whole pixels. Aiming at the place she left the photo at keeps that rounding from adding up.
    if (!same || Math.abs(seen - held.current.top) >= 1) held.current = {key, top:seen};
    const move = place(now, at.get(key)!) - past - held.current.top;
    if (move) (scroller ?? window).scrollBy(0, move);
  }, [items, sections, columns, rowHeight]);

  // Reveal a virtualized tile before returning keyboard focus from the lightbox.
  useLayoutEffect(() => {
    if (!focusTarget || appliedFocus.current === focusTarget || !containerRef.current || width <= 0 || !items.length) return;
    const node = containerRef.current;
    const focusIndex = Math.min(focusTarget.index, items.length - 1);
    const section = sections.find(s => focusIndex >= s.start && focusIndex < s.end);
    if (!section) return;
    const offset = section.top + header + Math.floor((focusIndex - section.start) / columns) * rowHeight;
    let parent = node.parentElement;
    while (parent && parent !== document.body && !/auto|scroll/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement;
    const target = parent && parent !== document.body ? parent : null;
    const tileTop = node.getBoundingClientRect().top + offset;
    const top = target ? target.getBoundingClientRect().top + target.clientTop : 0;
    const height = target ? target.clientHeight : window.innerHeight;
    if (tileTop < top || tileTop + rowHeight > top + height) {
      if (target) target.scrollTop += tileTop - top;
      else window.scrollBy(0, tileTop - top);
      scrollTopRef.current = offset;
      setScrollRow(Math.floor(offset / rowHeight));
    }
    const frame = requestAnimationFrame(() => {
      const button = node.querySelector<HTMLElement>(`[data-grid-index="${focusIndex}"] button`);
      if (button) { button.focus({ preventScroll: true }); appliedFocus.current = focusTarget; }
    });
    return () => cancelAnimationFrame(frame);
  }, [focusTarget, columns, rowHeight, width, sections, items.length]);

  return (
    <div ref={containerRef} className={className} onKeyDown={event => {
      const tile = (event.target as HTMLElement).closest<HTMLElement>('[data-grid-index]');
      if (!tile || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
      const index = Number(tile.dataset.gridIndex);
      let target = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : index + (event.key === 'ArrowLeft' ? -1 : 1);
      if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
        // Every month begins a new row: up and down keep the column, or take the end of a shorter row.
        const rows = sections.flatMap(s => Array.from({length: Math.ceil((s.end - s.start) / columns)}, (_, row) => s.start + row * columns));
        const row = rows.filter(start => start <= index).length - 1;
        const next = rows[row + (event.key === 'ArrowUp' ? -1 : 1)];
        target = next === undefined ? (event.key === 'ArrowUp' ? 0 : items.length - 1)
          : Math.min(next + index - rows[row], (rows.find(start => start > next) ?? items.length) - 1);
      }
      event.preventDefault(); setFocusTarget({ index: Math.max(0, Math.min(items.length - 1, target)), request: Date.now() });
    }}>
      <div style={{height, position:"relative"}} className={compact ? "photos-compact" : ""}>
        {visible.map(s => <section key={s.month} style={{position:"absolute", top:s.top, width:"100%"}}>
          <h3 style={{height:header}}>{monthTitle(s.month)}</h3>
          <div style={{display:"grid", gridTemplateColumns:`repeat(${columns}, minmax(0, 1fr))`, gap, marginTop:s.offset}}>
            {items.slice(s.begin,s.stop).map((item,i) =>
              <div key={keyOf(item)} data-grid-index={s.begin+i} style={{height:rowHeight-gap,minWidth:0}}>{renderItem(item,s.begin+i)}</div>
            )}
          </div>
        </section>)}
      </div>
      {footer}
    </div>
  );
}
