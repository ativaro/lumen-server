import { tr } from "./i18n";

export const dailyClock = () => ({hour: 3, zone: Intl.DateTimeFormat().resolvedOptions().timeZone});
export const hourLabel = (hour: number) => String(hour).padStart(2, "0") + ":00";

// The command from the README: it brings the newest package and with it a new update service, data and keys stay.
const REINSTALL = "wget -nv -O- https://raw.githubusercontent.com/ativaro/lumen-server/main/install.sh | bash";

/** What to type at the server where the update service is missing or too old. Updates, backups, restoring and remote
 * access all need it; the server cannot tell its own folder, so the sentence covers the other ones. */
export function UpdateCommand({ outdated }: { outdated?: boolean }) {
  return <>
    <code>{outdated ? REINSTALL : "sudo /srv/lumen/lumen updates start"}</code>
    {!outdated && <small>{tr("Liegt Lumen in einem anderen Ordner, nimm ihn statt /srv/lumen. Kennt der Server „sudo“ nicht, melde dich als Administrator (root) an und lass es weg.")}</small>}
  </>;
}
