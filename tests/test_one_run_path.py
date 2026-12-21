"""Lumen hat einen Lauf-Weg: Auftragstext plus Rechte der Person (Zielbild).

Diese Prüfung hält die Sonderwege fest, die es am 30.11.2026 noch gibt, gelesen aus dem Quelltext.
Jede Liste darf nur kürzer werden: Entfernt eine Stufe einen Sonderweg, verschwindet er hier.
Wer eine Liste verlängern oder die Prüfung lockern müsste, hält an und fragt den Nutzer
(„ein allgemeiner Agent, keine Sonderwege“).
"""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust/src"
HINT = "Kürzer: Liste hier kürzen. Länger: anhalten und den Nutzer fragen (keine Sonderwege)."


def production(name):
    """Der Quelltext einer Datei ohne ihre Tests."""
    return (RUST / name).read_text().split("#[cfg(test)]\nmod tests")[0]


def block(text, start, end):
    """Der Text von `start` bis zum nächsten `end`."""
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def test_one_limit_rule_and_no_time_per_kind_of_run():
    """Stufe 1a: Kein Lauf hat eine eigene Dauer. Es gibt eine Grenzregel (Stillstand, Schritte, Token)."""
    engine = production("taskexec_engine.rs")
    assert re.findall(r"const (\w+): Duration", engine) == [], HINT
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    assert re.findall(r"const (\w+): Limits\b", everything) == ["LIMITS"], HINT
    assert re.findall(r"Progress::new\(([^)]*)\)", everything) == ["LIMITS"], HINT
    # Die Antwortschleife der Engine fährt nur der Lauf eines Auftrags und `taskexec_engine::ask`. Die Bildauswertung und die
    # Testanfragen an ein Modell (Verbindung, Bildmodell) gehen durch `ask`: dieselbe Grenzregel, keine eigene Frist.
    drivers = {str(path.relative_to(RUST)) for path in RUST.rglob("*.rs")
               if re.search(r"engine_response::(exchange|response)\(", production(str(path.relative_to(RUST))))}
    assert drivers == {"taskexec_engine.rs"}, HINT
    assert not re.search(r"deadline|Instant::now\(\)\s*\+", engine + production("provider_models.rs")), HINT
    assert len(re.findall(r"engine_response::(?:exchange|response)\(", engine)) == 2, HINT  # der Lauf und `ask`
    assert len(re.findall(r"taskexec_engine::ask\(", production("provider_models.rs"))) == 2, HINT
    # Der Code-Zug spricht seine Engine über den Runner und nicht über die Antwortschleife. Er hält sich an dieselbe Grenzregel:
    # Er liest die Nachrichten seiner Sitzung und füttert `Progress::default()`; eine Frist oder Dauer eigener Art hat er nicht.
    code = production("taskexec/code.rs")
    assert code.count("Progress::default()") == 1 and "Progress::new" not in code, HINT
    assert not re.search(r"deadline|Instant::now\(\)\s*\+|const \w+: Duration", code), HINT
    clocks = re.findall(r"memory_learning='failed' WHERE memory_learning='running'[^\"]*interval '([^']+)'", production("worker/clock.rs"))
    assert not clocks, HINT
    for path in ("memory_learner.rs", "memory_learning.rs", "learning_session.rs", "taskexec_learning.rs"):
        assert not (RUST / path).exists(), HINT
    assert "lumen.memory.learn" not in production("worker/jobs.rs") + production("worker/clock.rs"), HINT


def test_kinds_of_run_in_the_engine_exchange():
    """Was ein Lauf heute über sich wissen muss, damit der Server ihn anders behandelt."""
    fields = set(re.findall(r"^    pub (\w+):", block(production("taskexec_engine.rs"), "pub(crate) struct Run<'a> {", "\n}\n"), re.M))
    general = {"task", "actor", "generation", "title", "prompt", "model", "persona_choice", "native"}
    assert fields - general == {"ephemeral"}, HINT


def test_no_loop_of_decisions_returns():
    """Stufe 2, Entscheidungsschleife: Ein Lauf mit Diensten ist ein gewöhnlicher Zug. Der Server fragt je Runde keine
    Entscheidung ab, führt nichts im Auftrag des Modells aus und kettet nichts; die Dienste sind Werkzeuge des Laufs
    (`service_tool.rs`), eine Änderung wartet im allgemeinen Warten auf das Ja der Person."""
    assert not (RUST / "taskexec_service.rs").exists(), HINT
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    for word in ("taskexec_service", "decision_schema", "lumen-tools", "service_protocol", "service_schema",
                 "LUMEN_NATIVE_MEMORY_TOOLS", "opted_out"):
        assert word not in everything, (word, HINT)
    assert not (ROOT / "server/engine_contract.json").exists(), HINT
    assert "lumen-tools" not in (RUST / "engine_process.rs").read_text(), HINT
    # Die beiden Werkzeuge der Dienste hängen am Auftrag (`needs`), nicht an einer Art von Lauf.
    tools = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    assert {name for name, spec in tools.items() if spec.get("needs") == "services"} == {"lumen_service_read", "lumen_service_propose"}, HINT


