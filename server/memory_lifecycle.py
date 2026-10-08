"""Serialize memory writers and erase retained proposal copies when forgetting."""

import hashlib
import re


def fingerprint(text):
    return hashlib.sha256(" ".join(re.findall(r"\w+", text.casefold())).encode()).hexdigest()


def lock(db, workspace):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("memory-sync:" + str(workspace),))


def forget(db, workspace, old):
    for text in (old["title"], old["body"], old.get("memory_meta", {}).get("evidence", "")):
        if text:
            db.execute(
                "INSERT INTO memory_forgotten VALUES(%s,%s) ON CONFLICT DO NOTHING",
                (workspace, fingerprint(text)),
            )
    db.execute(
        "UPDATE proposals SET title='',body='',before='{}',memory_meta='{}',state=CASE WHEN state='pending' THEN 'revoked' ELSE state END WHERE document_id=%s",
        (old["id"],),
    )
