import { useEffect, useState } from "react";
import { ChevronRight, Folder, FolderOpen } from "lucide-react";
import { tr } from "./i18n";

export type DriveFolder = { can_write: boolean; shared_with_me?: boolean; id: string; name: string; count: number; parent_id: string | null; revision: number; trashed: boolean };

export function DriveFolders({ folders, current, select }: {
  folders: DriveFolder[]; current: string; select: (id: string) => void;
}) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const active = folders.filter(folder => !folder.trashed).sort((a, b) => a.name.localeCompare(b.name));
  const byId = new Map(active.map(folder => [folder.id, folder]));
  const children = new Map<string | null, DriveFolder[]>();
  for (const folder of active) {
    const parent = folder.parent_id && byId.has(folder.parent_id) ? folder.parent_id : null;
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent)!.push(folder);
  }
  const path: string[] = [];
  for (let folder = byId.get(current); folder && !path.includes(folder.id); folder = byId.get(folder.parent_id ?? "")) path.unshift(folder.id);
  const ancestry = JSON.stringify(path);
  useEffect(() => {
    // Refreshes must not reopen a branch the user has deliberately collapsed.
    setExpanded(previous => new Set([...previous, ...JSON.parse(ancestry) as string[]]));
  }, [ancestry]);

  function toggle(id: string) {
    setExpanded(previous => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  function branch(parent: string | null, depth = 0) {
    return <ul>{children.get(parent)?.map(folder => {
      const hasChildren = children.has(folder.id), open = expanded.has(folder.id);
      const Icon = open ? FolderOpen : Folder;
      return <li key={folder.id}>
        <div className={current === folder.id ? "lf-folderrow active" : "lf-folderrow"} style={{ paddingInlineStart: Math.min(depth, 3) * 8 }}>
          {hasChildren ? <button className="lf-foldertoggle" aria-label={tr("Unterordner") + ": " + folder.name} aria-expanded={open} onClick={() => toggle(folder.id)}><ChevronRight size={14}/></button> : <span className="lf-folderspacer"/>}
          <button className="lf-folderlink" aria-current={current === folder.id ? "page" : undefined} aria-label={folder.name} title={[...pathTo(folder), folder.name].join(" / ")} onClick={() => select(folder.id)}>
            <Icon size={16}/><span>{folder.name}</span>{folder.count > 0 && <small aria-hidden="true">{folder.count}</small>}
          </button>
        </div>
        {hasChildren && open && branch(folder.id, depth + 1)}
      </li>;
    })}</ul>;
  }

  function pathTo(folder: DriveFolder) {
    const names: string[] = [], seen = new Set([folder.id]);
    for (let parent = byId.get(folder.parent_id ?? ""); parent && !seen.has(parent.id); parent = byId.get(parent.parent_id ?? "")) {
      seen.add(parent.id); names.unshift(parent.name);
    }
    return names;
  }

  return <nav className="lf-foldertree" aria-label={tr("Ordner")}>{branch(null)}</nav>;
}
