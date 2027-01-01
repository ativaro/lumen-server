// What OpenAI's live events mean for the page, and nothing else: event in, new state, what to hand over and what to
// send back. Names and fields as developers.openai.com/api/docs/guides/live-conversations.md and live-delegation.md
// give them (read 01.01.2027). The voice only hears and speaks: a delegation carries no task text, so the order is her
// transcript.

export type Caption = { who: "person" | "voice"; text: string };
/** What goes back to the provider for the voice to speak. */
export type Part = { type: "session.commentary.append"; event_id: string; delegation_id: string; content: string };
/** Her words for Lumen, under the delegation that asked for them. */
export type Hand = { delegation: string; text: string };
export type Heard = {
  paused: boolean;
  /** Her words no delegation has asked for yet, as the transcript brought them. */
  words: { text: string; start: number }[];
  /** Where the last delegation cut her words: what began before belongs to it, also when it arrives late. */
  cut: number;
  delegation: string;
  delegations: string[];
  captions: Caption[];
  /** The page's clock until which the words the voice has sent take to be spoken. */
  speaksUntil: number;
  /** The provider's count of the session's voice seconds. */
  seconds: number;
  /** Parts the provider has not acknowledged. */
  pending: Part[];
  /** The parts of the last result, and what became of it: "unread" until the voice spoke after the provider took it. */
  result: string[];
  reading: "" | "unread" | "read" | "failed";
  taken: boolean;
  /** The last result went in several parts or she spoke into it: nobody can tell that all of it was said. */
  long: boolean;
  error: boolean;
  /** The provider's reason once it closed the session. */
  ended: string;
};
export const heard = (): Heard => ({
  paused: false, words: [], cut: 0, delegation: "", delegations: [], captions: [], speaksUntil: 0, seconds: 0,
  pending: [], result: [], reading: "", taken: false, long: false, error: false, ended: "",
});

type Event = { type: string; [key: string]: any };
type Step = { state: Heard; hand?: Hand; send?: Part[] };

function caption(captions: Caption[], who: Caption["who"], delta: string): Caption[] {
  const last = captions[captions.length - 1];
  return (last?.who === who ? [...captions.slice(0, -1), { who, text: last.text + delta }] : [...captions, { who, text: delta }]).slice(-2);
}

export function step(state: Heard, event: Event, now: number): Step {
  if (state.ended) return { state };
  switch (event.type) {
    case "session.input_transcript.delta": {
      const text = String(event.delta ?? "");
      if (!text) return { state };
      const start = Number(event.start_ms ?? Infinity);
      // Her speaking ends the voice's.
      const next = { ...state, captions: caption(state.captions, "person", text),
        speaksUntil: Math.min(state.speaksUntil, now), long: state.long || state.speaksUntil > now };
      if (start < state.cut) return { state: next, hand: { delegation: state.delegation, text } };
      return { state: { ...next, words: [...state.words, { text, start }] } };
    }
    case "session.delegation.created": {
      const delegation = String(event.delegation?.id ?? "");
      if (!delegation || state.delegations.includes(delegation)) return { state };
      const cut = Number(event.offset_ms ?? Math.max(0, ...state.words.map(word => word.start)) + 1);
      const text = state.words.filter(word => word.start < cut).map(word => word.text).join("").trim();
      const next = { ...state, delegation, delegations: [...state.delegations, delegation], cut,
        words: state.words.filter(word => word.start >= cut) };
      // Without words of hers there is no order; words still under way follow as late ones.
      return text ? { state: next, hand: { delegation, text } } : { state: next };
    }
    case "session.output_transcript.delta":
      return { state: { ...state, captions: caption(state.captions, "voice", String(event.delta ?? "")),
        speaksUntil: Math.max(state.speaksUntil, now) + Math.max(0, Number(event.end_ms ?? 0) - Number(event.start_ms ?? 0)),
        reading: state.reading === "unread" && state.taken ? "read" : state.reading } };
    case "session.commentary.appended": {
      const id = String(event.client_event_id);
      return { state: { ...state, pending: state.pending.filter(part => part.event_id !== id),
        taken: state.taken || state.result.includes(id) } };
    }
    case "session.paused":
      // It fell asleep before it spoke: what it says later may be about something else. Words it asked nothing of
      // Lumen for by now were no order.
      return { state: { ...state, paused: true, words: [], long: state.long || state.reading === "unread" } };
    case "session.resumed":
      // What came while the voice slept and was not taken goes once more, under the same ids.
      return { state: { ...state, paused: false }, send: state.pending };
    case "session.usage.updated":
      return { state: { ...state, seconds: Number(event.usage?.seconds ?? state.seconds) } };
    case "session.closed":
      return { state: { ...state, ended: String(event.reason || "closed"), seconds: Number(event.usage?.seconds ?? state.seconds) } };
    case "error": {
      const id = String(event.error?.client_event_id ?? "");
      if (!state.pending.some(part => part.event_id === id)) return { state: { ...state, error: true } };
      return { state: { ...state, pending: state.pending.filter(part => part.event_id !== id),
        reading: state.result.includes(id) ? "failed" : state.reading } };
    }
    default:
      return { state };
  }
}

/** `text` for the voice to speak, in parts the provider takes. `result`: it is an answer she has to hear about; a
 *  question that waits for her is not. */
export function say(state: Heard, delegation: string, text: string, result: boolean, id: (part: number) => string): { state: Heard; send: Part[] } {
  const send: Part[] = state.ended ? [] : pieces(text).map((content, index) =>
    ({ type: "session.commentary.append", event_id: id(index + 1), delegation_id: delegation, content }));
  if (!send.length) return { state, send };
  const next = { ...state, pending: [...state.pending, ...send] };
  if (!result) return { send, state: next };
  // Of several parts, while it sleeps or over a result not heard yet, nobody can tell what was said.
  const long = send.length > 1 || state.paused || state.reading === "unread" || state.reading === "failed";
  return { send, state: { ...next, result: send.map(part => part.event_id), reading: "unread", taken: false, long } };
}

/** The provider takes 500 tokens an append. A token is at least one byte, so 500 bytes always fit: cut after a sentence
 *  or a line where one does, else after a word. Joined, the parts are the text. */
export function pieces(text: string, bytes = 500): string[] {
  const encoder = new TextEncoder(), parts: string[] = [];
  let rest = text;
  while (encoder.encode(rest).length > bytes) {
    let fits = 0, used = 0;
    for (const char of rest) {
      used += encoder.encode(char).length;
      if (used > bytes) break;
      fits += char.length;
    }
    const head = rest.slice(0, fits);
    const after = (ends: RegExp) => {
      let at = 0;
      for (const match of head.matchAll(ends)) at = match.index + match[0].length;
      return at;
    };
    const cut = after(/[.!?…。！？]["“”')\]]*\s+|\n/g) || after(/\s+/g) || fits;
    parts.push(rest.slice(0, cut));
    rest = rest.slice(cut);
  }
  if (rest) parts.push(rest);
  return parts;
}