def test_routines_have_no_templates():
    """Eine Routine ist Auftragstext plus Auslöser: keine Vorlage, keine Werkzeugliste je Vorlage, keine feste Art."""
    routines = production("routines.rs")
    assert "template" not in routines and "TEMPLATE" not in routines, HINT
    assert not [name for name in ("day_watch", "initiatives") if (RUST / f"{name}.rs").exists()], HINT
    engine = production("taskexec_engine.rs")
    assert not [word for word in ("overview", "day_watch", "initiative") if word in engine], HINT
    executor = production("taskexec.rs")
    assert not [word for word in ('"summary"', '"backup_check"', '"household_check"') if word in executor], HINT


def test_a_routine_run_has_no_format_of_findings_and_the_server_compares_no_answer():
    """Fund-Format: Ein Routinenlauf ist ein gewöhnlicher Zug. Die Antwort ist das Ergebnis; ob die Person eine Mitteilung bekommt,
    entscheidet das Modell mit `lumen_notification_send`; was frühere Läufe antworteten, liest es mit `lumen_routine_history`.
    Es gibt kein Ergebnis-Schema, keinen eigenen Systemtext, keine Tabelle der Funde und keinen Schlüssel-Abgleich im Server."""
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    for word in ("findings_schema", "routine_findings", "proactive check", "proaktive Prüfung", "fn findings", "findings_value"):
        assert word not in everything, (word, HINT)
    assert not (ROOT / "server/engine_contract.json").exists(), HINT
    assert "/findings" not in production("api.rs"), HINT
    routine = production("taskexec_routine.rs")
    assert not [word for word in ("Evaluation", "fn parse", "fn record", "Deserialize") if word in routine], HINT
    # Der Server arbeitet an keiner Antwort nach: kein `finish`, kein Vergleich mit dem letzten Lauf, keine Projektläufe.
    assert "fn finish" not in routine, HINT
    assert not [word for word in ("last_fingerprint", "project_runs", "project_item_id", "code_flow_receipts") if word in everything], HINT
    assert not [name for name in ("project_runs.rs", "project_schedule.rs") if (RUST / name).exists()], HINT
    # Der Lauf entscheidet nicht nach der Art, sondern nach `watched`: kein Feld und keine Verzweigung „ist Routine“ im Austausch mit der Engine.
    assert "run.routine" not in production("taskexec_engine.rs") and "evaluation" not in production("taskexec.rs"), HINT
    # Die Tabelle fällt mit einer Migration, die bei vorhandenen Zeilen anhält (nichts wird umgeschrieben).
    migration = (ROOT / "server/migrations/267_routine_findings_removed.sql").read_text()
    assert "DROP TABLE routine_findings;" in migration and "RAISE EXCEPTION" in migration and "DELETE" not in migration.upper().replace("ON DELETE", ""), HINT
    # Die Oberfläche kennt keine Liste der Funde mehr.
    detail = (ROOT / "web/src/routine-detail.tsx").read_text()
    assert "/findings" not in detail and "Finding" not in detail, HINT


def test_no_run_kind_of_observation():
    """Mitdenken und Projektbeobachtung: kein Schnappschuss, kein Vergleichslauf, keine eigene Warteschlange."""
    gone = ("taskexec_watch.rs", "project_watch.rs", "observation_prepare.rs", "observation_result.rs")
    assert not [name for name in gone if (RUST / name).exists()], HINT


def test_kinds_of_infrastructure_run():
    """Arten eines Infrastruktur-Laufs, jede mit festem Auftragstext und Verzweigung im Server."""
    arms = block(production("infrastructure.rs"), "let valid = match body.kind.as_str() {", "\n    };\n")
    kinds = {kind for line in arms.splitlines() if "=>" in line for kind in re.findall(r'"(\w+)"', line.split("=>")[0])}
    assert kinds == {"check", "learn", "ask", "draft", "guide", "key"}, HINT


