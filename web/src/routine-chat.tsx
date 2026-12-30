// „Wenn in einem Chat geschrieben wird“: which chat a routine watches, in the words the chat itself uses for it.
import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Row = { id: string; kind: "direct" | "group"; name: string; members: { id: string }[] };
export type ChatChoice = { id: string; title: string };

/** The chats the person is in, by the names the chat shows: a group by its name, a chat of two by the other person. */
export const chatTitles: Record<string, string> = {};

const say = (text: string, value: string) => tr(text).replace("{0}", () => value);

/** The chats the person is in (null while they load). Whoever is not in one cannot choose it, and the server checks again. */
export function useChats(me: string): ChatChoice[] | null {
  const [chats, setChats] = useState<ChatChoice[] | null>(null);
  useEffect(() => {
    if (!me) return;
    let live = true;
    api<{ chats: Row[]; names: Record<string, string> }>("/chats").then(page => {
      const list = page.chats.map(row => ({
        id: row.id,
        title: row.kind === "group" ? row.name : page.names[row.members.find(member => member.id !== me)?.id ?? ""] ?? tr("Abgeschaltetes Konto"),
      }));
      for (const id of Object.keys(chatTitles)) delete chatTitles[id];
      for (const chat of list) chatTitles[chat.id] = chat.title;
      if (live) setChats(list);
    }, () => { if (live) setChats([]); });
    return () => { live = false; };
  }, [me]);
  return chats;
}

/** What a start on a chat message says in the lists: in which chat, and what narrows it. */
export function watchText(routine: { chat_id?: string | null; senders?: string[]; words?: string[] }): string {
  const title = routine.chat_id ? chatTitles[routine.chat_id] : "";
  return (title ? say("Bei einer Nachricht in „{0}“", title) : tr("Bei einer Nachricht in einem Chat"))
    + (routine.senders?.length ? " " + say("von {0}", routine.senders.join(", ")) : "")
    + (routine.words?.length ? " " + say("mit {0}", routine.words.join(", ")) : "");
}
