// Ported from Pictus 9c532102, web/src/components/VirtualGrid.tsx.
// Lumen adaptations: nested viewport offsets, single-column pagination, bounded rows, focus return.
// Windowed photo grid.
//
// The old grid rendered every loaded asset as a DOM node. It got away
// with it only because the fetch was hard-capped at 300 photos — which
// was itself the bug: a library of 100k assets simply ended at 300 in
// the UI. Removing the cap without windowing would trade a wrong
// picture for an unusable one, so the two changes belong together.
//
// The approach is deliberately plain: a uniform tile size means the
// row height is known without measuring, so the visible range is
// arithmetic rather than bookkeeping, and two spacer divs stand in for
// the rows above and below. No dependency, no measurement cache, no
// resize observers beyond the container width.

import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';

export interface VirtualGridProps<T> {
  items: T[];
  /** Stable identity for React's reconciler. */
  keyOf: (item: T) => string;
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
  items,
  keyOf,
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

  const columns = Math.max(1, Math.floor((width + gap) / (minTileWidth + gap)));
  const tileWidth = width > 0 ? (width - gap * (columns - 1)) / columns : minTileWidth;
  const rowHeight = tileWidth * aspect + gap;
  const rowCount = Math.ceil(items.length / columns);

  useLayoutEffect(() => {
    const nextHeight = Math.max(1, rowHeight);
    rowHeightRef.current = nextHeight;
    const nextRow = Math.floor(scrollTopRef.current / nextHeight);
    setScrollRow((current) => current === nextRow ? current : nextRow);
  }, [rowHeight]);

  const firstRow = Math.max(0, Math.min(Math.max(0, rowCount - 1), scrollRow - overscanRows));
  const visibleRows = Math.ceil((viewportHeight || 800) / rowHeight) + overscanRows * 2;
  const lastRow = Math.min(rowCount, firstRow + visibleRows);

  const startIndex = firstRow * columns;
  const endIndex = Math.min(items.length, lastRow * columns);
  const slice = items.slice(startIndex, endIndex);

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
    if (!onEndReached) return;
    if (width <= 0 || items.length === 0) return;
    if (endIndex < items.length - columns) return;
    if (endFiredFor.current === items.length) return;
    endFiredFor.current = items.length;
    onEndReached();
  }, [endIndex, items.length, columns, width, onEndReached]);

  // Reveal a virtualized tile before returning keyboard focus from the lightbox.
  useLayoutEffect(() => {
    if (!focusTarget || appliedFocus.current === focusTarget || !containerRef.current || width <= 0 || !items.length) return;
    const node = containerRef.current;
    const focusIndex = Math.min(focusTarget.index, items.length - 1);
    const row = Math.floor(focusIndex / columns);
    let parent = node.parentElement;
    while (parent && parent !== document.body && !/auto|scroll/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement;
    const target = parent && parent !== document.body ? parent : null;
    const tileTop = node.getBoundingClientRect().top + row * rowHeight;
    const top = target ? target.getBoundingClientRect().top + target.clientTop : 0;
    const height = target ? target.clientHeight : window.innerHeight;
    if (tileTop < top || tileTop + rowHeight > top + height) {
      if (target) target.scrollTop += tileTop - top;
      else window.scrollBy(0, tileTop - top);
      scrollTopRef.current = row * rowHeight;
      setScrollRow(row);
    }
    const frame = requestAnimationFrame(() => {
      const button = node.querySelector<HTMLElement>(`[data-grid-index="${focusIndex}"] button`);
      if (button) { button.focus({ preventScroll: true }); appliedFocus.current = focusTarget; }
    });
    return () => cancelAnimationFrame(frame);
  }, [focusTarget, columns, rowHeight, width, items.length]);

  const topSpacer = firstRow * rowHeight;
  const bottomSpacer = Math.max(0, (rowCount - lastRow) * rowHeight);

  return (
    <div ref={containerRef} className={className} onKeyDown={event => {
      const tile = (event.target as HTMLElement).closest<HTMLElement>('[data-grid-index]');
      if (!tile || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
      const index = Number(tile.dataset.gridIndex);
      const offsets: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -columns, ArrowDown: columns };
      const target = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : index + offsets[event.key];
      event.preventDefault(); setFocusTarget({ index: Math.max(0, Math.min(items.length - 1, target)), request: Date.now() });
    }}>
      <div style={{ height: topSpacer }} aria-hidden="true" />
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
          gap,
        }}
      >
        {slice.map((item, i) => (
          <div key={keyOf(item)} data-grid-index={startIndex + i} style={{ height: tileWidth * aspect, minWidth: 0 }}>{renderItem(item, startIndex + i)}</div>
        ))}
      </div>
      <div style={{ height: bottomSpacer }} aria-hidden="true" />
      {footer}
    </div>
  );
}
