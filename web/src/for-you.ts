/** „Was braucht mich?“ at the top of the chat list: only what went to the person herself (unread direct messages and
 * unread mentions; a muted chat only with a mention, as its notices), in the list's own order. No ranking: why it needs her, Lumen says when she asks. */
export const forYou = <T extends { kind: string; unread: number; mentioned?: boolean; muted?: boolean }>(chats: T[]) =>
  chats.filter(chat => chat.mentioned || chat.kind === "direct" && chat.unread > 0 && !chat.muted);
