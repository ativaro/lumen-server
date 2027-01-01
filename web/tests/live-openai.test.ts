// What OpenAI's live events mean for the page (web/src/live-openai.ts). The sequences are written after
// developers.openai.com/api/docs/guides/live-conversations.md and live-delegation.md; they are not recordings.
//   node --experimental-strip-types tests/live-openai.test.ts
import assert from 'node:assert/strict';
import { heard, say, step, pieces, type Heard } from '../src/live-openai.ts';

type Event = Record<string, unknown> & { type: string };
const her = (delta: string, start_ms: number): Event => ({ type: 'session.input_transcript.delta', delta, start_ms, end_ms: start_ms + 200 });
const voice = (delta: string, start_ms: number, end_ms: number): Event => ({ type: 'session.output_transcript.delta', delta, start_ms, end_ms });
const delegated = (id: string, offset_ms: number): Event => ({ type: 'session.delegation.created', event_id: 'e-' + id, offset_ms,
  delegation: { id, type: 'delegation', target: 'client' } });
/** Plays the events one after another; what was handed over and what went back to the provider is gathered. */
function play(events: Event[], from: Heard = heard(), now = 1000) {
  let state = from;
  const handed: { delegation: string; text: string }[] = [], sent: Record<string, unknown>[] = [];
  for (const event of events) {
    const next = step(state, event, now);
    state = next.state;
    if (next.hand) handed.push(next.hand);
    sent.push(...next.send ?? []);
  }
  return { state, handed, sent };
}

// One delegation is one order, in her own words exactly as the transcript brought them.
{
  const { state, handed } = play([{ type: 'session.started' }, her('Was steht ', 400), her('heute an?', 800), delegated('d1', 1500),
    delegated('d1', 1500), delegated('d2', 1600)]);
  assert.deepEqual(handed, [{ delegation: 'd1', text: 'Was steht heute an?' }], 'one order; a repeated and an empty delegation make none');
  assert.deepEqual(state.captions, [{ who: 'person', text: 'Was steht heute an?' }]);
}
// A fragment of that sentence that arrives late still belongs to it; what she says after waits for the next one.
{
  const { state, handed } = play([her('Schreib Anna', 400), delegated('d1', 1500), her(' eine Mail', 900), her(' Und noch etwas.', 2000)]);
  assert.deepEqual(handed, [{ delegation: 'd1', text: 'Schreib Anna' }, { delegation: 'd1', text: ' eine Mail' }]);
  assert.deepEqual(play([delegated('d2', 2500)], state).handed, [{ delegation: 'd2', text: 'Und noch etwas.' }]);
}
// The delegation may come before its words: nothing is made up, the words go as they arrive.
{
  const { handed } = play([delegated('d1', 1500), her('Wie spät ist es?', 600)]);
  assert.deepEqual(handed, [{ delegation: 'd1', text: 'Wie spät ist es?' }]);
}
// Words the voice asked nothing of Lumen for are no part of an order once it fell asleep; until then they are.
assert.deepEqual(play([her('Wirf das weg, Tom.', 400), { type: 'session.paused' }, { type: 'session.resumed' }, her('Wie wird das Wetter?', 9000),
  delegated('d1', 9900)]).handed, [{ delegation: 'd1', text: 'Wie wird das Wetter?' }]);
assert.deepEqual(play([her('Lade Ben ein.', 400), voice('Welchen Ben?', 900, 1500), her(' Ben Meier.', 2000), delegated('d1', 2500)]).handed,
  [{ delegation: 'd1', text: 'Lade Ben ein. Ben Meier.' }]);
