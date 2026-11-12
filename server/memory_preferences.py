"""Per-user memory consent. Replication never changes these preferences."""


def load(db):
    row = db.execute(
        "SELECT enabled,learn,solutions,automatic,revision FROM memory_preferences WHERE user_id=lumen_uid()"
    ).fetchone()
    if row:
        return row
    # Preserve existing explicit per-document approvals; new accounts start disabled.
    enabled = db.execute(
        "SELECT EXISTS(SELECT 1 FROM documents WHERE kind='memory' AND confirmed AND NOT deleted) AS enabled"
    ).fetchone()["enabled"]
    return dict(enabled=enabled, learn=False, solutions=True, automatic=False, revision=0)