def test_a_button_with_a_text_is_no_kind_of_run():
    """Der Knopf schickt den Namen eines Textes und Kennungen oder Inhalt. Die Datei hält je Name nur den Text; der Server
    füllt ihn aus, fragt nirgends, welcher es ist, und gibt keinem Text eigene Rechte, Werkzeuge oder Fristen."""
    orders = json.loads((ROOT / "server/infrastructure_orders.json").read_text())
    studio = json.loads((ROOT / "server/audio_orders.json").read_text())
    assert orders and studio and all(set(entry) == {"text"} for entry in [*orders.values(), *studio.values()]), HINT
    for entry in studio.values():
        assert set(re.findall(r"{(\w*)}", entry["text"])) <= {"minutes"}, HINT
    for entry in orders.values():
        assert "{systems}" in entry["text"] and set(re.findall(r"{(\w*)}", entry["text"])) <= {"systems", "finding"}, HINT
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    assert not [name for name in orders if name in everything], HINT
    # Die Namen der Audio-Texte heißen auch die zwei Ansichten des Studios („meeting“, „radio“) und kommen darum im Server
    # vor. Wer ausfüllt, nennt keinen von beiden, und den am Auftrag mitgeschriebenen Namen liest niemand: nur, ob es ihn gibt.
    assert not [name for name in studio if f'"{name}"' in production("audio.rs")], HINT
    assert not re.search(r"""->>?\s*'audio'|trace"?\]\["audio"\]""", everything), HINT


def test_a_plan_has_no_time_of_its_own():
    """Stufe 2: Ein Plan wartet auf das Ja so lange wie jeder Lauf, der auf die Person wartet, sieben Tage. Kein Anlegen
    setzt eine eigene Zeit; sie ist die Vorgabe der Spalte."""
    days = re.search(r"const RUN_WAITS_DAYS: i32 = (\d+);", production("service_calls.rs")).group(1)
    defaults = [default for path in sorted((ROOT / "server/migrations").glob("*.sql")) for default in re.findall(
        r"ALTER TABLE infrastructure_proposals ALTER COLUMN expires SET DEFAULT now\(\)\+interval '([^']+)'", path.read_text())]
    assert defaults == [f"{days} days"], HINT
    changes = production("infrastructure_changes.rs")
    assert not [columns for columns in re.findall(r"INSERT INTO infrastructure_proposals\(([^)]*)\)", changes)
                if "expires" in columns], HINT
    assert "expires_in_minutes" not in changes and '"expires_in_days":RUN_WAITS_DAYS' in changes, HINT


def test_a_schedule_has_no_least_distance_of_its_own():
    """Eine Routine, ein Wecken, ein Takt der Code-App und ein Zeitplan der Geräte starten so oft wie jede Minute. Was sie begrenzt, sind die Leitplanken
    der jeweiligen Art (Tagesbudget; für ein Wecken auch Ruhezeit, Leerlauf und ein Zug je Gespräch); ein Mindestabstand
    je Art von Zeitplan wäre ein Sonderweg."""
    for name in ("routines.rs", "wake.rs", "routine_clock.rs", "code_source.rs", "code_library.rs", "device_management.rs"):
        text = production(name)
        assert not re.search(r"\b15\s*\.\.=?\s*525_?600", text), HINT
        assert not [word for word in ("from_secs(900)", "Abstand wählen", "unter 15 Minuten") if word in text], HINT


def test_infrastructure_knows_no_rounds():
    """Eine Arbeit über mehrere Systeme ist ein Auftrag, dessen Text die Systeme nennt; der Server zerlegt und kettet nichts."""
    text = production("infrastructure.rs")
    assert not [word for word in ("fn advance", "fn round", "fn summary_text", "Zusammenschau") if word in text], HINT
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    assert "infrastructure_rounds" not in everything and "advisory_rounds" not in everything, HINT
    assert "writes >= 12" not in production("tool_dispatch.rs"), HINT


