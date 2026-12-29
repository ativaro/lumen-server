/** „Was braucht mich?“ at the top of the chat list: only what went to the person herself (unread direct messages and
 * unread mentions; a muted chat only with a mention, as its notices), in the list's own order. No ranking: why it needs her, Lumen says when she asks.
 * A chat she left unread herself (`by_hand`) holds nothing new and is not among them. */
export const forYou = <T extends { kind: string; unread: number; by_hand?: boolean; mentioned?: boolean; muted?: boolean }>(chats: T[]) =>
  chats.filter(chat => chat.mentioned || chat.kind === "direct" && chat.unread > 0 && !chat.by_hand && !chat.muted);
