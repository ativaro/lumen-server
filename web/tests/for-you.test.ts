import assert from "node:assert/strict";
import { forYou } from "../src/for-you.ts";

const chats = [
  { id: "group chatter", kind: "group", unread: 5, mentioned: false },
  { id: "mention", kind: "group", unread: 1, mentioned: true },
  { id: "direct", kind: "direct", unread: 2, mentioned: false },
  { id: "read direct", kind: "direct", unread: 0, mentioned: false },
  { id: "muted direct", kind: "direct", unread: 3, mentioned: false, muted: true },
];
assert.deepEqual(forYou(chats).map(chat => chat.id), ["mention", "direct"]);
