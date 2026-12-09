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
