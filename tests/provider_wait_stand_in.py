"""A model provider stand-in for tests/test_provider_wait.py: an OpenAI-compatible endpoint on a loopback port
that takes a run through two writing tool steps and then answers, unless it is told to refuse from there on.
It records every request it got."""
import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TEXT = "Fertig: beide Notizen sind angelegt."
NOTES = ("Wartenotiz eins", "Wartenotiz zwei")
PART = "Teilergebnis: 42"
# A summary as the engine's template wants it; anything else fails its compaction.
SUMMARY = ("## Objective\n- Go on.\n## Requirements\n- (none)\n## Decisions\n- (none)\n## Work State\n### Completed\n"
           "- (none)\n### Active\n- (none)\n### Blocked\n- (none)\n## Next Move\n1. (none)\n## Relevant Files\n(none)\n"
           "## Important Context\n- (none)\n")


class Provider:
    def __init__(self):
        #: (status, headers, body) while the provider does not take requests, else None; status 0: the connection ends
        #: without an answer, as where nobody is reached; -1: it says nothing, -2: it stops after the first piece of an
        #: answer, both with the connection left open; 200: it takes the request and says in the stream of its answer
        #: that it cannot (`body`)
        self.refuse = None
        #: (status, headers, body) for every request, also one without tools (a connection check), else None
        self.deny = None
        #: how many tool results the run must have before it is refused
        self.after = len(NOTES)
        #: how many refusals until the provider takes requests again (None: no end), and how long it then thinks
        #: before it answers the first of them
        self.times, self.slow = None, 0
        #: refuse only runs whose own order has these words; None: every run
        self.only = None
        #: refuse only requests for this model; None: every model
        self.refusing = None
        #: for the next tool steps: how many parts of the answer arrive before the connection breaks
        self.cut = []
        #: the same for the next plain answers of a run
        self.cut_answer = []
        #: what a run writes before the tool call it makes with so many tool results, what it thinks there, and its
        #: last words (OpenAI's chat form only)
        self.lead, self.thinking, self.final = {}, "", TEXT
        #: the usage object, in its own form, of an answer that breaks off; None: the same numbers as in a whole one
        self.torn_usage = None
        #: a broken answer ends the connection as if it were whole: no length promised beforehand
        self.clean = False
        #: how long a broken answer's connection stays open after what arrives of it, so that the engine has acted on
        #: that before it sees the break
        self.linger = 0
        #: path and body of every request in Anthropic's or OpenAI's Responses form
        self.typed = []
        #: tool calls sent in Anthropic's or the Responses form, for their ids
        self.replies = 0
        #: the chat a run is ordered to write in
        self.chat = None
        #: called with the body of every request of a run, before it is answered or refused
        self.on_request = None
        #: a test's own model: called with the body of a run's request that is not refused; (tool, arguments) for the
        #: next tool step, or None to answer
        self.script = None
        #: called with the request body just before a refusal is sent
        self.on_refuse = None
        self.requests = []
        #: (tokens, status, body): the model takes no request above so many tokens (four characters each) and answers it
        #: like this, else None; it then reports what it read and writes the engine's summaries
        self.window = None
        #: the window holds the asked answer length too, as vLLM counts it
        self.whole = False
        self.used = 9
        #: (refused, a summary) of every request while there is a window
        self.weighed = []
        #: path, body and headers of every request in Google's Interactions form (Gemini through OpenCode Zen)
        self.interactions = []
        #: status of every request of a run (one with tools), in order
        self.seen = []
        self.origin = ""

    def runs(self):
        return [value for value in self.requests if value.get("tools")]


def _results(value):
    return [message for message in value["messages"] if message["role"] == "tool"]


