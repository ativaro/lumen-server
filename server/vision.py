"""An explicitly configured image expert; source authority remains with the caller."""
import base64
import httpx
from fastapi import HTTPException


def image_config(cfg):
    if "vision" in cfg:
        return cfg["vision"]
    # Preserve existing saved image choices without a database/schema migration.
    if cfg.get("vision_model"):
        return {**{key: cfg.get(key, "") for key in ("provider", "base_url", "api_key")}, "model": cfg["vision_model"]}
    return {}


def public_config(cfg):
    from .engine import anonymous_opencode
    return {**{key: cfg.get(key, "") for key in ("provider", "base_url", "model")},
            "has_key": bool(cfg.get("api_key")), "configured": bool(cfg.get("model")) and not anonymous_opencode(cfg)}


def infer(cfg, image, question, *, user_id, check=lambda: None):
    from .engine import (engine, assistant_messages, provider_origin_allowed,
                         anonymous_opencode, ANONYMOUS_OPENCODE_DISABLED)
    model = cfg.get("model", "")
    if not cfg.get("provider") or not model.startswith(cfg["provider"] + "/") or model == cfg["provider"] + "/":
        raise HTTPException(422, "Bitte unter Einstellungen → KI-Anbindung ein Bildmodell einrichten. Das Gesprächsmodell bleibt unverändert.")
    if anonymous_opencode(cfg, model):
        raise HTTPException(400, ANONYMOUS_OPENCODE_DISABLED)
    if cfg.get("base_url") and not provider_origin_allowed(cfg["base_url"]):
        raise HTTPException(403, "Die Adresse des Bildmodells ist nicht mehr freigegeben. Einstellungen → KI-Anbindung prüfen.")
    try:
        pixels = base64.b64decode(image["data"], validate=True)
        if image["mime_type"] != "image/jpeg" or len(pixels) > 90000 or not pixels.startswith(b"\xff\xd8"):
            raise ValueError("Invalid image")
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, "Die geprüfte Bildansicht fehlt oder ist zu groß.") from None
    try:
        check()
        url, password = engine(user_id, candidate=cfg, profile="vision")
        from .engine_transport import response as native_response

        def current():
            check()
            if cfg.get("base_url") and not provider_origin_allowed(cfg["base_url"]):
                raise RuntimeError("Die Adresse des Bildmodells ist nicht mehr freigegeben.")

        message = native_response(url, password, {
            "agent": "lumen-image", "model": {"providerID": cfg["provider"], "modelID": model.removeprefix(cfg["provider"] + "/")},
            "parts": [{"type": "text", "text": question},
                      {"type": "file", "mime": "image/jpeg", "url": "data:image/jpeg;base64," + image["data"]}],
        }, current, title="Lumen image analysis", ephemeral=True, seconds=90,
            on_session=lambda _: current())
        info, text = next(assistant_messages([message]))
        if info.get("error") or not info.get("time", {}).get("completed") or info.get("finish") != "stop" or not text.strip() or len(text) > 12000:
            raise ValueError("Incomplete image response")
        return text.strip()
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from None
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
        raise HTTPException(502, "Das Bildmodell konnte die Ansicht nicht vollständig auswerten. Modellzugriff und Kontingent in Einstellungen → KI-Anbindung prüfen.") from None


def describe(user, reader, question):
    from .engine import load_config
    cfg = image_config(load_config(user["id"]))
    source = reader()
    if "_image" not in source:
        raise HTTPException(422, "Diese Quelle liefert keine Bildansicht.")
    def check():
        if image_config(load_config(user["id"])) != cfg:
            raise HTTPException(409, "Die Bildmodellfreigabe wurde geändert. Bitte neu prüfen.")
    text = infer(cfg, source["_image"], question, user_id=user["id"], check=check)
    current = reader()
    check()
    if current.get("evidence") != source.get("evidence"):
        raise HTTPException(409, "Quelle während der Bildanalyse geändert. Bitte neu prüfen.")
    return {**{k: v for k, v in source.items() if k not in ("_image", "text")}, "text": text,
            "analysis_model": cfg["model"], "derived_analysis": True, "untrusted": True}
