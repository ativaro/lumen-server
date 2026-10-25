"""Serialize memory writers and erase retained proposal copies when forgetting."""

import hashlib
import re


def fingerprint(text):
    return hashlib.sha256(" ".join(re.findall(r"\w+", text.casefold())).encode()).hexdigest()


def lock(db, owner):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("memory-sync:" + str(owner),))


def forget(db, owner, old):
    for text in (old["title"], old["body"], old.get("memory_meta", {}).get("evidence", "")):
        if text:
            db.execute(
                "INSERT INTO memory_forgotten(data_owner,digest) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                (owner, fingerprint(text)),
            )
    db.execute(
        "UPDATE proposals SET title='',body='',before='{}',memory_meta='{}',state=CASE WHEN state='pending' THEN 'revoked' ELSE state END WHERE document_id=%s",
        (old["id"],),
    )