def test_tool_rules_by_kind_of_run():
    """Was ein Werkzeugaufruf nach der Art des Laufs entscheidet statt nach den Rechten der Person.

    Stufe 2, Werkzeugkatalog: Ein Lauf hat drei Eigenschaften (Rechte der Person in `permitted`, `watched`,
    ob jemand zuschaut, und ob er Fremdes gelesen hat, `outflow.rs`). Übrig bleibt eine gespeicherte
    Freigabe: `policy` ist, was die Person für einen Automationsschritt gespeichert hat (und „nur lesen“ für
    ein Planen im Code-Zug). Die Code-Turn-Grenze (`code`, eine feste Liste von sieben Werkzeugen) ist mit B1
    des Code-Zugs gefallen: Der Code-Zug hat den einen Katalog nach den Rechten der Person.
    """
    permitted = block(production("tool_dispatch.rs"), "async fn permitted(", "\n    }\n")
    general = {"task", "db", "owner", "generation", "device", "mobile", "watched", "member"}  # wer ruft, ob jemand zuschaut, wer fragt
    assert set(re.findall(r"self\.(\w+)", permitted)) - general == {"policy"}, HINT
    # Keine Liste von Werkzeugen je Art des Laufs; `DENIED` ist nur ein Fehlertext.
    assert set(re.findall(r"crate::(\w+::[A-Z_]+)\b", permitted)) - {"task_read::DENIED"} == set(), HINT
    fields = set(re.findall(r"^    pub (\w+):", block(production("tool_dispatch.rs"), "pub(crate) struct Tools {", "\n}\n"), re.M))
    # `limit` ist die Meldung der einen Grenzregel, die den Lauf beendet hat (`taskexec_engine::LIMITS`). Das Feld stand schon in `Tools`,
    # bevor diese Prüfung geschrieben wurde, und gehört zu keiner Art von Lauf: kein neuer Sonderweg.
    # `waiting` merkt sich, dass eine Anfrage dieses Laufs auf die Antwort der Person wartet (Leitplanke „ein Ja je Plan“, für jeden
    # Lauf gleich; kam mit „Fortsetzen und Warten“). Kein Sonderweg; als allgemeines Feld eingetragen mit dem Ja des Nutzers vom 01.12.2026.
    caller = {"db", "task", "actor", "generation", "owner", "identity", "check", "failed", "limit", "waiting", "remote", "device", "mobile"}
    assert fields - caller == {"policy", "watched", "member"}, HINT
    # Der Vertrag kennt keine Werkzeuglisten je Lauf-Art; Eigenschaften stehen am Werkzeug selbst.
    assert set(json.loads((ROOT / "server/tool_contract.json").read_text())) == {"version", "tools"}, HINT
    assert "TOOLS" not in production("infrastructure.rs") and "RECORDING" not in production("infrastructure.rs"), HINT


def test_the_code_turn_has_the_one_catalogue_without_interim_exceptions():
    """Code-Zug B1: Der Code-Zug hat keine feste Werkzeugliste, kein Feld in `Tools`, keinen Sonderfall im Abfluss und keine Zeile
    „alles erlaubt“ für die Engine. Die vier Projektwerkzeuge hängen mit `needs: code` am Lauf eines Code-Projekts, wie die der Dienste am
    Auftrag; das Planen ist die vorhandene Regel „nur lesen“; die Engine bekommt nur, was ein Lauf braucht, und kein eigenes Web."""
    dispatch = production("tool_dispatch.rs")
    assert not re.search(r"CODE_TOOLS|\bstruct Code\b|Option<Code>|self\.code\b|STDIO_RESULTS|fn keepalive", dispatch), HINT
    assert "code: bool" not in production("outflow.rs") and "code: Option" not in production("taskexec.rs"), HINT
    # Die Befehle des Ausführungsziels gehören dem Zug selbst (`Commands`), nicht dem allgemeinen Werkzeugverteiler.
    assert "stdio" not in dispatch, HINT
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    assert {name for name, spec in contract.items() if spec.get("needs") == "code"} == {
        "lumen_code_git", "lumen_code_material_read", "lumen_code_ports", "lumen_code_result"}, HINT
    assert not any(spec.get("needs") == "resumable" for spec in contract.values()), HINT
    assert '"resumable"' not in dispatch, HINT
    # Die Engine des Zugs: nichts ist erlaubt außer dem Aufgezählten, und OpenCodes eigenes Web (`webfetch`, `websearch`, `codesearch`) steht nicht darunter.
    code = production("taskexec/code.rs")
    permission = block(code, "fn permission(", "\n}\n")
    assert '"*":"deny"' in permission and '"*":"allow"' not in code, HINT
    assert not re.search(r"web|codesearch", permission), HINT


def test_no_decision_is_made_at_the_key_of_a_task():
    """Ob jemand zuschaut, steht einmal am Auftrag (`tasks.watched`, geschrieben beim Anlegen); kein Schlüssel-Präfix entscheidet es."""
    for name in ("acts.rs", "tool_dispatch.rs"):
        text = production(name)
        assert "AUTOMATIC" not in text and not re.search(r'starts_with\("[a-z-]+:"\)|\bkey\.starts_with', text), HINT


