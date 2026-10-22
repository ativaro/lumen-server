import { tr } from "./i18n";

export const aiActions = [
  { id: "summary", title: "Zusammenfassen", prompt: "Fasse den Inhalt verständlich zusammen. Nenne die wichtigsten Aussagen und offenen Punkte. Erfinde keine Informationen." },
  { id: "translate", title: "Übersetzen", prompt: "Übersetze den Inhalt ins Deutsche. Erhalte Bedeutung, Namen, Zahlen und die Gliederung." },
  { id: "describe", title: "Beschreiben & erklären", prompt: "Beschreibe verständlich, worum es in diesem Inhalt geht. Erkläre wichtige Begriffe und Zusammenhänge anhand des Inhalts." },
  { id: "rewrite", title: "Text verbessern", prompt: "Überarbeite den Text für Klarheit, Rechtschreibung und einen natürlichen Ton. Erhalte die ursprüngliche Bedeutung." },
  { id: "bullets", title: "Stichpunkte erstellen", prompt: "Strukturiere die wesentlichen Aussagen als übersichtliche Stichpunkte. Erhalte wichtige Namen, Zahlen und Fristen." },
  { id: "tasks", title: "Aufgaben ableiten", prompt: "Leite aus dem Inhalt konkrete nächste Aufgaben ab. Nenne Zuständige und Fristen nur, wenn sie belegt sind. Kennzeichne fehlende Angaben. Erstelle einen Entwurf, führe keine Aufgabe aus." },
  { id: "extract", title: "Informationen extrahieren", prompt: "Extrahiere Namen, Daten, Beträge, Fristen und offene Fragen in eine übersichtliche Tabelle. Kennzeichne fehlende Informationen statt sie zu erfinden." },
  { id: "compare", title: "Vergleichen", prompt: "Vergleiche die im Inhalt enthaltenen Fassungen oder Alternativen. Nenne Unterschiede, Gemeinsamkeiten und deren Bedeutung. Wenn eine Vergleichsgrundlage fehlt, benenne sie." },
  { id: "review", title: "Handlungsbedarf prüfen", prompt: "Prüfe den Inhalt auf nahende Fristen, offene Entscheidungen, Risiken und konkrete nächste Schritte. Nenne nur belegte Punkte und ihre Bedeutung. Wenn nichts zu tun ist, sage das klar." },
];
const checks = [
  { id: "action", title: "Handlungsbedarf erkennen", prompt: "Enthält der Inhalt konkreten Handlungsbedarf, eine offene Entscheidung oder eine nahende Frist?" },
  { id: "deadline", title: "Fristen erkennen", prompt: "Enthält der Inhalt eine konkrete Frist oder einen Termin, der Aufmerksamkeit benötigt?" },
  { id: "missing", title: "Fehlende Angaben erkennen", prompt: "Fehlen im Inhalt wesentliche Angaben, um die beschriebene Aufgabe auszuführen oder eine Entscheidung zu treffen?" },
  { id: "risk", title: "Risiken erkennen", prompt: "Enthält der Inhalt ein konkretes, belegbares Risiko oder ein Problem, das Aufmerksamkeit benötigt?" },
];
const languages = ["Deutsch", "Englisch", "Französisch", "Italienisch", "Spanisch"];
const translation = (language: string) => tr("Übersetze den Inhalt in diese Zielsprache:") + " " + tr(language) + ". " + tr("Erhalte Bedeutung, Namen, Zahlen und die Gliederung.");

export function AIActionEditor({ value, change, check = false, maxLength = 4096 }: {
  value: string; change: (prompt: string, title?: string) => void; check?: boolean; maxLength?: number;
}) {
  const options = check ? checks : aiActions;
  const language = check ? undefined : languages.find(language => value === translation(language));
  const selected = language ? "translate" : options.find(option => value === tr(option.prompt))?.id ?? "custom";
  return <>
    <label>{tr(check ? "Prüfung auswählen" : "Tätigkeit auswählen")}<select value={selected} onChange={event => {
      const option = options.find(option => option.id === event.target.value);
      if (option) change(tr(option.prompt), tr(option.title));
      else change("", tr(check ? "Eigene Prüffrage" : "Eigener Auftrag"));
    }}><option value="custom">{tr(check ? "Eigene Prüffrage" : "Eigener Auftrag")}</option>
      {options.map(option => <option key={option.id} value={option.id}>{tr(option.title)}</option>)}
    </select></label>
    {!check && selected === "translate" && <label>{tr("Zielsprache")}<select value={language ?? "Deutsch"}
      onChange={event => change(translation(event.target.value), tr("Übersetzen") + " · " + tr(event.target.value))}>
      {languages.map(language => <option key={language} value={language}>{tr(language)}</option>)}
    </select></label>}
    <label>{tr(check ? "Prüffrage an Lumen" : "Auftrag an Lumen")}<textarea rows={4} maxLength={maxLength}
      value={value} onChange={event => change(event.target.value)} /></label>
    <p className="muted">{tr("Diese Anleitung und die gewählte Eingabe gehen beim Ausführen an dein eingestelltes KI-Modell. Du kannst die Anleitung anpassen; Speichern führt nichts aus.")}</p>
  </>;
}
