"""Write engine-catalog.json.gz: the model data the pinned engine carries, one provider at a time, in the file format
the engine reads through OPENCODE_MODELS_PATH. A run's engine then builds its own provider only.

The engine embeds its data already converted, so this turns it back and lets the engine judge: a provider is written
only if an engine given its entry says exactly what an engine with the embedded catalogue says. No model is asked.
Run it without network after every engine change (Linux x64, under three minutes):

    unshare -rn sh -c 'ip link set lo up && python3 deploy/engine/catalog.py --binary "$ENGINE"'
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import datetime
import gzip
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
import time

ASSETS = Path(__file__).resolve().parent
RAW = dict(reasoningField="reasoning_field", maxTokensField="max_tokens_field", mediaInput="media_input")
# Lumen's engines run without these plugins (`rust/src/engine_process.rs`): a comparison with them would hide a limit
# the caps lower on both sides.
PLUGINS = ["-opencode.provider.ollama", "-opencode.provider.lmstudio", "-opencode.provider.vllm",
           "-opencode.mcp.skill", "-opencode.tool.cross-session", "-opencode.provider.claude-context-caps",
           "-opencode.provider.openai-context-caps"]


def snapshot(binary):
    """The providers and the dated prices of the engine's bundle: var x={base:"<gzip, base64>",dateCosts:[...]}."""
    data = binary.read_bytes()
    # The bundler names the variable anew in every build.
    starts = [found.end() for found in re.finditer(rb'var [\w$]+=\{base:"(?=H4sI)', data)]
    if len(starts) != 1:
        raise ValueError("The engine carries its model data differently: adapt this step")
    start = starts[0]
    end = data.index(b'"', start)
    providers = json.loads(gzip.decompress(base64.b64decode(data[start:end])))
    if not data.startswith(b'",dateCosts:[', end):
        raise ValueError("The engine carries its dated prices differently: adapt this step")
    start, depth, at = end + len(b'",dateCosts:'), 0, end + len(b'",dateCosts:')
    while True:
        depth += (data[at:at + 1] == b"[") - (data[at:at + 1] == b"]")
        at += 1
        if not depth:
            break
    # A JavaScript literal: bare keys, numbers such as .5.
    text = re.sub(r"([{,])(\w+):", r'\1"\2":', data[start:at].decode())
    dated = json.loads(re.sub(r"([:\[,])\.(\d)", r"\g<1>0.\2", text))
    return ({p["info"]["id"]: p for p in providers},
            {(d["providerID"], d["modelID"]): d["cases"] for d in dated})


def released(milliseconds):
    if not milliseconds:
        return ""
    return datetime.datetime.fromtimestamp(milliseconds / 1000, datetime.UTC).isoformat().replace("+00:00", "Z")


def price(tiers):
    base = tiers[0]
    over_in, over_out = [], []
    for tier in tiers[1:]:
        when = {tier["tier"]["type"]: {"gt": tier["tier"]["size"]}}
        over_in.append(dict(when=when, price=tier["input"], cache=tier["cache"]))
        over_out.append(dict(when=when, price=tier["output"]))
    return {"text": dict(input=dict(price=base["input"], cache=base["cache"], overrides=over_in),
                         output=dict(price=base["output"], overrides=over_out))}


def multipliers(mode, base, cases):
    """Prices that change on a date, as the engine's format states them: factors of the base price."""
    out = []
    for case in cases:
        if "date" not in case:
            if case["cost"] != base:
                raise ValueError("A dated price whose fallback is not the base price: adapt this step")
            continue
        first = case["cost"][0]
        if case["cost"][1:] != base[1:]:
            raise ValueError("A dated price that changes a tier: adapt this step")

        def factor(new, old):
            if round(old * (new / old if old else 1) * 1e10) / 1e10 != new:
                raise ValueError("A dated price that no factor gives: adapt this step")
            return new / old if old else 1

        cache = {k: factor(first["cache"][k], base[0]["cache"][k]) for k in ("read", "write")}
        out.append(dict(when=dict(service_tier=dict(equals=mode), date=case["date"]), factor={"text": dict(
            input=dict(price=factor(first["input"], base[0]["input"]), cache=cache),
            output=dict(price=factor(first["output"], base[0]["output"])))}))
    return out


def route(info, model):
    r = dict(sdk=dict(opencodeai=model.get("package") or info["package"]))
    base_url = (model.get("settings") or {}).get("baseURL") or (info.get("settings") or {}).get("baseURL")
    if base_url:
        r["base_url"] = base_url
    compatibility = model.get("compatibility") or {}
    if compatibility:
        r["compatibility"] = {RAW[k]: v for k, v in compatibility.items() if k in RAW}
    capabilities = {}
    if model["capabilities"].get("freeform") is not None:
        capabilities["tools"] = dict(freeform=model["capabilities"]["freeform"])
    if compatibility.get("supportsEffortUpdates"):
        capabilities["effort_updates"] = True
    if compatibility.get("supportsSystemUpdates"):
        capabilities["system_updates"] = True
    if capabilities:
        r["capabilities"] = capabilities
    return {"chat-completions": r}


