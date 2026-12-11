import { Fragment, type ReactNode } from "react";
import "@fontsource/dm-sans/400-italic.css";
import { blocks, type Span } from "./chat-words";

/** A message as it reads: marks turned into what they mark, links that open in a tab of their own. `mark` dresses the
 *  plain words (the names that are called). */
export function Words({ text, mark }: { text: string; mark?: (words: string) => ReactNode }) {
  const run = (parts: Span[]): ReactNode[] => parts.map((part, at) =>
    typeof part === "string" ? <Fragment key={at}>{mark ? mark(part) : part}</Fragment>
      : "code" in part ? <code key={at}>{part.code}</code>
        : "link" in part ? <a key={at} href={part.href} target="_blank" rel="noopener noreferrer">{part.link}</a>
          : "strong" in part ? <strong key={at}>{run(part.strong)}</strong> : <em key={at}>{run(part.em)}</em>);
  return <>{blocks(text).map((block, at) => "text" in block ? <p key={at}>{run(block.text)}</p>
    : "code" in block ? <pre key={at} className="ch-code" tabIndex={0}><code>{block.code}</code></pre>
      : <ul key={at} className="ch-bullets">{block.list.map((item, row) => <li key={row}>{run(item)}</li>)}</ul>)}</>;
}