def test_one_limit_for_what_a_tool_answers_and_no_list_of_tools_for_it():
    """Stufe 2: Ein Ergebnis wird nicht je Werkzeug gekappt; der Beleg hält es ganz, das Modell liest in Teilen weiter."""
    dispatch = production("tool_dispatch.rs")
    # Die Grenze der Antwort und die des Belegs: je eine, für jedes Werkzeug und jeden Lauf gleich.
    assert re.findall(r"const (\w+LIMIT): usize", dispatch) == ["RESULT_LIMIT", "KEPT_LIMIT"], HINT
    assert re.findall(r"\b160?_?000\b", dispatch) == ["16_000"], HINT  # nur der Wert der einen Grenze, keine zweite Zahl
    for rule in ("fn answer(", "fn kept("):
        assert not re.search(r"\bname\b|starts_with|matches!", block(dispatch, rule, "\n}\n")), HINT


def test_a_subtask_is_no_kind_of_run():
    """Stufe 4, Teilaufträge: Ein Teil ist ein gewöhnlicher Auftrag auf dem einen Lauf-Weg (eine Zeile in `tasks`, eigenes Gespräch, eigene
    Sitzung, dieselbe Grenzregel). Kein Feld dafür in `Run` oder `Tools`, keine eigene Frist, kein eigener Systemtext, keine Werkzeugliste;
    was ein Teil nicht darf, steht als Eigenschaft im Vertrag (`parent_only`) und wird an einer Stelle gelesen; der Server legt Teile nur
    auf den Aufruf des Modells an, kettet nichts und mischt keine Ergebnisse."""
    engine, dispatch = production("taskexec_engine.rs"), production("tool_dispatch.rs")
    run = block(engine, "pub(crate) struct Run<'a> {", "\n}\n")
    tools = block(dispatch, "pub(crate) struct Tools {", "\n}\n")
    # Weder `Run` noch `Tools` kennen den Teil (die beiden Listen der Prüfungen oben bleiben, wie sie sind).
    assert not re.findall(r"^    pub (\w*(?:part|delegat|sub)\w*):", run + tools, re.M | re.I), HINT
    # Wo die Zeile `tasks.delegated_by` überhaupt gelesen wird, bleibt eine kurze, benannte Liste: die Zuordnung (anlegen, Liste, Familie des Abflusses,
    # die Teile eines Laufs im Hinweis). Alles andere fragt die Eigenschaften, die SQL-Funktionen der Migration 269 (`lumen_wrote_text`: Lumens Text,
    # `lumen_awaited`, `lumen_root`, `lumen_family`) benennen. Nie in der Antwortschleife, im Systemtext, im Werkzeugkatalog oder in der Grenzregel.
    readers = sorted(path.name for path in RUST.rglob("*.rs") if "delegated_by" in production(str(path.relative_to(RUST))))
    assert readers == ["subtask.rs", "task_create.rs", "task_read.rs", "taskexec_resume.rs"], HINT
    for name in ("taskexec_engine.rs", "taskexec.rs", "tool_dispatch.rs", "engine_process.rs", "engine_response.rs", "taskexec_routine.rs", "tool_contract.rs"):
        assert not re.search(r"delegated_(?:by|generation)", production(name)), (name, HINT)
    # Kein eigener Systemtext, keine eigene Frist: kein Satz, der zum Teil rät (das Werkzeug steht da, das Modell entscheidet), die eine Grenzregel.
    assert engine.count("lumen_subtask") == 0 and "subtask" not in block(engine, "pub(crate) struct Limits {", "\n}\n"), HINT
    part = production("subtask.rs")
    assert not re.findall(r"const \w+: \w*(?:Duration|Limits)|Duration::|Instant::|interval '", part), HINT
    # Keine Werkzeugliste für Teile: Der Vertrag trägt `parent_only` an jedem Werkzeug, und nur eine Stelle liest es.
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    assert all(isinstance(spec["parent_only"], bool) for spec in contract.values()), HINT
    assert not re.findall(r'"lumen_\w+"', part), HINT
    code = lambda path: path.read_text().split("#[cfg(test)]")[0]  # noqa: E731  (the contract's own tests live in `policy_tests`)
    reading = {path.name: len(re.findall(r'\["parent_only"\]', code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in reading.items() if count} == {"tool_contract.rs": 1}, HINT
    calls = {path.name: len(re.findall(r"\bparent_only\(", code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in calls.items() if count} == {"tool_contract.rs": 1, "subtask.rs": 1}, HINT
    assert len(re.findall(r"subtask::allowed\(", permitted_source())) == 1, HINT
    # Titel, Auftragstext und optionale Quellen, keine Pläne oder Listen von Teilen.
    assert set(contract["lumen_subtask"]["inputSchema"]["properties"]) == {"titel", "auftrag", "quellen"}, HINT
    # Der Server legt einen Teil nur auf den Aufruf des Werkzeugs an, an einer Stelle; die Uhr ändert nur Zustände vorhandener Zeilen und
    # bestimmt weder den nächsten Teil noch fasst sie Ergebnisse zusammen.
    made = {path.name: len(re.findall(r"task_create::part\(", production(str(path.relative_to(RUST))))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in made.items() if count} == {"subtask.rs": 1}, HINT
    assert "INSERT INTO tasks" not in part and not [word for word in ("Zusammenschau", "fn merge", "fn combine", "fn summary", "fn round", "fn advance", "next_part") if word in part], HINT
    assert sum(1 for path in RUST.rglob("*.rs") if "subtask::tick(" in production(str(path.relative_to(RUST)))) == 1, HINT


# Die Werkzeuge, die jeder Lauf mit ihrer Definition gelistet bekommt (`direct` im Vertrag). Ein Skill oder ein fester Text nennt sie beim
# Namen, oder ein Lauf hat kein anderes Werkzeug. Die Liste darf nur kürzer werden.
DIRECT = {
    "lumen_about", "lumen_app_diagnose", "lumen_code_git", "lumen_code_material_read", "lumen_code_ports",
    "lumen_code_result", "lumen_computer_run", "lumen_computer_status",
    "lumen_computer_stop", "lumen_conversation_read", "lumen_devices_list", "lumen_files_read", "lumen_files_search", "lumen_memory_propose",
    "lumen_notes_read", "lumen_notes_search", "lumen_notification_send", "lumen_output_submit", "lumen_subtask", "lumen_tasks_list",
    "lumen_tool_read", "lumen_vault_mcp_propose", "lumen_vault_mcp_status", "lumen_wait", "lumen_wake", "lumen_web_read", "lumen_web_search",
}


def test_tools_are_loaded_on_demand_by_one_property_of_the_tool_for_every_run():
    """Werkzeuge nach Bedarf (`tool_lazy.rs`): Welches Werkzeug mit seiner Definition gelistet wird und welches nur mit dem Namen, steht als
    Eigenschaft `direct` am Werkzeug im Vertrag, wird an einer Stelle gelesen und gilt für jeden Lauf gleich. Keine Werkzeugliste im Quelltext, nichts
    davon in den Rechten, und der Aufruf über `lumen_tool_call` läuft durch denselben Weg wie ein direkter (entpackt am Anfang von `call`)."""
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    runs = {name: spec for name, spec in contract.items() if not spec.get("device_only")}
    assert all(isinstance(spec["direct"], bool) for spec in runs.values()), HINT
    assert {name for name, spec in runs.items() if spec["direct"]} <= DIRECT, HINT
    assert not {"lumen_tool_call", "lumen_tool_describe"} & set(contract), HINT  # die beiden Werkzeuge des Verfahrens haben keine Wirkung, also keinen Vertrag
    code = lambda path: path.read_text().split("#[cfg(test)]")[0]  # noqa: E731
    reading = {path.name: len(re.findall(r'\["direct"\]', code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in reading.items() if count} == {"tool_contract.rs": 1}, HINT
    calls = {path.name: len(re.findall(r"tool_contract::direct\(", code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in calls.items() if count} == {"tool_dispatch.rs": 1}, HINT
    # Das Verfahren kennt keine Werkzeugnamen außer seinen beiden, und die Rechte kennen es nicht.
    assert re.findall(r'"lumen_\w+"', code(RUST / "tool_lazy.rs")) == ['"lumen_tool_describe"', '"lumen_tool_call"'], HINT
    assert not re.search(r'"lumen_tool_(?:call|describe)"', production("tool_dispatch.rs")), HINT
    assert not re.search(r'direct\(|"direct"|tool_lazy', permitted_source()), HINT
    # Entpackt wird einmal, vor allem anderen: die Quittung nennt das echte Werkzeug.
    dispatch = production("tool_dispatch.rs")
    assert len(re.findall(r"tool_lazy::unpack\(", dispatch)) == 1 and len(re.findall(r"tool_lazy::inner\(", dispatch)) == 0, HINT
    assert len(re.findall(r"tool_lazy::inner\(", production("taskexec_resume.rs"))) == 1, HINT


def permitted_source():
    return block(production("tool_dispatch.rs"), "async fn permitted(", "\n    }\n")


def test_a_summary_or_a_listening_script_is_no_kind_of_run():
    """Audio Studio: „Zusammenfassen“ und „Hörskript erstellen“ sind gewöhnliche Aufträge. Die früheren Arten nennt nur
    noch, wer vorhandene Aufträge liest (task_read.rs: nicht erneut ausführbar); ob ein Auftrag aus dem Studio kommt, fragt
    nur, wer dem Studio seine Aufträge zeigt, nie der Lauf. Beide Listen dürfen nur kürzer werden."""
    sources = {str(path.relative_to(RUST)): production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs"))}
    old = [name for name, text in sources.items() if "radio_script" in text or "meeting_summary" in text]
    assert old == ["audio_media.rs", "audio_note.rs", "media_tools.rs", "mobile_events.rs", "task_access.rs", "task_api.rs", "task_read.rs"], HINT
    label = [name for name, text in sources.items() if re.search(r"engine_trace(?:,|->>?)'audio'", text)]
    assert label == ["audio_media.rs", "audio_note.rs", "project_links.rs", "project_sources.rs", "task_access.rs"], HINT
    assert [name for name, text in sources.items() if "audio_orders" in text] == ["audio.rs"], HINT
    # Kein Werkzeug legt ein Skript an: Im Lauf schreibt das Modell den Text selbst.
    assert "media_script" not in "".join(sources.values()) + (ROOT / "server/tool_contract.json").read_text(), HINT


def test_what_a_run_holds_has_no_list_of_tools_that_are_taken_back():
    """Rückgängig kommt aus dem Werkzeug (Stufe „schritte“): Jede gehaltene Änderung ist der Aufruf selbst auf das Ja, und das Werkzeug
    bringt seine Umkehr mit (`_undo`). Es gibt keine Namensliste der Werkzeuge, die der Server zu eigenen Arten von Schritten macht."""
    acts = production("acts.rs")
    assert "fn step_of" not in acts, HINT
    for name in ("lumen_notes_create", "lumen_notification_remind", "lumen_inbox_task_create", "lumen_inbox_organize",
                 "lumen_inbox_change", "lumen_project_link", "lumen_project_task_create", "lumen_project_update"):
        assert f'"{name}"' not in acts, HINT


def test_what_asks_for_her_yes_is_one_card_and_no_kind_of_chat_write():
    """Eine Karte statt einer je Chat-Schreibart (Stufe „karte“): Jeder Plan sagt Frage, Wortlaut, Zeilen und Hinweis gleich
    (`title`, `body`, `lines`, `note`); `tool_approval.rs` kennt weder Nachricht noch Marke noch Gast noch Mitleser, und die
    Seite zeigt nur die eine `ApprovalCard`. Was beim Ja geschieht, tut das Werkzeug selbst (nächste Prüfung)."""
    approval = production("tool_approval.rs")
    assert not re.search(r"mark_chat|guest_chat|READERS_CHANGED|chat_marks|chat_guests|name_guests|'quote'|'readers'|'guest'|'mark'", approval), HINT
    for name in ("tool-approval.tsx", "task-steps.tsx"):
        page = (ROOT / "web/src" / name).read_text()
        assert not re.search(r"\b(?:row|ask|message)\.(?:chat|mark|quote|file|guest|readers|device_name)\b", page), HINT
    assert len(re.findall(r'className="panel approval-card"', (ROOT / "web/src/tool-approval.tsx").read_text())) == 1, HINT


def test_waiting_answering_and_the_page_of_a_run_ask_no_kind_of_plan():
    """Stufe „planfelder“: Was nach dem Ja oder Nein zu zeigen oder zu melden ist, steht im Plan selbst: `notice` (die Mitteilung,
    solange der Lauf wartet), `outcome` (was der Lauf von der Antwort hört) und, vom Ausführenden geschrieben, `effect` (was das Ja
    bewirkte). Das Warten (`taskexec.rs`), die Wiederaufnahme (`taskexec_resume.rs`) und die Lauf-Liste des Chats (`chat.rs`)
    lesen nur diese allgemeinen Felder und verzweigen weder nach einem Planschlüssel noch nach einem Werkzeug."""
    general = {"title", "notice", "outcome", "effect"}
    for name, read in (("taskexec.rs", "notice"), ("taskexec_resume.rs", "outcome"), ("chat.rs", "effect")):
        text = re.sub(r"(?m)^\s*//.*$", "", production(name))  # Kommentare zählen nicht
        keys = set(re.findall(r"confirmation\s*(?:->>?|,|-)\s*'(\w+)'", text))
        assert keys <= general, (name, keys - general, HINT)
        assert read in keys, (name, HINT)
        # Auch unter `effect` liest die Lauf-Liste nur die Markierungen, die das Ja setzte; die Nachricht kennt sie aus dem Chat selbst.
        assert set(re.findall(r"confirmation->'effect'->>?'(\w+)'", text)) <= {"marked", "label"}, (name, HINT)
        assert not re.search(r"jsonb_exists\(\s*(?:\w+\.)?confirmation|guest_chat|mark_chat|['\"]chat_message['\"]|guest_invite|['\"]chat_mark['\"]|"
                             r"tool_approval|lumen_chat_write|lumen_computer|tool_contract::chat|kind == \"", text), (name, HINT)
    # Wer einen Plan stellt, sagt alles davon: `request` nimmt keinen Plan ohne Mitteilung und Antworten.
    approval = production("tool_approval.rs")
    assert "if !complete(plan)" in approval and '"allowed", "declined", "expired"' in approval, HINT


def test_her_yes_runs_the_call_itself_as_its_tool_and_the_approval_names_no_kind_of_chat_step():
    """Stufe „planfeld8“: Wie bei `acts_tool` ist das Ja zu einem Plan der Aufruf selbst, noch einmal, vom Werkzeug ausgeführt
    (`tool::carry`, im Vorgang ihrer Antwort, mit ihrer Sitzung und dem Plan, den sie sah). Ob ihr Ja den Aufruf ausführt, steht als
    Eigenschaft `runs_on_yes` am Werkzeug im Vertrag und wird an einer Stelle gelesen; welches Fenster einer Karte antworten darf, sagt
    der Plan selbst (`window`). `tool_approval.rs` kennt keine Chat-Werkzeuge, keine Funktion je Art des Ja und keine Namensliste."""
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    code = lambda path: path.read_text().split("#[cfg(test)]")[0]  # noqa: E731
    assert all(isinstance(spec.get("runs_on_yes", False), bool) for spec in contract.values()), HINT
    reading = {path.name: len(re.findall(r'\["runs_on_yes"\]', code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in reading.items() if count} == {"tool_contract.rs": 1}, HINT
    calls = {path.name: len(re.findall(r"tool_contract::runs_on_yes\(", code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in calls.items() if count} == {"tool_approval.rs": 1}, HINT
    text = re.sub(r"(?m)^\s*//.*$", "", production("tool_approval.rs"))  # Kommentare zählen nicht
    assert len(re.findall(r"tool::carry\(", text)) == 1, HINT
    assert not re.search(r"chat_tool|chat_marks|chat_guests|tool_contract::chat\(|window\(|settle\(|fn \w*(?:chat|guest|mark)\w*\(", text), HINT
    # Die Schlüssel des Plans, die die Antwort liest: allgemeine Felder und die beiden Schlüssel, die das Rechner-Ja und die Wiederholung
    # schon vor dieser Stufe gespeichert haben (`device`, `repeat`: von mehr als einem Werkzeug gesetzt, nicht je Art). `chat` bleibt nur
    # in `pending()`, weil die installierte Desktop-Anwendung es liest (`desktop_backend.tool_card`). Die Menge darf nur kleiner werden.
    keys = {key for found in re.findall(
        r"confirmation\s*(?:->>?|,|-)\s*'(\w+)'|plan(?:\.0)?\[\"(\w+)\"\]|plan\.0\.get\(\"(\w+)\"\)", text) for key in found if key}
    assert keys <= {"title", "body", "lines", "note", "together", "code", "notice", "outcome", "effect", "window", "renewed",
                    "device", "name", "chat", "repeat", "used"}, (keys, HINT)
    assert text.count("'chat'") == block(text, "pub(crate) async fn pending(", "\n}\n").count("'chat'"), HINT
    # Das Werkzeug trägt sein Ja selbst; die Fenster-Frage und die Ausführung stehen nicht mehr als Funktionen im Chat-Werkzeug.
    chat_tool = production("chat_tool.rs")
    assert not re.search(r"fn (?:window|settle)\b", chat_tool), HINT
    assert len(re.findall(r"fn carry\(", production("tool.rs"))) == 1, HINT


def test_the_collective_tool_for_steps_does_not_return():
    """Stufe C („act“): Jede Änderung ist ihr eigenes Werkzeug und folgt der Stufe ihres Bereichs (`acts::hold`); es gibt kein Sammelwerkzeug
    mit eigenen Arten von Schritten mehr. Den Namen trägt weder der Server noch der Quelltext."""
    assert not [str(path) for path in [*(ROOT / "server").rglob("*"), *RUST.rglob("*.rs")] if path.is_file() and b"lumen_act" in path.read_bytes()], HINT