// The voice speaks as long as its words take; her speaking ends that.
{
  let { state } = play([voice('Einen Moment.', 2000, 3500)], heard(), 10_000);
  assert.equal(state.speaksUntil, 11_500);
  ({ state } = play([voice(' Ich sehe nach.', 3500, 4500)], state, 10_100));
  assert.equal(state.speaksUntil, 12_500, 'what is still to be spoken is not lost');
  ({ state } = play([her('Halt', 4600)], state, 10_200));
  assert.equal(state.speaksUntil, 10_200);
}
// A result goes in parts below the provider's bound, all of it; it counts as read only once the voice spoke after
// the provider took it.
{
  const long = 'Der Termin ist am Dienstag um zehn Uhr. '.repeat(30);
  const out = say(heard(), 'd1', long, true, n => 'out-' + n);
  assert.ok(out.send.length > 1);
  assert.equal(out.send.map(event => event.content).join(''), long, 'nothing is left out');
  for (const event of out.send) {
    assert.equal(event.type, 'session.commentary.append');
    assert.equal(event.delegation_id, 'd1');
    assert.ok(new TextEncoder().encode(event.content as string).length <= 500);
  }
  assert.equal(out.state.reading, 'unread');
  let { state } = play([voice('Einen Moment.', 100, 600)], out.state);
  assert.equal(state.reading, 'unread', 'what it said before does not count');
  ({ state } = play([{ type: 'session.commentary.appended', client_event_id: 'out-1' }, voice('Am Dienstag …', 700, 900)], state));
  assert.equal(state.reading, 'read');
  assert.equal(state.long, true, 'of more than one part nobody can tell that all was said');
}
// A short result the voice spoke is simply read; one she interrupted stays named as whole in the conversation.
{
  const out = say(heard(), 'd1', 'Ja.', true, n => 'out-' + n);
  let { state } = play([{ type: 'session.commentary.appended', client_event_id: 'out-1' }, voice('Ja.', 0, 2000)], out.state);
  assert.deepEqual([state.reading, state.long], ['read', false]);
  ({ state } = play([her('Warte', 100)], state, 1500));
  assert.equal(state.long, true);
}
// Paused, nothing was taken: once the voice is awake again the parts nobody acknowledged go once more, the others not.
{
  const out = say(play([{ type: 'session.paused' }]).state, 'd1', 'A. '.repeat(400), true, n => 'out-' + n);
  assert.equal(out.state.paused, true);
  const { state, sent } = play([{ type: 'session.commentary.appended', client_event_id: 'out-1' }, { type: 'session.resumed' }], out.state);
  assert.equal(state.paused, false);
  assert.deepEqual(sent, out.send.slice(1), 'the unacknowledged parts, with the same ids');
}
// Taken while the voice slept, or overtaken by the next result: nobody can tell that it was said.
{
  const taken = { type: 'session.commentary.appended', client_event_id: 'out-1' };
  const asleep = say(play([{ type: 'session.paused' }]).state, 'd1', 'Ja.', true, n => 'out-' + n);
  let { state } = play([taken, { type: 'session.resumed' }, voice('Gern.', 0, 500)], asleep.state);
  assert.deepEqual([state.reading, state.long], ['read', true], 'it may have spoken about something else');
  ({ state } = play([taken, { type: 'session.paused' }], say(heard(), 'd1', 'Ja.', true, n => 'out-' + n).state));
  assert.equal(state.long, true, 'it fell asleep before it spoke');
  const second = say(say(heard(), 'd1', 'Eins.', true, () => 'one').state, 'd2', 'Zwei.', true, () => 'two');
  assert.equal(second.state.long, true, 'the first one was not heard yet');
}
// A sentence that is not a result (a question waits for her) changes nothing of what was read.
assert.equal(say(heard(), 'd1', 'Lumen wartet.', false, n => 'out-' + n).state.reading, '');
// The provider's refusal of a part and its other errors, and the end of the session.
{
  const out = say(heard(), 'd1', 'Ergebnis.', true, n => 'out-' + n);
  let { state } = play([{ type: 'error', error: { type: 'invalid_request_error', code: 'x', client_event_id: 'out-1' } }], out.state);
  assert.deepEqual([state.reading, state.error], ['failed', false]);
  ({ state } = play([{ type: 'error', error: { type: 'server_error' } }], state));
  assert.equal(state.error, true);
  const end = play([her('Noch etwas', 100), { type: 'session.usage.updated', usage: { seconds: 12 } },
    { type: 'session.closed', reason: 'expired', usage: { seconds: 14 } }, delegated('d9', 900), her('später', 2000)], state);
  assert.deepEqual([end.state.ended, end.state.seconds, end.handed.length], ['expired', 14, 0]);
}
// Parts end after a sentence or a line where one fits, else after a word, else between characters.
assert.deepEqual(pieces('Eins. Zwei drei vier.', 12), ['Eins. ', 'Zwei drei ', 'vier.']);
assert.deepEqual(pieces('a\nbbbbbbbbbb', 8), ['a\n', 'bbbbbbbb', 'bb']);
assert.deepEqual(pieces('ää€€', 4), ['ää', '€', '€']);
assert.deepEqual(pieces('', 4), []);
console.log('Live events: one order per delegation, late words, results in whole parts, pause, errors and end passed.');
