// Safari before 17.4, Firefox before 124 and Chrome before 116 do not have it; the build's target includes them.
// there each request's listener stays on the account's signal until the account changes.
AbortSignal.any ??= (signals: Iterable<AbortSignal>) => {
  const all = new AbortController();
  for (const one of signals) {
    if (one.aborted) { all.abort(one.reason); break; }
    one.addEventListener("abort", () => all.abort(one.reason), { once: true, signal: all.signal });
  }
  return all.signal;
};

// The page knows whom it is serving. A cookie might already belong to another tab's new sign-in.
export let person = "";
let session = new AbortController();
// Without words of its own: whoever shows it has said what happened, and the page loads again.
const changed = () => new DOMException("", "AbortError");

export function changeAccount(id: string) {
  session.abort(changed());
  session = new AbortController();
  person = id;
}

/** Keep the same lifetime for every part of a transfer, including the time spent preparing a file. */
export function accountSignal(signal?: AbortSignal | null, owner = person) {
  if (owner !== person) throw changed();
  return signal ? AbortSignal.any([session.signal, signal]) : session.signal;
}

export function checkAccount(status: number) {
  if (status === 412 && person && !session.signal.aborted) {
    session.abort(changed());
    location.reload();
  }
}

/** JSON and binary requests use the same account check. Never attach an account to an external URL. */
export async function accountFetch(url: string, init: RequestInit = {}) {
  if (!person || !url.startsWith("/api/")) return fetch(url, init);
  const headers = new Headers(init.headers);
  headers.set("X-Lumen-Account", person);
  const signal = accountSignal(init.signal);
  signal.throwIfAborted();
  const response = await fetch(url, { ...init, headers, signal });
  signal.throwIfAborted();
  checkAccount(response.status);
  signal.throwIfAborted();
  return response;
}
