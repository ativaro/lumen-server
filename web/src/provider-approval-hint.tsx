import { tr } from "./i18n";

/** The one sentence for a provider address the administration has not approved, also for one it withdrew since
 *  (`provider::NOT_APPROVED`). */
export const notApproved = () => tr("Diese Anbieteradresse ist nicht von der Serververwaltung freigegeben.");

/** Under an error text: who approves a provider address, and where, when the error says it is not approved. */
export function ApprovalHint({ error, admin, showApproval }: { error: string; admin: boolean; showApproval: () => void }) {
  if (error !== notApproved()) return null;
  return admin ? (
    <p className="muted">
      {tr("Als Serververwaltung gibst du die Adresse unter „Erweitert“ mit „Diese Anbieteradresse erlauben“ frei.")}{" "}
      <button type="button" className="text-button" onClick={showApproval}>
        {tr("Erweitert öffnen")}
      </button>
    </p>
  ) : (
    <p className="muted">{tr("Bitte die Serververwaltung bitten, die Adresse freizugeben.")}</p>
  );
}