def raw_model(info, model, reasoning):
    capabilities = model["capabilities"]
    default = (model.get("experimental") or {}).get("defaultVariant")
    if default and reasoning["supported"]:
        reasoning = dict(reasoning, default=dict(type="effort", value=default))
    out = dict(id=model["modelID"], type=model["type"], name=model["name"], release_date=released(model["time"]["released"]),
               status=model["status"], modalities=dict(input=capabilities["input"], output=capabilities["output"]),
               capabilities=dict(tools=dict(supported=capabilities["tools"]), reasoning=reasoning),
               limit={k: v for k, v in model["limit"].items() if v is not None}, cost=price(model["cost"]),
               api=route(info, model))
    if model.get("family"):
        out["family"] = model["family"]
    if capabilities.get("temperature") is not None:
        out["capabilities"]["temperature"] = capabilities["temperature"]
    return out


def entry(provider, specs, dated):
    """The list a run of this provider gets; `specs` names the reasoning of each model that is not a mode."""
    info, pid, models = provider["info"], provider["info"]["id"], {}
    for model in provider["models"]:
        if model["id"] == model["modelID"]:
            models[model["id"]] = raw_model(info, model, specs.get((pid, model["id"]), dict(supported=False)))
    # A mode ("-fast") is a model of its own to the engine and part of its base model in the list.
    base_cost = {m["id"]: m["cost"] for m in provider["models"]}
    for model in provider["models"]:
        base = models.get(model["modelID"])
        if model["id"] == model["modelID"] or base is None:
            continue
        mode, spec = model["id"][len(model["modelID"]) + 1:], {}
        cases = dated.get((pid, model["id"]))
        if cases:
            base["cost"].setdefault("multipliers", []).extend(multipliers(mode, base_cost[model["modelID"]], cases))
        else:
            spec["cost"] = price(model["cost"])
        spec.update({k: model[k] for k in ("body", "headers") if model.get(k)})
        base.setdefault("experimental", {}).setdefault("modes", {})[mode] = spec
    out = {pid: dict(id=pid, name=info["name"], env=provider.get("environment", []), models=models)}
    for name, ids in (provider.get("subscriptions") or {}).items():
        out[name] = dict(id=name, name=name, env=[], models={m["id"]: dict(m) for m in ids})
    return out


def budgets(model):
    def numbers(value):
        if isinstance(value, dict):
            for key, inner in value.items():
                if "budget" in key.lower() and isinstance(inner, int):
                    yield inner
                yield from numbers(inner)

    return {v["id"]: n for v in model["variants"] for n in list(numbers(v))[:1]}


def reasonings(pinned, model):
    """Reasoning specs that could have led to the model's variants, the likeliest first. The engine decides."""
    out = []
    known = pinned.get(model["providerID"], {}).get("models", {}).get(model["id"])
    if known and known.get("reasoning"):
        spec = dict(supported=True)
        for option in known.get("reasoning_options") or []:
            if option["type"] == "toggle":
                spec["toggle"] = True
            if option["type"] == "effort":
                spec["effort"] = [v for v in option.get("values", []) if v not in (None, "null")]
            if option["type"] == "budget_tokens":
                spec["budget"] = {k: option[k] for k in ("min", "max") if k in option}
        out.append(spec)
    elif known:
        out.append(dict(supported=False))
    ids = [v["id"] for v in model["variants"]]
    if not ids:
        return out + [dict(supported=False), dict(supported=True)]
    levels = [i for i in ids if i not in ("none", "thinking")]
    out += [dict(supported=True, effort=ids), dict(supported=True, toggle=True, effort=levels),
            dict(supported=True, toggle=True), dict(supported=True, effort=levels)]
    if "persistent" in ids:
        # The engine makes a variant of this name from the effort "disabled".
        out.append(dict(supported=True, effort=["disabled" if i == "persistent" else i for i in ids]))
    found = budgets(model)
    top = found.get("max", found.get("thinking", found.get("high")))
    if top is not None:
        low = found.get("high", top)
        for budget in (dict(max=top), dict(min=low, max=top), {}, dict(min=low)):
            out += [dict(supported=True, budget=budget), dict(supported=True, toggle=True, budget=budget)]
    return out


