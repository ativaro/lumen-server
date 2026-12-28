import type { ReactNode } from "react";
import about from "../../server/lumen_about.json";
import { locale, uiLanguage, tr } from "./i18n";
import "./server-updates.css";

type Entry = (typeof about.news)[number];
/** An entry in the language of the page where it was written in it; else the English one. */
export const newsSaid = (entry: Entry) => uiLanguage() === "de" && entry.de
  ? { lang: "de", children: entry.de }
  : { lang: "en", children: entry.text };

const list = (entries: Entry[]) => <ul className="update-news">
  {entries.map((entry) => <li key={entry.stage}>
    <time dateTime={entry.date}>{new Date(entry.date + "T12:00").toLocaleDateString(locale(), { day: "numeric", month: "long", year: "numeric" })}</time>
    <p {...newsSaid(entry)} />
  </li>)}
</ul>;

/** „Neuigkeiten“: the same list under „Serverupdates“ and „Über Lumen“; `children` stand at its end. */
export function News({ children }: { children?: ReactNode }) {
  return <section className="su-news" aria-labelledby="update-news-title">
    <h2 id="update-news-title">{tr("Neuigkeiten")}</h2>
    {list(about.news.slice(0, 10))}
    <details>
      <summary>{tr("Frühere Änderungen")}</summary>
      {list(about.news.slice(10))}
    </details>
    {children}
  </section>;
}
