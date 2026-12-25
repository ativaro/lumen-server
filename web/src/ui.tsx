import React from "react";
import { tr } from "./i18n";

/** A display error replaces only its own area, not the whole window; going elsewhere (`at`) tries again. */
export class ErrorBoundary extends React.Component<{ at?: string; children: React.ReactNode }, { at?: string; failed: boolean }> {
  state: { at?: string; failed: boolean } = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  static getDerivedStateFromProps(props: { at?: string }, state: { at?: string }) {
    return props.at === state.at ? null : { at: props.at, failed: false };
  }
  render() {
    if (!this.state.failed) return this.props.children;
    return <div className="error notice" role="alert">{tr("Diese Ansicht konnte nicht angezeigt werden.")}<button type="button" onClick={() => location.reload()}>{tr("Neu laden")}</button></div>;
  }
}
const reveal = (note: HTMLElement | null) => note?.scrollIntoView({ block: "nearest" });
/** A part that could not be fetched: a note in its place. `close` and `back` are the part's own way out, where it has one. */
function Missing({ close, back }: { close?: () => void; back?: () => void }) {
  const leave = close ?? back;
  return <div className="error notice part-missing" role="alert" ref={reveal}>
    <span>{tr("Dieser Teil ließ sich nicht laden, meist weil Lumen gerade aktualisiert wurde oder die Verbindung fehlt. Alles Übrige bleibt stehen. Lade neu, wenn es dir passt.")}</span>
    <button type="button" onClick={() => location.reload()}>{tr("Neu laden")}</button>
    {leave && <button type="button" onClick={() => leave()}>{tr("Später")}</button>}
  </div>;
}
/** A part of the page whose code is fetched when it is first needed; every such part goes through here. Where the code is
 * not to be had (Lumen was updated under the open page, or the connection is gone), only the part is missing and
 * everything around it stays as it is, with what was typed and chosen. */
export function later<T extends React.ComponentType<any>>(load: () => Promise<{ default: T }>) {
  // `load` is its own function: a `catch` written straight onto `import()` ends up inside the build's preload step.
  return React.lazy<T>(() => load().catch(() => ({ default: Missing as unknown as T })));
}
export function Empty({
  icon: Icon,
  title,
  text,
}: {
  icon: React.ElementType;
  title: string;
  text: string;
}) {
  return (
    <div className="empty">
      <span className="empty-icon">
        <Icon size={28} strokeWidth={1.5} />
      </span>
      <h3>{title}</h3>
      <p>{text}</p>
    </div>
  );
}
export function PageTitle({
  eyebrow,
  title,
  children,
}: {
  eyebrow: string;
  title: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="page-title">
      <div>
        <span className="eyebrow">{eyebrow}</span>
        <h1 tabIndex={-1}>{title}</h1>
      </div>
      {children && <div className="page-actions">{children}</div>}
    </div>
  );
}
