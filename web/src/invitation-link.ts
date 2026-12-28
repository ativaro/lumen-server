export function invitationToken(hash: string): string {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const tokens = params.getAll("invite");
  return tokens.length === 1 && /^[A-Za-z0-9_-]{43}$/.test(tokens[0]) ? tokens[0] : "";
}

// Servers predating the main address returned just a key or token.
function link(origin: string | undefined, path: string): string {
  return new URL(path, origin || location.origin).href;
}

export function guestLink(key: string, origin?: string): string {
  return link(origin, `/gast#${key}`);
}

export function invitationLink(origin: string | undefined, token: string): string {
  if (!/^[A-Za-z0-9_-]{43}$/.test(token)) throw new Error("Invalid invitation");
  return link(origin, `/#invite=${encodeURIComponent(token)}`);
}
