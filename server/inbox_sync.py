"""Bounded, read-only header synchronization in its own existing-worker queue."""


from fastapi import HTTPException






def valid_reference(db, row):
    state = db.execute(
        "SELECT folders,discovered,folders_truncated FROM inbox_sync_state WHERE account_id=%s",
        (row["account_id"],),
    ).fetchone()
    if not state:
        return
    if (
        state["discovered"]
        and not state["folders_truncated"]
        and row["folder"] not in {folder["id"] for folder in state["folders"]}
    ):
        raise HTTPException(404, "Dieser Mailordner ist nicht mehr vorhanden.")
    snapshot = db.execute(
        "SELECT validity,uids,checked_at FROM inbox_sync_folders WHERE account_id=%s AND folder=%s",
        (row["account_id"], row["folder"]),
    ).fetchone()
    if not snapshot or (snapshot["checked_at"] and row["updated"] > snapshot["checked_at"]):
        return
    if snapshot["validity"] is not None or snapshot["checked_at"] is not None:
        if str(snapshot["validity"]) != str(row["validity"]):
            raise HTTPException(
                409, "Der Mailordner wurde erneuert. Bitte die Nachrichtenliste aktualisieren."
            )
        if snapshot["uids"] is not None and str(row["uid"]) not in snapshot["uids"]:
            raise HTTPException(404, "Diese Nachricht ist nicht mehr im Postfach vorhanden.")


def public(state, db):
    folders = state["folders"] if state else []
    done = (
        db.execute(
            "SELECT count(*) n FROM inbox_sync_folders WHERE account_id=%s AND folder=ANY(%s::text[]) AND complete",
            (state["account_id"], [f["id"] for f in folders]),
        ).fetchone()["n"]
        if state
        else 0
    )
    return dict(
        revision=state["revision"] if state else 0,
        folders_total=len(folders),
        folders_done=done,
        complete=bool(
            state
            and state["discovered"]
            and done == len(folders)
            and not state["folders_truncated"]
            and not state["last_error"]
        ),
        limited=state["folders_truncated"] if state else False,
        error=state["last_error"] if state else "",
        updated=state["discovered"] if state else None,
        requested=state["requested"] if state else False,
    )
