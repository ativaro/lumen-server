"""Human-managed, Drive shares; never grant account-wide membership."""
from fastapi import HTTPException


def write_access(db, scope, *, file=None, folder=None):
    if file is not None:
        allowed=db.execute("SELECT lumen_drive_file_write(data_owner,family) AS yes FROM files WHERE id=%s AND data_owner=%s AND purpose='user'",(file,scope)).fetchone()
    else:
        allowed=db.execute("SELECT lumen_drive_folder_write(%s,%s) AS yes",(scope,folder)).fetchone()
    if not allowed or not allowed["yes"]:
        raise HTTPException(403,"Dieser Inhalt ist nicht zum Bearbeiten freigegeben.")
