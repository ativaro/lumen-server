"""An explicitly configured image expert; source authority remains with the caller."""
import asyncio
import base64
import io
import json
import time
from datetime import datetime, timezone
import httpx
from fastapi import APIRouter, Depends, HTTPException
from .auth import current_user
from .db import connection
from .engine import Provider

router = APIRouter(prefix="/api/provider")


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
    from .engine import (engine, assistant_messages, session_response, provider_origin_allowed,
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
        with httpx.Client(base_url=url, auth=("opencode", password), timeout=10) as client:
            response = client.post("/session", json={"title": "Lumen image analysis", "permission": [
                {"permission": "*", "pattern": "*", "action": "deny"}]})
            response.raise_for_status()
            session = response.json()["id"]
        # Normal OpenCode FilePartInput/provider adapters, not a provider-specific HTTP API.
        # https://opencode.ai/docs/server/#messages
        response = asyncio.run(session_response(url, password, session, {
            "agent": "lumen-image", "model": {"providerID": cfg["provider"], "modelID": model.removeprefix(cfg["provider"] + "/")},
            "parts": [{"type": "text", "text": question},
                      {"type": "file", "mime": "image/jpeg", "url": "data:image/jpeg;base64," + image["data"]}],
        }, check, cfg, deadline=time.monotonic() + 90, delete_session=True))
        response.raise_for_status()
        info, text = next(assistant_messages([response.json()]))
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


class VisionModel(Provider):
    use_main: bool = False


def draft_config(body, previous):
    from .engine import provider_config
    original = previous if body.use_main else image_config(previous)
    values = body.model_dump(exclude={"use_main"})
    if body.use_main:
        values.update({key: previous.get(key, "") for key in ("provider", "base_url", "api_key")})
        values["provider"] = previous.get("provider") or "opencode"
    cfg = provider_config(Provider(**values), original)
    cfg.pop("vision", None)
    return cfg


@router.post("/vision/models")
def models(body: VisionModel, user=Depends(current_user)):
    from .engine import load_config, setup_models, start_setup, finish_setup
    cfg = draft_config(body, load_config(user["id"]))
    if not start_setup(user["id"]):
        raise HTTPException(429, "Eine Modellprüfung läuft bereits. Bitte gleich noch einmal versuchen.")
    try:
        return setup_models(cfg, user["id"])[0]
    except (RuntimeError, httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(502, "Bildmodelle konnten nicht geladen werden. Zugang prüfen oder Modell-ID eingeben.") from None
    finally:
        finish_setup(user["id"])


def save_model(body, user):
    from PIL import Image
    from .engine import load_config, cipher
    previous = load_config(user["id"])
    selected = draft_config(body, previous) if body.model.strip() else {}
    if selected:
        image = Image.new("RGB", (64, 32), "#ed1c24")
        image.paste("#123fce", (32, 0, 64, 32))
        out = io.BytesIO()
        image.save(out, format="JPEG")
        text = infer(selected, {"mime_type": "image/jpeg", "data": base64.b64encode(out.getvalue()).decode()},
                     "What are the dominant colors of the left and right halves? Reply only as JSON with keys left and right, using one English color word for each.", user_id=user["id"]).lower()
        try:
            colors = json.loads(text.removeprefix("```json").removeprefix("```").removesuffix("```").strip())
        except ValueError:
            colors = {}
        if colors != {"left": "red", "right": "blue"}:
            raise HTTPException(422, "Das Modell hat die Bildprüfung nicht bestanden. Die bisherige Auswahl bleibt erhalten.")
        selected["verified_at"] = datetime.now(timezone.utc).isoformat()
    cfg = {**previous, "vision": selected}
    cfg.pop("vision_model", None)
    with connection() as db:
        row = db.execute("SELECT config_cipher FROM providers WHERE user_id=%s FOR UPDATE", (user["id"],)).fetchone()
        if (json.loads(cipher().decrypt(row["config_cipher"].encode())) if row else {}) != previous:
            raise HTTPException(409, "Die KI-Anbindung wurde inzwischen geändert. Bitte neu laden.")
        encrypted = cipher().encrypt(json.dumps(cfg).encode()).decode()
        if row:
            db.execute("UPDATE providers SET config_cipher=%s,updated=now() WHERE user_id=%s", (encrypted, user["id"]))
        elif not db.execute("INSERT INTO providers(user_id,config_cipher) VALUES (%s,%s) ON CONFLICT(user_id) DO NOTHING", (user["id"], encrypted)).rowcount:
            raise HTTPException(409, "Die KI-Anbindung wurde inzwischen geändert. Bitte neu laden.")
    return public_config(selected)


@router.put("/vision")
def configure(body: VisionModel, user=Depends(current_user)):
    from .engine import start_setup, finish_setup
    if not start_setup(user["id"]):
        raise HTTPException(429, "Eine Modellprüfung läuft bereits. Bitte gleich noch einmal versuchen.")
    try:
        return save_model(body, user)
    finally:
        finish_setup(user["id"], profile="vision")
