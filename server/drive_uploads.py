"""The Drive transfer principal; the native owner serves the upload routes."""


def principal(user):
    return user["id"] if user.get("device_kind") == "mobile" else user.get("device_id", user["id"])
