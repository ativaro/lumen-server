# Models on your own computer or server

Lumen can work with a model you run yourself in Ollama, LM Studio, llama.cpp
(`llama-server`) or vLLM. The Lumen server calls that program over your network,
so the program has to be reachable from the server.

In Lumen: **Settings → AI and models → Local model**. Type the address of the
computer, for example `192.168.1.20` (Lumen adds `http://`, Ollama's port and
`/v1`) or `192.168.1.20:1234`. The server administrator allows that one address,
directly on the page. `localhost` and `127.0.0.1` mean the Lumen server itself
and are refused: when the model runs on the same machine, use the machine's
network address and let the program listen on it.

## Through Lumen Desktop, without opening the program

This needs Lumen Desktop 1.2.0-278 or newer. On such a computer the program may stay on `127.0.0.1`. Open
**Commands on this computer** in Lumen Desktop and tick **Lumen may use this
computer’s AI model**. In Lumen, choose **Local model** and then the computer.
No administrator approval is needed and no port is opened: Lumen Desktop asks
the server for requests and sends the answers back.

Only your own paired computer can be chosen, and only your runs use it.
Removing the tick or disconnecting the device stops it at once, also in the
middle of an answer. When the model on that computer gives Lumen no answer, for
example because the computer is off or asleep, your AI program is not running
there or you removed the tick, your replacement model takes over where you chose
one, and your text then goes to its provider. Without one the task waits and goes
on once the model answers again. The table below is for the other way, where the
Lumen server reaches the program over the network.

## Make the program reachable

| Program | Usual port | Listen on the network | Larger window |
|---|---|---|---|
| Ollama | 11434 | `OLLAMA_HOST=0.0.0.0`, or "Expose Ollama to the network" in the app | `OLLAMA_CONTEXT_LENGTH=32768`, or "Context length" in the app |
| LM Studio | 1234 | "Serve on Local Network", or `lms server start --bind 0.0.0.0` | context length when loading the model |
| llama.cpp | 9931 (older versions 8080) | `llama-server --host 0.0.0.0` | `-np 1 -c 32768` |
| vLLM | 8000 | listens on all addresses by default | `--max-model-len 32768` |

Restart the program after changing a setting, and open the port in that
computer's firewall if it has one.

**Window.** Lumen sends its instructions and tools with every task, about
10,000 tokens before your own words. Give the model a window of 32,768 tokens or
more. The page says so when the window is too small for tasks. llama.cpp divides
`-c` among the requests it serves at once, hence `-np 1`. Some programs
start with much less; Ollama, for one, uses 4,096 tokens on graphics cards with
less than 23 GiB, and may silently drop older parts of a request that does not
fit. Lumen asks for the window when it tests the connection: after changing it,
test the connection again.

**Tools.** Tasks need a model that calls tools. For most models vLLM also needs
`--enable-auto-tool-choice --tool-call-parser <parser>` for it.

**Waiting.** A large model takes a while to load. A model that sends nothing
for five minutes is asked again, the same as at every other address. When Lumen
tests the connection and no answer comes, or the program answers with a fault of
its own (a 5xx status, say while a model loads or when it does not fit into
memory), it asks a few times, then says that the model did not answer in time
and that you can try again or choose another model; it does not go on to the
next model by itself then. In a task or conversation, if the model stays silent,
your replacement model takes over where you chose one, else the task waits and
is tried again later. A reverse proxy in front of Lumen may end the request
sooner (nginx does after one minute by default); give it more time if the first
check fails that way.

## Who else can use it

A program that listens on the network answers everyone on that network, with or
without Lumen. llama.cpp (`--api-key`), vLLM (`--api-key`) and LM Studio (API
token) can ask for a key, which you enter in Lumen as the optional API key;
Ollama has none. Do not open these ports to the internet. The connection from
Lumen is unencrypted unless the program is served over `https://`.
