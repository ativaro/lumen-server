"""Expiry sweep for remote Vault unlock relays; the native API owns the request lifecycle."""


def cleanup(db):
    db.execute("UPDATE vault_unlock_requests SET state='expired',ciphertext=NULL WHERE expires<=clock_timestamp() AND state IN ('pending','approved')")
    db.execute("DELETE FROM vault_unlock_requests WHERE expires<clock_timestamp()-interval '8 minutes'")
