export function invitationToken(hash: string): string {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const tokens = params.getAll("invite");
  return tokens.length === 1 && /^[A-Za-z0-9_-]{43}$/.test(tokens[0]) ? tokens[0] : "";
}

export function invitationLink(origin: string, token: string): string {
  if (!/^[A-Za-z0-9_-]{43}$/.test(token)) throw new Error("Invalid invitation");
  return new URL(`/#invite=${encodeURIComponent(token)}`, origin).href;
}
