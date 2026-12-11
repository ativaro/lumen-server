// What this browser keeps of a sign-in, so that Lumen also opens without a connection. "Abmelden" takes it away.
import { api, setCsrf, type Profile } from "./api";

const kept = "lumen:signed-in";
/** Holds the key of a session that was signed out without a connection, until the server has heard of it. */
export const signingOut = "lumen:sign-out";

/** No answer at all, or only the gateway's. */
export const noAnswer = (error: unknown) => error instanceof TypeError || (error as Error).name === "TimeoutError"
  || [502, 503, 504].includes((error as { status?: number }).status ?? 0);

export function remembered<T extends Profile = Profile>(): T | null {
  try { return JSON.parse(localStorage.getItem(kept) ?? "null") as T | null; } catch { return null; }
}
export function remember(profile: Profile) {
  // Signed out in another tab without a connection: nothing comes back.
  try { if (!localStorage.getItem(signingOut)) localStorage.setItem(kept, JSON.stringify(profile)); }
  catch { /* A full store: then no start without a connection. */ }
}
export function forgetSignIn(owner: string) { if (remembered()?.user.id === owner) localStorage.removeItem(kept); }

/** Ends a session that was signed out without a connection. Throws as long as the server does not answer. */
export async function endSignedOut() {
  const key = localStorage.getItem(signingOut);
  if (!key) return;
  setCsrf(key);
  try { await api("/auth/logout", {}, "POST", AbortSignal.timeout(4000)); }
  // 401: it is over already. 403: the browser is signed in anew since.
  catch (error) { if (![401, 403].includes((error as { status?: number }).status ?? 0)) throw error; }
  finally { setCsrf(""); }
  localStorage.removeItem(signingOut);
}
