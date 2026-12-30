import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Grid2X2, X } from "lucide-react";
import { AppIcon } from "./app-icon";
import { tr, useLanguage } from "./i18n";
import about from "../../server/lumen_about.json";

// One list for the web, the app catalog and the assistant's own description (`lumen_about`).
export const serverApps = about.navigation.map(id => {
  const app = about.apps.find(row => row.id === id)!;
  return [app.id, app.name, app.icon!] as const;
});

export function AppNavigation({ items, active, select, catalog, counts, children }: {
  items: readonly (readonly [string, string, string])[];
  active: string;
  select: (id: string) => boolean;
  catalog: () => boolean;
  /** What waits in an app, shown as a number at its name. */
  counts?: Record<string, number>;
  children?: ReactNode;
}) {
  const navigation = useRef<HTMLElement>(null), popover = useRef<HTMLDivElement>(null), menu = useRef<HTMLButtonElement>(null);
  const id = useId(), [expanded, setExpanded] = useState(false);
  const language = useLanguage();
  const counted = JSON.stringify(counts);
  useLayoutEffect(() => {
    const nav = navigation.current!;
    const buttons = [...nav.querySelectorAll<HTMLButtonElement>("button")];
    const fit = () => {
      nav.style.removeProperty("--app-button-width");
      buttons.forEach(button => { button.hidden = false; });
      const gap = parseFloat(getComputedStyle(nav).columnGap) || 0;
      // The common width comes from the buttons without a count; one with a count may be wider than it.
      const buttonWidth = Math.ceil(Math.max(0, ...buttons.filter(button => !button.querySelector(".app-count")).map(button => button.getBoundingClientRect().width)));
      nav.style.setProperty("--app-button-width", buttonWidth + "px");
      const current = buttons.findIndex(button => button.hasAttribute("aria-current"));
      let remaining = nav.clientWidth;
      const keep = new Set<number>();
      // The current app, or without one the first, always stays; the rest fills the space in navigation order.
      for (const index of [current, ...buttons.map((_, index) => index)]) {
        if (index < 0 || keep.has(index)) continue;
        const width = Math.ceil(buttons[index].getBoundingClientRect().width) + (keep.size ? gap : 0);
        if (keep.size && width > remaining) break;
        keep.add(index); remaining -= width;
      }
      buttons.forEach((button, index) => {
        if (!keep.has(index) && document.activeElement === button) menu.current?.focus();
        button.hidden = !keep.has(index);
      });
    };
    fit();
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(fit);
    });
    observer.observe(nav);
    // Text can grow without the navigation getting wider.
    for (const label of nav.querySelectorAll("button > span:last-child")) observer.observe(label);
    let mounted = true;
    void document.fonts.ready.then(() => { if (mounted) fit(); });
    return () => { mounted = false; observer.disconnect(); cancelAnimationFrame(frame); };
  }, [items, active, language, counted]);
  const count = (id: string) => !!counts?.[id] && <b className="app-count">{counts[id]}</b>;
  const open = (id: string) => { if (select(id)) popover.current?.hidePopover(); };
  return <div className="header-navigation">
    <nav ref={navigation} className="panorama-apps" aria-label={tr("Hauptnavigation")}>
      {items.map(([id, label, icon]) => <button key={id} aria-current={active === id ? "page" : undefined} onClick={() => open(id)}>
        <AppIcon name={icon} size={23}/><span>{tr(label)}</span>{count(id)}
      </button>)}
    </nav>
    <button ref={menu} className="panorama-menu" aria-label={tr("Alle Apps")} title={tr("Alle Apps")} popoverTarget={id} aria-expanded={expanded} aria-controls={id}><Grid2X2 size={20}/></button>
    <div ref={popover} id={id} popover="auto" className="app-navigation-popover" onToggle={event => setExpanded(event.newState === "open")}>
      <div className="app-navigation-heading"><strong>{tr("Alle Apps")}</strong><button aria-label={tr("Schließen")} popoverTarget={id} popoverTargetAction="hide"><X size={18}/></button></div>
      <nav aria-label={tr("Alle Apps")}>
        {items.map(([id, label, icon]) => <button key={id} aria-current={active === id ? "page" : undefined} onClick={() => open(id)}>
          <AppIcon name={icon} size={28}/><span>{tr(label)}</span>{count(id)}
        </button>)}
      </nav>
      {expanded && children && <div className="app-navigation-context">{children}</div>}
      <button className="app-catalog-link" onClick={() => { if (catalog()) popover.current?.hidePopover(); }}>{tr("Alle Apps")} <span aria-hidden="true">→</span></button>
    </div>
  </div>;
}