class Engine:
    def __init__(self, binary):
        self.binary = binary

    def says(self, providers, listed=None):
        """/api/model and /api/provider of a fresh engine with these providers switched on, by id."""
        config = dict(permission={"*": "deny"}, enabled_providers=providers, plugins=PLUGINS,
                      provider={p: dict(options=dict(apiKey="not-a-key")) for p in providers})
        with tempfile.TemporaryDirectory() as folder, socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
            free.close()
            root, password = Path(folder), secrets.token_hex(16)
            env = {"PATH": os.defpath, "HOME": folder, "TMPDIR": folder, "OPENCODE_SERVER_PASSWORD": password,
                   "OPENCODE_CONFIG_CONTENT": json.dumps(config), "OPENCODE_DB": ":memory:",
                   "OPENCODE_DISABLE_MODELS_FETCH": "true", "OPENCODE_DISABLE_AUTOUPDATE": "true",
                   "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9", "NO_PROXY": "127.0.0.1"}
            env.update({f"XDG_{k}_HOME": str(root / k.lower()) for k in ("CONFIG", "DATA", "CACHE", "STATE")})
            if listed is not None:
                (root / "models.json").write_text(json.dumps(listed))
                env["OPENCODE_MODELS_PATH"] = str(root / "models.json")
            child = subprocess.Popen([str(self.binary), "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                                     env=env, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
            try:
                return self.settled(port, password)
            finally:
                child.kill()
                child.wait()

    def settled(self, port, password):
        # Ready once two answers in a row agree: the engine fills its catalogue beside serving.
        headers = {"Authorization": "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()}
        deadline, before = time.monotonic() + 60, None
        while time.monotonic() < deadline:
            time.sleep(0.5)
            answers = []
            try:
                for path in ("/api/model", "/api/provider"):
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
                    connection.request("GET", path, headers=headers)
                    response = connection.getresponse()
                    if response.status == 200:
                        answers.append(json.loads(response.read())["data"])
                    connection.close()
            except OSError:
                continue
            if len(answers) == 2 and all(answers) and answers == before:
                models, providers = answers
                return ({(m["providerID"], m["id"]): m for m in models}, {p["id"]: p for p in providers})
            before = answers
        raise RuntimeError("The engine did not get ready")


def generate(binary):
    pin = json.loads((ASSETS / "upstream.json").read_bytes())
    with binary.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if digest != pin["release"]["binary_sha256"]:
        raise ValueError("Not the pinned engine")
    pinned = json.loads(gzip.decompress((ASSETS / "models.dev-api.json.gz").read_bytes()))
    providers, dated = snapshot(binary)
    # `entry` states dated prices with their modes only; another one would be lost, unseen until its date. Nothing is
    # lost where all cases name one price (2.6.7 marks promotions so) or the price names no model of the bundle.
    modes = {(p, m["id"]) for p, data in providers.items() for m in data["models"] if m["id"] != m["modelID"]}
    bases = {(p, m["id"]) for p, data in providers.items() for m in data["models"]} - modes
    if any(len({json.dumps(case["cost"], sort_keys=True) for case in dated[key]}) > 1 for key in set(dated) & bases):
        raise ValueError("A dated price that no mode carries: adapt this step")
    engine = Engine(binary)
    own_models, own_providers = engine.says(sorted(providers))
    options = {(p, m["id"]): reasonings(pinned, m) for p, data in providers.items() for m in data["models"]
               if m["id"] == m["modelID"] and (p, m["id"]) in own_models}
    tried = dict.fromkeys(options, 0)
    while True:
        specs = {k: v[tried[k]] for k, v in options.items()}
        whole = {}
        for data in providers.values():
            whole.update(entry(data, specs, dated))
        models, _ = engine.says(sorted(providers), whole)
        wrong = {(p, m["modelID"]) for (p, i), m in own_models.items() if models.get((p, i), {}).get("variants") != m["variants"]}
        again = [k for k in wrong if k in options and tried[k] + 1 < len(options[k])]
        print(f"{len(wrong)} models with other variants, {len(again)} to try another way", flush=True)
        if not again:
            break
        for k in again:
            tried[k] += 1

    # An engine that ignores the file agrees with every list: one with a model less has to show.
    pid = next(p for p in sorted(providers) if sum(k[0] == p for k in own_models) > 1)
    less = entry(providers[pid], specs, dated)
    gone = less[pid]["models"].popitem()[0]
    if (pid, gone) in engine.says([pid], less)[0]:
        raise ValueError("The engine does not read its lists from the file: adapt this step")

    def proven(pid):
        """What a run gets, against the same engine with its whole catalogue."""
        ours = {k: v for k, v in own_models.items() if k[0] == pid}
        ids = sorted(i for _, i in ours)
        if not ids:
            return pid, None, ids
        listed = entry(providers[pid], specs, dated)
        try:
            theirs, rows = engine.says([pid], listed)
        except RuntimeError:
            return pid, None, ids
        # In the engine's order too: ties between releases go by the place in the list.
        same = theirs == ours and list(theirs) == list(ours) and rows.get(pid) == own_providers[pid]
        return pid, listed if same else None, ids

    out = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for pid, listed, ids in pool.map(proven, sorted(p for p in providers if p in own_providers)):
            if listed is not None:
                out[pid] = dict(ids=ids, list=listed)
            else:
                print(f"left out, a run keeps the engine's whole catalogue: {pid} ({len(ids)} models)", flush=True)
    print(f"{len(out)} of {len(own_providers)} providers, {sum(len(p['ids']) for p in out.values())} models")
    return dict(engine=digest, providers=out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--binary", type=Path, required=True, help="the pinned engine's executable")
    parser.add_argument("--output", type=Path, default=ASSETS / "engine-catalog.json.gz")
    args = parser.parse_args()
    # Keys stay in their order: it is the one the lists were proven with.
    text = json.dumps(generate(args.binary.resolve()), separators=(",", ":"))
    args.output.write_bytes(gzip.compress(text.encode(), 9, mtime=0))
