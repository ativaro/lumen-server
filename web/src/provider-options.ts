export const providers = [
  { id: "ollama", keys: "https://ollama.com/settings/keys", name: "Ollama Cloud", url: "https://ollama.com/v1" },
  { id: "anthropic", keys: "https://platform.claude.com/settings/keys", name: "Anthropic · Claude", url: "" },
  { id: "openai", keys: "https://platform.openai.com/api-keys", name: "OpenAI", url: "" },
  /** A model on one's own computer or server: only an address of one's own, as under "Anderer Anbieter". */
  { id: "local", name: "Lokales Modell", url: "" },
  { id: "google", keys: "https://aistudio.google.com/apikey", name: "Google · Gemini", url: "" },
  { id: "openrouter", keys: "https://openrouter.ai/settings/keys", name: "OpenRouter", url: "" },
  { id: "opencode", keys: "https://opencode.ai/zen", name: "OpenCode Zen", url: "" },
];

/** What a choice of provider shows for a saved connection: its own entry, "custom" for any other, "" for none. */
export function choiceOf(saved: { provider: string; base_url: string }) {
  const known = providers.find(p => p.id === saved.provider && (p.id === "local" || p.url === saved.base_url));
  return known?.id ?? (saved.provider ? "custom" : "");
}

/** The address of a model server as a person writes it: `192.168.1.20` becomes `http://192.168.1.20:11434/v1`
 *  (Ollama's port), `rechner:1234` gets `http://` and `/v1`, a full address without a path gets `/v1`. What is no
 *  address stays as written (`isAddress`). */
export function localAddress(written: string) {
  const value = written.trim();
  const [, scheme = "", authority = "", rest = ""] = /^(https?:\/\/)?([^/?#\s]*)([^\s]*)$/i.exec(value) ?? [];
  // `http//rechner` names no computer called "http".
  if (!authority || (!scheme && rest.startsWith("//"))) return value;
  const port = !scheme && !/:\d+$/.test(authority) ? ":11434" : "";
  const full = `${scheme || "http://"}${authority}${port}${rest === "" || rest === "/" ? "/v1" : rest}`;
  return isAddress(full) ? full : value;
}

/** A name or an IP address with at most one port, over http or https. */
export function isAddress(address: string) {
  return /^https?:\/\/(\[[0-9a-f:.]+\]|[\p{L}\p{N}._-]+)(:\d+)?([/?#]\S*)?$/iu.test(address) && URL.canParse(address);
}

/** What an approval is for; text that is no address stands for itself. */
export const originOf = (address: string) => URL.canParse(address) ? new URL(address).origin : address;

/** An address that means the computer it is called from, which here is the Lumen server. */
export function isLoopback(address: string) {
  return URL.canParse(address) && /^(localhost|.*\.localhost|127\..*|\[::1?\]|0\.0\.0\.0)$/.test(new URL(address).hostname);
}
