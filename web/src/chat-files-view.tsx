import { useEffect, useState } from "react";
import { X } from "lucide-react";
import type { Waiting } from "./chat";
import { mmss } from "./chat-face";
import { each, together } from "./chat-files";
import { tr } from "./i18n";

/** A small look at a picture before it is sent. */
function Look({ file }: { file: File }) {
  const [src, setSrc] = useState("");
  useEffect(() => {
    const url = URL.createObjectURL(file);
    setSrc(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  return src ? <img src={src} alt="" /> : null;
}

/** What waits below the input: a line for each, a picture with a look at it; each can be taken out again. */
export function WaitingFiles({ waiting, busy, change }: { waiting: Waiting; busy: boolean; change: (next: Waiting | null) => void }) {
  const rows = each(waiting);
  return <div className="ch-files">
    {rows.map((row, at) => {
      const name = row.voice ? tr("Sprachnachricht {0}").replace("{0}", mmss(row.voice)) : row.file.name;
      return <div className="ch-waiting" key={at}>
        {/^image\/(png|jpeg|webp|gif)$/.test(row.file.type) && <Look file={row.file} />}
        <span title={name}>{name}</span>
        <button type="button" disabled={busy} aria-label={rows.length > 1 ? tr("{0} entfernen").replace("{0}", () => name) : tr("Anhang entfernen")}
          onClick={() => change(together(rows.filter(other => other !== row)))}><X size={16} aria-hidden="true" />{tr("Entfernen")}</button>
      </div>;
    })}
  </div>;
}