@contextmanager
def provider():
    state = Provider()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, status, body, headers=()):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def events(self, raw, cut=0):
            """Sends a stream of events; `cut` of them arrive before the connection breaks."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            if not (cut and state.clean):
                # A broken answer promises one byte more, so it breaks even where every event arrived.
                self.send_header("Content-Length", str(len(raw) + bool(cut)))
            self.end_headers()
            if cut:
                raw = b"".join(part + b"\n\n" for part in raw.split(b"\n\n")[:-1][:cut])
                self.close_connection = True
            self.wfile.write(raw)
            if cut and state.linger:
                self.wfile.flush()
                time.sleep(state.linger)

        def usage(self, cut, whole):
            return state.torn_usage if cut and state.torn_usage else whole

        def stream(self, delta, finish, cut=0):
            chunk = {"id": "wait", "object": "chat.completion.chunk", "created": int(time.time()), "model": "warte"}
            usage = self.usage(cut, {"prompt_tokens": state.used, "completion_tokens": 5,
                                     "total_tokens": state.used + 5})
            deltas = delta if isinstance(delta, list) else [delta]
            raw = "".join("data: " + json.dumps({**chunk, **part}) + "\n\n" for part in (
                *({"choices": [{"index": 0, "delta": one, "finish_reason": None}]} for one in deltas),
                {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage}))
            self.events((raw + "data: [DONE]\n\n").encode(), cut)

        def step(self, value, done):
            """The next tool step of a run that writes the two notes, or None where it answers."""
            names = [tool["name"] for tool in value.get("tools") or []]
            if not names or done >= len(NOTES):
                return names, None
            name, arguments = "lumen_notes_create", {"title": NOTES[done], "body": "Test"}
            found = next((tool for tool in names if tool.endswith(f"_{name}")), None)
            if found is None:
                found = next(tool for tool in names if tool.endswith("lumen_tool_call"))
                arguments = {"name": name, "arguments": arguments}
            state.replies += 1
            return names, (found, json.dumps(arguments))

        def cut(self, names, step):
            queue = state.cut if step else state.cut_answer if names else []
            return queue.pop(0) if queue else 0

        def anthropic(self, value):
            """A run that writes the two notes and then answers, as Anthropic's Messages API streams it. Its engine
            closes a tool call with the call's block, before the answer ends."""
            done = sum(part.get("type") == "tool_result" for message in value["messages"]
                       for part in message["content"] if isinstance(part, dict))
            names = [tool["name"] for tool in value.get("tools") or []]
            # A test's own model decides instead, for every request of a run.
            if state.script and names:
                step = state.script(value)
                if step:
                    state.replies += 1
                    step = step[0], json.dumps(step[1])
            else:
                names, step = self.step(value, done)
            if step:
                block, delta, reason = ({"type": "tool_use", "id": f"toolu_{state.replies}", "name": step[0], "input": {}},
                                        {"type": "input_json_delta", "partial_json": step[1]}, "tool_use")
            else:
                block, delta, reason = ({"type": "text", "text": ""},
                                        {"type": "text_delta", "text": TEXT if names else "Titel"}, "end_turn")
            cut = self.cut(names, step)
            usage = self.usage(cut, {"input_tokens": 9, "output_tokens": 5})
            events = (
                {"type": "message_start", "message": {"id": "msg_wait", "type": "message", "role": "assistant",
                                                      "model": value["model"], "content": [], "stop_reason": None,
                                                      "stop_sequence": None, "usage": usage}},
                {"type": "content_block_start", "index": 0, "content_block": block},
                {"type": "content_block_delta", "index": 0, "delta": delta},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None}, "usage": usage},
                {"type": "message_stop"})
            raw = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
            self.events(raw, cut)

        def openai(self, value):
            """The same run as OpenAI's Responses API streams it."""
            done = sum(item.get("type") == "function_call_output" for item in value["input"])
            names, step = self.step(value, done)
            cut = self.cut(names, step)
            base = {"id": "resp_wait", "object": "response", "created_at": int(time.time()), "model": value["model"],
                    "output": []}
            events = [{"type": "response.created", "response": {**base, "status": "in_progress"}}]
            if step:
                item = {"type": "function_call", "id": f"fc_{state.replies}", "call_id": f"call_{state.replies}",
                        "name": step[0]}
                at = {"item_id": item["id"], "output_index": 0}
                events += [
                    {"type": "response.output_item.added", "output_index": 0, "item": {**item, "arguments": ""}},
                    {"type": "response.function_call_arguments.delta", **at, "delta": step[1]},
                    {"type": "response.function_call_arguments.done", **at, "arguments": step[1]},
                    {"type": "response.output_item.done", "output_index": 0,
                     "item": {**item, "arguments": step[1], "status": "completed"}}]
            else:
                text = TEXT if names else "Titel"
                item = {"type": "message", "id": "msg_wait", "role": "assistant", "content": []}
                at = {"item_id": item["id"], "output_index": 0, "content_index": 0}
                events += [
                    {"type": "response.output_item.added", "output_index": 0, "item": {**item, "status": "in_progress"}},
                    {"type": "response.content_part.added", **at,
                     "part": {"type": "output_text", "text": "", "annotations": []}},
                    {"type": "response.output_text.delta", **at, "delta": text},
                    {"type": "response.output_item.done", "output_index": 0, "item": {
                        **item, "status": "completed",
                        "content": [{"type": "output_text", "text": text, "annotations": []}]}}]
            events.append({"type": "response.completed", "response": {**base, "status": "completed", "usage": self.usage(
                cut, {"input_tokens": 9, "output_tokens": 5, "total_tokens": 14})}})
            raw = "".join(f"event: {event['type']}\ndata: {json.dumps({'sequence_number': number, **event})}\n\n"
                          for number, event in enumerate(events)).encode()
            self.events(raw, cut)

        def interaction(self, cut=0):
            """One plain answer as Google's Interactions API streams it."""
            usage = self.usage(cut, {"total_input_tokens": 9, "total_output_tokens": 5, "total_tokens": 14})
            known = {"id": "wait", "model": "gemini"}
            events = (
                {"event_type": "interaction.created", "interaction": {**known, "status": "in_progress"}},
                {"event_type": "step.start", "index": 0, "step": {"type": "model_output"}},
                {"event_type": "step.delta", "index": 0, "delta": {"type": "text", "text": TEXT}},
                {"event_type": "step.stop", "index": 0},
                {"event_type": "interaction.completed",
                 "interaction": {**known, "status": "completed", "usage": usage}})
            raw = "".join(f"event: {event['event_type']}\ndata: {json.dumps(event)}\n\n" for event in events)
            self.events((raw + "data: [DONE]\n\n").encode(), cut)

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if state.deny:
                status, headers, body = state.deny
                return self.send(status, body, headers)
            if state.window:
                tokens, status, body = state.window
                state.used = len(json.dumps([value.get("messages"), value.get("tools")], ensure_ascii=False)) // 4
                # The request for a summary names the tools too: only its last words tell.
                said = json.dumps(value.get("messages", [])[-1:])
                # The first summary of a session, and every later one.
                summary = "summarize the conversation above" in said or "Update the existing checkpoint" in said
                asked = value.get("max_completion_tokens") or value.get("max_tokens") or 0
                over = state.used + (asked if state.whole else 0) > tokens
                state.weighed.append((over, summary))
                if over:
                    return self.send(status, body)
                if summary:
                    return self.stream({"content": SUMMARY}, "stop")
            if "/interactions" in self.path:
                state.interactions.append((self.path, value, {name.lower(): text for name, text in self.headers.items()}))
                return self.interaction(state.cut_answer.pop(0) if state.cut_answer and value.get("tools") else 0)
            path = self.path.split("?")[0]
            if path.endswith(("/messages", "/responses")):
                state.typed.append((path, value))
                return self.anthropic(value) if path.endswith("/messages") else self.openai(value)
            state.requests.append(value)
            if state.on_request and value.get("tools"):
                state.on_request(value)
            tools = [tool["function"]["name"] for tool in value.get("tools") or []]
            done = len(_results(value))
            if not tools:
                return self.stream({"content": "Titel"}, "stop")
            said = " ".join(str(m["content"]) for m in value["messages"] if m["role"] == "user")
            # A second conversation beside the waiting run only talks.
            if "Und du?" in said:
                return self.stream({"content": TEXT}, "stop")
            if (state.refuse and state.times != 0 and done >= state.after and (state.only is None or state.only in said)
                    and state.refusing in (None, value["model"])):
                state.times = state.times and state.times - 1
                status, headers, body = state.refuse
                state.seen.append(status)
                if state.on_refuse:
                    state.on_refuse(value)
                if status <= 0:
                    self.close_connection = True
                    if status == -2:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                        piece = {"id": "wait", "object": "chat.completion.chunk", "created": 0, "model": "warte",
                                 "choices": [{"index": 0, "delta": {"content": "Ich "}, "finish_reason": None}]}
                        self.wfile.write(f"data: {json.dumps(piece)}\n\n".encode())
                        self.wfile.flush()
                    if status:
                        # Until the caller goes away.
                        self.connection.settimeout(900)
                        try:
                            self.connection.recv(1)
                        except OSError:
                            pass
                    return None
                if status == 200:
                    return self.events(f"data: {json.dumps(body)}\n\ndata: [DONE]\n\n".encode())
                return self.send(status, body, headers)
            if state.times == 0:
                time.sleep(state.slow)
                state.slow = 0
            state.seen.append(200)
            if state.script:
                step = state.script(value)
                if not step:
                    return self.stream({"content": TEXT}, "stop", self.cut(tools, False))
                state.replies += 1  # its own id, also where a shortening took the earlier results away
                return self.stream({"tool_calls": [{"index": 0, "id": f"call_{state.replies}", "type": "function",
                                                    "function": {"name": step[0], "arguments": json.dumps(step[1])}}]},
                                   "tool_calls", self.cut(tools, True))
            # A subtask answers with its result; a woken run just answers.
            if "Rechne nach" in said or "Lumen hat sich selbst geweckt" in said:
                # Where the test lets a run write before a step, these read something first.
                if done in state.lead:
                    return self.call(tools, "lumen_notes_search", {"query": "Rechnung"}, done)
                return self.stream({"content": PART if "Rechne nach" in said else TEXT}, "stop")
            if "Schreib in den Chat" in said and not done:
                return self.call(tools, "lumen_chat_write", {"chat": state.chat, "text": "Hallo zusammen"}, done)
            if "leg beide Notizen an" in said and done == 2:
                return self.call(tools, "lumen_notes_create", {"title": NOTES[1], "body": "Test"}, done)
            if "Lies den Chat" in said and done < 2:
                if not done:
                    return self.call(tools, "lumen_chat_read", {"chat": state.chat}, done)
                return self.call(tools, "lumen_notes_create", {"title": NOTES[0], "body": "Test"}, done)
            if "Gib das weiter" in said and not done:
                return self.call(tools, "lumen_subtask", {"titel": "Nachrechnen", "auftrag": "Rechne nach."}, done)
            if "Melde dich" in said and not done:
                return self.call(tools, "lumen_wake", {"action": "set", "titel": "Pakete", "every": {"minutes": 60},
                                                       "auftrag": "Prüfe die Pakete."}, done)
            if "Lege die zwei Notizen an" in said and done < len(NOTES):
                return self.call(tools, "lumen_notes_create", {"title": NOTES[done], "body": "Test"}, done)
            self.stream({"content": state.final}, "stop", state.cut_answer.pop(0) if state.cut_answer else 0)

        def call(self, tools, name, arguments, number):
            """One tool step, as the engine knows the tool: directly, or through the one that calls the others."""
            found = next((tool for tool in tools if tool.endswith(f"_{name}")), None)
            if found is None:
                found = next(tool for tool in tools if tool.endswith("lumen_tool_call"))
                arguments = {"name": name, "arguments": arguments}
            cut = state.cut.pop(0) if state.cut else 0
            words = [{"reasoning_content": state.thinking}] if state.thinking else []
            words += [{"content": state.lead[number]}] if number in state.lead else []
            self.stream([*words, {"tool_calls": [{"index": 0, "id": f"call_{number}", "type": "function",
                                                  "function": {"name": found, "arguments": json.dumps(arguments)}}]}],
                        "tool_calls", cut)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.origin = f"http://127.0.0.1:{server.server_port}"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
