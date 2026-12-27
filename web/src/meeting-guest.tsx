// What a guest link opens (/gast#key): no account and no sign-in, this one meeting and nothing else of Lumen.
import { Suspense, useEffect, useState } from "react";
import { api } from "./api";
import { GuestChat } from "./chat-guests";
import { locale, tr } from "./i18n";
import { Loading } from "./loading";
import { later } from "./ui";
import "./meeting.css";

const MeetingRoom = later(() => import("./meeting").then(module => ({ default: module.MeetingRoom })));

export function Guest() {
  const key = location.hash.slice(1);
  // A key of three parts lets into a chat, one of two into a single meeting.
  return key.split(".").length === 3 ? <GuestChat guestKey={key} /> : <MeetingGuest meetingKey={key} />;
}

function MeetingGuest({ meetingKey: key }: { meetingKey: string }) {
  const [found, setFound] = useState<{ title: string; by: string; starts: string | null; script: boolean; recording: boolean }>();
  const [refused, setRefused] = useState<Error & { status?: number }>();
  // Asked again while she waits at the door; what was found stays where a later question is refused.
  const look = () => void api<NonNullable<typeof found>>("/meetings/guest", { key }).then(setFound, setRefused);
  useEffect(look, [key]);
  if (found) {
    const title = found.title || tr("Besprechung");
    const starts = found.starts && new Date(found.starts).toLocaleString(locale(), { weekday: "long", day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" });
    return <main className="mt-page"><Suspense fallback={<Loading />}>
      <MeetingRoom title={title} scripted={found.script} recorded={found.recording} look={look} invite={{ heading: tr("{0} lädt dich ein").replace("{0}", () => found.by), detail: [title, starts].filter(Boolean).join(" · ") }}
        enter={name => api("/meetings/guest/join", { key, name })} />
    </Suspense></main>;
  }
  const dead = refused?.status === 404;
  return <main className="mt-page"><div className="mt">
    <p className="mt-brand"><img src="/app-icons/web/lumen-mark.svg" alt="" width="30" height="30" />Lumen</p>
    {!refused ? <Loading /> : <div className="mt-after">
      <h1>{dead ? tr("Dieser Link gilt nicht mehr") : refused.message}</h1>
      {dead ? <p className="mt-hint">{tr("Die Besprechung ist beendet oder der Link wurde erneuert. Frag die Person, die dich eingeladen hat, nach einem neuen.")}</p>
        : <div className="mt-actions"><button type="button" className="mt-primary" onClick={() => location.reload()}>{tr("Erneut versuchen")}</button></div>}
    </div>}
  </div></main>;
}
