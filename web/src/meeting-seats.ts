// Who has a picture when not everyone fits: whoever keeps one stays where they are, whoever comes takes the place that
// fell free. So nothing jumps when someone else speaks (web/tests/meeting-seats.test.ts).
export function seats(before: string[], wanted: string[]) {
  const fresh = wanted.filter(id => !before.includes(id));
  return [...before.flatMap(id => wanted.includes(id) ? [id] : fresh.splice(0, 1)), ...fresh];
}
