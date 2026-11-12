"""Optional read-only Google contacts. Provider snapshots never replace personal contacts."""

from fastapi import HTTPException
from . import inbox_oauth as oauth



def connect(db, account, user, cfg):
    if not account or account["auth_provider"] != "google" or cfg.get("purpose") != "contacts":
        raise HTTPException(409, "Ungültige Kontaktfreigabe.")
    bound = {**cfg, "account_id": str(account["id"]), "user_id": str(user["id"])}
    db.execute(
        """INSERT INTO inbox_contact_sources(account_id,user_id,config_cipher) VALUES(%s,%s,%s)
      ON CONFLICT(account_id) DO UPDATE SET config_cipher=excluded.config_cipher,
      revision=inbox_contact_sources.revision+1,scan_id=NULL,page_token=NULL,pages=0,scanned=0""",
        (account["id"], user["id"], oauth.encrypt(bound)),
    )

    db.execute(
        "DELETE FROM inbox_provider_contacts WHERE account_id=%s AND scan_id IS DISTINCT FROM (SELECT complete_id FROM inbox_contact_sources WHERE account_id=%s)",
        (account["id"], account["id"]),
    )
