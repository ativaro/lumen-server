import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import {
  ArrowDownToLine,
  CircleAlert,
  CircleCheck,
  CircleDashed,
  LoaderCircle,
  RefreshCw,
  RotateCcw,
  X,
} from "lucide-react";
import { AppIcon } from "./app-icon";
import { api } from "./api";
import { tr, locale, uiLanguage } from "./i18n";
import about from "../../server/lumen_about.json";
import { News } from "./news-list";
import { dailyClock, hourLabel, UpdateCommand } from "./update-setup";
import "./server-updates.css";

type BridgeVersions = Record<"proton_mail" | "proton_dav", { version: string }>;
type Release = {
  bridges?: BridgeVersions;
  sequence: number;
  version: string;
  revision: string;
  schema: number;
  notes: string;
  expires?: number;
};
type Plan = { id: string; offer: string; start: number; end: number };
type Device = { name: string; version?: string; seen?: string };
type Status = {
  available: boolean;
  /** The running build, also where no release manager offers anything. */
  revision?: string;
  manager: string;
  /** False where an update service has no channel to look into: new versions are pushed to it. */
  channel?: boolean;
  renews?: boolean;
  current?: Release;
  previous?: Release;
  candidate?: Release;
  checked_at?: number;
  downloaded?: number;
  mode?: string;
  hour?: number;
  /** A service that knows local time sends null for the original UTC policy. */
  zone?: string | null;
  busy?: boolean;
  /** A cluster: the new version answers, its last check is still on. */
  reopened?: boolean;
  phase?: string;
  message?: string;
  held_sequence?: number;
  held_by_choice?: boolean;
  snapshot?: string;
  rollback?: boolean;
  planning?: boolean;
  invalid?: boolean;
  offer?: string;
  plan?: Plan;
  last_plan?: Plan;
  outcome?: string;
  returnable?: boolean;
  bridge_blocked?: boolean;
  active?: number;
  devices?: Device[];
  /** Why an update did not happen: a sentence Lumen or its release tool wrote. */
  reason?: { de: string; en: string } | null;
};
type Panel = "install" | "later" | "rollback" | "policy";
type Intent = { panel: Panel; target?: Release; offer?: string; impact?: string };
type Body = {
  action?: string;
  sequence?: number;
  start?: number;
  confirmed?: boolean;
  offer?: string;
  id?: string;
  mode?: string;
  hour?: number;
  zone?: string;
};
const titles: Record<Panel, string> = {
  install: "Update installieren",
  later: "Später installieren",
  rollback: "Zur vorigen Version zurück",
  policy: "Updates von selbst",
};
const outcomes: Record<string, string> = {
  missed: "Nicht installiert, die Zeit war vorbei",
  cancelled: "Abgebrochen",
  failed: "Nicht geklappt",
  complete: "Installiert",
  recovered: "Vorige Version läuft wieder",
  started: "Läuft",
  changed: "Andere Version installiert",
};
// Only what both the update service and a cluster report, so that both look the same.
const stages = ["Auf den Start warten", "Sichern und installieren", "Lumen wieder starten"];
const steps: Record<string, number> = {
  scheduled: 0,
  waiting: 0,
  backing_up: 1,
  installing: 1,
  opening: 2,
  renewing: 2,
};
const stamp = (time: number) =>
  new Date(time * 1000).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" });
const slot = (plan: Plan) =>
  stamp(plan.start) + " – " + new Date(plan.end * 1000).toLocaleTimeString(locale(), { timeStyle: "short" });
// A cluster calls a version by its commit: that is an identifier and stays in the technical details.
const named = (release?: Release | null) =>
  release?.version && !release.revision?.startsWith(release.version.split(" ").pop()!) ? release.version : "";
function Dialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = ref.current!;
    node.showModal();
    return () => node.close();
  }, []);
  return (
    <dialog className="su-dialog" ref={ref} aria-labelledby="su-title" onCancel={close}>
      <div className="su-bar">
        <h2 id="su-title">{tr(title)}</h2>
        <button type="button" className="su-plain" onClick={close} aria-label={tr("Schließen")}>
          <X size={19} />
        </button>
      </div>
      {children}
    </dialog>
  );
}
function today(time: string) {
  const [hour, minute] = time.split(":").map(Number),
    date = new Date();
  date.setHours(hour, minute, 0, 0);
  if (date.getHours() !== hour || date.getMinutes() !== minute || date.getTime() <= Date.now()) return null;
  return date.getTime() / 1000;
}
function desktopVersion(value?: string) {
  const parts = value
    ?.match(/^(\d+)\.(\d+)\.(\d+)-(\d+)$/)
    ?.slice(1)
    .map(Number);
  return parts?.every(Number.isSafeInteger) ? parts : undefined;
}
function older(value: string | undefined, minimum?: string) {
  const reported = desktopVersion(value),
    required = desktopVersion(minimum);
  if (!reported || !required) return undefined;
  const difference = reported.findIndex((n, i) => n !== required[i]);
  return difference !== -1 && reported[difference] < required[difference];
}

export function ServerUpdates({ active: visible = true, before }: {
  active?: boolean;
  before: RefObject<number | undefined>;
}) {
  const [status, setStatus] = useState<Status | null>(null),
    [error, setError] = useState(""),
    [sending, setSending] = useState(false);
  const [dialog, setDialog] = useState<Intent | null>(null),
    [time, setTime] = useState("22:00");
  const [mode, setMode] = useState("download"),
    [clock, setClock] = useState(dailyClock);
  const [offline, setOffline] = useState(false),
    [switching, setSwitching] = useState(false);
  const working = useRef(false),
    serial = useRef(0),
    pending = useRef(false);
  function received(next: Status) {
    setStatus(next);
    setError("");
    setOffline(false);
    if (next.plan) setSwitching(false);
    working.current = !!next.busy || (!!next.plan && next.plan.start <= Date.now() / 1000);
    if (working.current || next.plan) {
      before.current ??= next.current?.sequence ?? 0;
      return;
    }
    setSwitching(false);
    const changed = before.current !== undefined && before.current !== (next.current?.sequence ?? 0);
    before.current = undefined;
    if (changed && next.phase === "complete") {
      const here = new URL(location.href);
      here.searchParams.set("app", "settings");
      here.searchParams.set("section", "updates");
      location.replace(here);
    }
  }
  function failed(e: unknown) {
    const code = (e as { status?: number }).status;
    if (working.current && (code === undefined || code >= 500)) {
      setOffline(true);
    } else setError((e as Error).message);
  }
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    if (!visible) return;
    let active = true,
      timer: number;
    async function load() {
      const ticket = ++serial.current;
      if (!pending.current) {
        try {
          const next = await api<Status>("/server-updates");
          if (active && ticket === serial.current) received(next);
        } catch (e) {
          if (active && ticket === serial.current) failed(e);
        }
      }
      if (active) timer = window.setTimeout(load, 4000);
    }
    void load();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [visible, refresh]);
  async function send(body: Body, path = "", method = "POST") {
    if (pending.current) return;
    pending.current = true;
    ++serial.current;
    setSending(true);
    setError("");
    try {
      await api("/server-updates" + path, body, method);
      setDialog(null);
      if (["install", "rollback", "schedule"].includes(body.action || "")) {
        before.current = status?.current?.sequence ?? 0;
        working.current = true;
        setSwitching(true);
      }
      received(await api<Status>("/server-updates"));
    } catch (e) {
      failed(e);
    } finally {
      pending.current = false;
      setSending(false);
    }
  }
  const s = status,
    // "helm": offers are pushed into a cluster and its release computer installs them. The update service says
    // "docker" or "kubernetes": the same steps and buttons, and only Docker has commands for its server.
    cluster = s?.manager === "helm",
    docker = s?.manager === "docker",
    pushed = cluster || s?.channel === false;
  const role = tr(cluster ? "Cluster · Release-Verwaltung" : docker ? "Docker · Lumen-Updater" : "Cluster · Lumen-Updater");
  const phase = s?.phase ?? "",
    plan = s?.plan;
  const candidate = s?.candidate?.sequence !== s?.current?.sequence ? s?.candidate : undefined;
  const bridges = candidate?.bridges ?? s?.current?.bridges;
  const blocked = !!s?.bridge_blocked;
  const automatic = s?.mode === "automatic";
  const local = dailyClock();
  const chooseZone = automatic && s?.zone !== undefined && (s.zone ?? "UTC") !== local.zone;
  const versions = (key: keyof BridgeVersions) =>
    [...new Set([s?.current?.bridges?.[key].version, candidate?.bridges?.[key].version].filter(Boolean))].join(" → ");
  const ready = !!candidate && candidate.sequence === s?.downloaded,
    legacy = !s?.planning;
  const stuck = phase === "recovery_failed" || phase === "opening_failed";
  const busy = !!(sending || s?.busy || offline || switching || stuck);
  const back = s?.rollback && !(ready && s.previous?.sequence === candidate?.sequence) ? s.previous : undefined;
  // A later window only says when; everything from its start on is the update itself.
  const running = plan
    ? plan.start <= Date.now() / 1000
    : switching || !!(s?.busy && (phase in steps || phase === "downloading"));
  // A cluster names one phase until its last check is through: once the new version answers, Lumen is open.
  const reopened = !!s?.reopened && !offline;
  const step = reopened ? 2 : (steps[phase] ?? (switching ? (plan ? 0 : 1) : -1));
  const lapsed = phase === "missed" || (!plan && !!candidate && s?.outcome === "missed");
  // Installed daily, Lumen tries again tomorrow by itself (as for the notice, server_updates.rs): nothing is wrong.
  const missed = lapsed && !automatic;
  const notes = candidate?.notes ?? "";
  // Release metadata is part of the signed notes. Ordinary prose is never interpreted as a version.
  const metadata = /^Lumen-Desktop-Minimum: (\d+\.\d+\.\d+-\d+)$/m;
  const impactLine = /^Lumen-Desktop-Impact: (.+)$/m;
  // "Lumen-News-de: …" is one line of what is new in German; the plain lines are English.
  const translated = /^Lumen-News-(\w+): (.+)$/gm;
  const minimum = notes.match(metadata)?.[1],
    impact = notes.match(impactLine)?.[1],
    own = [...notes.matchAll(translated)].filter((line) => uiLanguage() === line[1]).map((line) => line[2]),
    plain = notes.replace(metadata, "").replace(impactLine, "").replace(translated, ""),
    changes = own.length ? own : plain.split("\n").filter((line) => line.trim());
  const devices = s?.devices ?? [],
    affected = devices.filter((d) => older(d.version, minimum));
  const deviceRisk = affected.length
    ? tr("Ältere Version auf") + " " + affected.map((d) => "„" + d.name + "“").join(", ")
    : "";
  const deviceDetail = impact ?? tr("Empfohlenes Minimum") + " · Lumen Desktop " + minimum;
  // What a restart would cut off is more than tasks (uploads, recordings …): the sentences name no kind.
  const activity =
    s?.active == null || (dialog?.panel === "later" && s.active === 0)
      ? tr("Läuft noch etwas, wartet Lumen, bis es fertig ist.")
      : s.active === 0
        ? tr("Gerade läuft nichts, worauf Lumen warten muss.")
        : tr("Es läuft noch etwas. Lumen wartet, bis es fertig ist.");
  const consequences = JSON.stringify([deviceRisk, s?.mode, s?.returnable]);
  // After a way back the page is older than the sentence, so it brings its English along. One without is the
  // update service's own, whose English is in the catalogue.
  const why = s?.reason ? (s.reason.en && uiLanguage() === "en" ? s.reason.en : tr(s.reason.de)) : "";
  function open(panel: Panel, target = candidate) {
    setDialog({ panel, target, offer: s?.offer, impact: consequences });
    setMode(s?.mode ?? "notify");
    setClock({
      hour: automatic || s?.zone ? s?.hour ?? local.hour : local.hour,
      zone: s?.zone ?? (automatic || s?.zone === undefined ? "UTC" : local.zone),
    });
  }

  // The one thing the card says: a title, and what it means for the person.
  function told(): [string, ...string[]] {
    const installing = tr("Update wird installiert");
    const failedTitle = tr("Das Update hat nicht geklappt");
    if (offline)
      return [installing, tr("Lumen ist gerade kurz nicht erreichbar. Diese Seite macht von selbst weiter.")];
    if (phase === "recovery_failed")
      return [
        failedTitle,
        ...(why ? [why] : []),
        tr("Lumen bleibt vorerst geschlossen. Jemand muss am Server nachsehen."),
      ];
    if (phase === "opening_failed")
      return [tr("Lumen ist noch nicht wieder offen"), tr("Jemand muss am Server nachsehen. Deine Daten bleiben erhalten.")];
    if (phase === "recovering")
      return [failedTitle, tr("Die vorige Version wird wiederhergestellt. Diese Seite macht von selbst weiter.")];
    if (running) {
      if (phase === "waiting")
        return [why ? tr("Das Update wartet noch") : tr("Lumen wartet, bis nichts mehr läuft"), why || activity, cluster ? tr("Danach geht es von selbst weiter.") : tr("Bleibt danach noch Zeit, beginnt das Update von selbst.")];
      if (phase === "downloading") return [tr("Update wird geladen"), tr("Du kannst weiterarbeiten.")];
      if (phase === "scheduled") {
        if (!cluster) return [tr("Update beginnt gleich"), tr("Lumen fängt in wenigen Augenblicken an.")];
        // The server keeps no last contact of the release computer; an order nobody has taken after a while says it.
        return plan && Date.now() / 1000 > plan.start + 300
          ? [
              tr("Das Update hat noch nicht begonnen"),
              tr("Prüfe, ob der Rechner, der die Updates einspielt, eingeschaltet ist. Auch ein laufender Auftrag oder eine offene Rückfrage hält das Update auf."),
            ]
          : [
              tr("Update beginnt gleich"),
              tr("Meist geht es innerhalb einer Minute los."),
              tr("Der Rechner, der die Updates einspielt, muss dafür eingeschaltet sein."),
            ];
      }
      if (reopened) return [tr("Lumen ist wieder offen"), tr("Du kannst weiterarbeiten. Die letzte Prüfung läuft noch.")];
      return [installing, tr("Das dauert meist wenige Minuten."), tr("Diese Seite kannst du offen lassen. Sie macht von selbst weiter.")];
    }
    if (plan)
      return [
        tr("Update geplant"),
        tr("Lumen installiert die neue Version in dieser Zeit: {0}").replace("{0}", slot(plan)),
        ...(cluster ? [tr("Der Rechner, der die Updates einspielt, muss dafür eingeschaltet sein.")] : []),
      ];
    const impossible = tr("Dieses Update lässt sich nicht installieren");
    if (blocked)
      return [
        impossible,
        tr("Es passt nicht zu deinen Mail- und Kalenderdiensten. Lumen bleibt, wie es ist. Wer deinen Server betreut, muss nachsehen."),
      ];
    if (s?.invalid && phase !== "failed")
      return [
        impossible,
        tr(
          pushed
            ? "Es ist abgelaufen. Lumen meldet sich, sobald es wieder bereitliegt."
            : "Die Prüfung ist fehlgeschlagen. Lumen bleibt, wie es ist. Suche später noch einmal.",
        ),
      ];
    if (missed && why) return [tr("Das Update wurde nicht installiert"), why, tr("Lumen ist unverändert.")];
    if (missed)
      return [
        tr("Das Update wurde nicht installiert"),
        tr("Die gewählte Zeit ist vorbei, Lumen ist unverändert. Installiere es, wenn es dir passt."),
        ...(cluster ? [tr("Der Rechner, der die Updates einspielt, muss dafür eingeschaltet sein.")] : []),
      ];
    if (phase === "recovered") {
      if (cluster) return [tr("Die vorige Version läuft wieder"), tr("Du musst nichts tun.")];
      return why
        ? [failedTitle, tr("Die vorige Version läuft wieder."), why, tr("Deine Daten sind da.")]
        : [failedTitle, tr(s?.message), tr("Deine Daten sind da.")];
    }
    if (phase === "failed") {
      // Also a check or download that did not get through: nothing was switched.
      if (!cluster && why) return [tr("Das hat nicht geklappt"), why, tr("Lumen läuft weiter wie bisher.")];
      if (!cluster)
        return [
          tr("Das hat nicht geklappt"),
          tr("Lumen läuft weiter wie bisher. Versuch es noch einmal. Der Grund steht unter „Technische Details“."),
        ];
      // With a reason, what it asks for comes first; the version that failed stays used up until it is offered again.
      return candidate
        ? [failedTitle, ...(why
            ? [why, tr("Lumen läuft mit der bisherigen Version. Wer deinen Server betreut, muss das Update danach neu anbieten.")]
            : [tr("Lumen läuft mit der bisherigen Version. Wer deinen Server betreut, muss nachsehen, bevor du es noch einmal versuchen kannst.")])]
        : [tr("Das Update ist noch nicht bestätigt"), ...(why ? [why] : []), tr("Die neue Version läuft. Wer deinen Server betreut, muss noch nachsehen.")];
    }
    if (phase === "changed")
      return [tr("Auf dem Server läuft eine andere Version"), tr("Sie wurde nicht über diese Seite installiert. Du musst nichts tun.")];
    if (candidate) return [tr("Neue Version da"), ...(phase === "deferred" ? [tr(s?.message)] : lapsed && why ? [why] : [])];
    return [tr("Lumen ist aktuell"), ...(phase === "complete" ? [tr("Das Update ist installiert.")] : [])];
  }
  const [title, ...lines] = told();
  const offered = !offline && !running && !plan && !stuck && candidate && !blocked && !s?.invalid && phase !== "recovering" && !(cluster && phase === "failed");
  const wrong = blocked || s?.invalid || missed || stuck || ["failed", "recovering", "recovered"].includes(phase);
  // A tick reads as done: a version that waits has the download sign.
  const Mark = running || offline ? LoaderCircle : wrong ? CircleAlert : candidate ? ArrowDownToLine : CircleCheck;
  const version = named(s?.current);
  // Without a channel nothing looks: the time says when the last new version was reported.
  const checked = s?.checked_at
    ? tr(pushed ? "Letzte neue Version gemeldet" : "Zuletzt nachgesehen") + ": " + stamp(s.checked_at)
    : "";

  const panel = dialog?.panel,
    start = today(time);
  const scheduling = panel === "later" || (panel === "install" && !legacy);
  const stale =
    scheduling && (!s?.offer || s.offer !== dialog?.offer || dialog.impact !== consequences || !!plan);
  const cancel = (
    <button className="secondary" disabled={sending} onClick={() => setDialog(null)}>
      {tr("Abbrechen")}
    </button>
  );
  const backup = tr("Lumen ist dabei kurz nicht erreichbar. Vorher sichert Lumen, was es für den Weg zurück braucht.");
  // What the one confirmation says, for now and for later alike.
  const databaseCopy = s?.manager === "kubernetes" && (
    <p>{tr("Lumen kopiert die Datenbank auf demselben Datenbankserver. Dateien werden nicht mitgesichert.")}</p>
  );
  const effects = (
    <>
      <p>{backup}</p>
      {databaseCopy}
      {!cluster && <p>{tr(panel === "later" && s?.zone !== undefined
        ? "Das Update wartet, solange die Serversicherung läuft."
        : "Eine laufende Serversicherung wird unterbrochen.")}</p>}
      <p>
        {scheduling ? (
          <>
            {activity} {tr("Dauert das länger als eine Stunde, wird nichts installiert.")}
          </>
        ) : (
          tr("Läuft noch etwas, wird das Update verschoben.")
        )}
      </p>
      {deviceRisk && (
        <p className="su-warn">
          {deviceRisk}. {deviceDetail}
        </p>
      )}
      {panel !== "rollback" && s?.returnable === false && (
        <p>{tr("Zurück geht es danach nur aus einer Sicherung. Neuere Änderungen können dabei verloren gehen.")}</p>
      )}
      {scheduling && automatic && (
        <p>{tr("Danach installiert Lumen neue Versionen nicht mehr von selbst, sondern lädt sie nur.")}</p>
      )}
    </>
  );
  const book = () =>
    void send(
      legacy || panel === "rollback"
        ? { action: panel, sequence: dialog?.target?.sequence }
        : { action: "schedule", offer: dialog?.offer, confirmed: true, start: panel === "later" ? start! : undefined },
    );
  const fact = (label: string, value?: ReactNode) =>
    value ? (
      <>
        <dt>{tr(label)}</dt>
        <dd>{value}</dd>
      </>
    ) : null;
  const release = (value?: Release | null) =>
    value ? [value.version, value.revision].filter(Boolean).join(" · ") : undefined;
  return (
    <div className="server-updates">
      {error && !dialog && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {!s && !error && <p role="status">{tr("Update-Dienst wird geladen …")}</p>}
      {s && !s.available && (
        <div className="su-setup">
          <p>{tr(docker ? "Updates sind noch nicht eingerichtet. Einmalig am Server starten:" : "Es liegt noch kein Update vor.")}</p>
          {docker && <UpdateCommand />}
          {(s.revision || docker) && (
            <details className="su-tech">
              <summary>{tr("Technische Details")}</summary>
              {s.revision && <dl>{fact("Installierte Version", s.revision.slice(0, 9))}</dl>}
              {docker && (
                <p>
                  {tr(
                    "Ein eigener oder privater Kanal wird am Server mit sudo /srv/lumen/lumen updates configure eingerichtet. Zugangsdaten gehören ausschließlich dorthin.",
                  )}
                </p>
              )}
            </details>
          )}
        </div>
      )}
      {s?.available && (
        <>
          {!s.renews && docker && (
            <>
              <p>
                {tr(
                  "Einmal ist noch ein Befehl am Server nötig. Danach installierst du jedes Update von hier aus.",
                )}
              </p>
              <UpdateCommand outdated />
            </>
          )}
          <section className="su-hero">
            <AppIcon name="updater" variant="app" size={64} />
            <div role="status">
              <h2>
                <Mark size={20} aria-hidden className={(wrong ? "su-warn" : "su-ok") + (Mark === LoaderCircle ? " spin" : "")} />
                {title}
              </h2>
              {lines.map((line) => (
                <p key={line}>{line}</p>
              ))}
              {!running && !offline && (
                <small>
                  {[version && tr("Du nutzt Version {0}").replace("{0}", version), checked].filter(Boolean).join(" · ")}
                </small>
              )}
            </div>
            {running && phase !== "downloading" && !stuck && (
              <ol className="su-progress" aria-label={tr("Fortschritt")}>
                {stages.map((label, i) => (
                  <li key={label} aria-current={!offline && i === step ? "step" : undefined}>
                    {i < step ? (
                      <CircleCheck size={18} aria-hidden />
                    ) : i === step && !offline ? (
                      <LoaderCircle size={18} aria-hidden className="spin" />
                    ) : (
                      <CircleDashed size={18} aria-hidden />
                    )}
                    {tr(label)}
                  </li>
                ))}
              </ol>
            )}
            <div className="su-actions">
              {plan ? (
                (phase === "scheduled" || phase === "waiting") && (
                  <button
                    className="secondary"
                    disabled={busy}
                    onClick={() => void send({ action: "cancel", id: plan.id })}
                  >
                    {tr("Update abbrechen")}
                  </button>
                )
              ) : !running && !offline && !stuck ? (
                <>
                  {candidate && !blocked && !s.invalid && !ready && !cluster ? (
                    <button className="primary" disabled={busy} onClick={() => void send({ action: "download" })}>
                      <ArrowDownToLine size={16} />
                      {tr("Herunterladen")}
                    </button>
                  ) : ready && !blocked && !s.invalid && (legacy || s.offer) ? (
                    <>
                      <button className="primary" disabled={busy} onClick={() => open("install")}>
                        {tr("Jetzt installieren")}
                      </button>
                      {!legacy && (
                        <button className="secondary" disabled={busy} onClick={() => open("later")}>
                          {tr("Später")}
                        </button>
                      )}
                    </>
                  ) : null}
                  {!cluster && (!candidate || s.invalid || phase === "failed" || phase === "recovered") &&
                    (pushed ? (
                      <p>{tr("Neue Versionen erscheinen hier von selbst.")}</p>
                    ) : (
                      <button className="secondary" disabled={busy} onClick={() => void send({ action: "check" })}>
                        <RefreshCw size={16} />
                        {tr("Nach Updates suchen")}
                      </button>
                    ))}
                </>
              ) : null}
            </div>
            {offered && changes.length > 0 && (
              <div className="su-changes">
                <h3>
                  {tr("Das ist neu")}
                  {named(candidate) && " · " + tr("Version") + " " + named(candidate)}
                </h3>
                {/* A release note can be a whole paragraph: two lines of the first three, all of it on request. */}
                {changes.slice(0, 3).map((line, i) => (
                  <p key={i}>{line}</p>
                ))}
                {(changes.length > 3 || changes.some((line) => line.length > 80)) && (
                  <details>
                    <summary>{tr("Alles Neue")}</summary>
                    {changes.map((line, i) => (
                      <p key={i}>{line}</p>
                    ))}
                  </details>
                )}
              </div>
            )}
          </section>
          {s.held_sequence != null && s.held_sequence === candidate?.sequence && !running && (
            <p>
              {tr(
                s.held_by_choice
                  ? "Du bist zur vorigen Version zurückgegangen. Diese Version installiert Lumen nicht von selbst noch einmal."
                  : "Diese Version hat beim letzten Mal nicht geklappt. Lumen installiert sie nicht von selbst noch einmal.",
              )}
              {!s.held_by_choice && !wrong && why && " " + why}
            </p>
          )}
          {deviceRisk && offered && (
            <p className="su-warn">
              {deviceRisk}. <span>{deviceDetail}</span>
            </p>
          )}
          {!cluster && (
            <div className="su-row">
              <div>
                <strong>{tr("Updates von selbst")}</strong>
                <small>
                  {s.mode === "notify"
                    ? tr("Lumen sagt dir Bescheid, wenn eine neue Version da ist.")
                    : automatic
                      ? tr("Lumen installiert neue Versionen von selbst, täglich um {0}.").replace("{0}", hourLabel(s.hour ?? 3) + " (" + (s.zone ?? "UTC") + ")")
                      : tr("Lumen lädt neue Versionen von selbst. Wann installiert wird, bestimmst du.")}
                </small>
              </div>
              <button className="secondary" disabled={!!plan} onClick={() => open("policy")}>
                {tr("Ändern")}
              </button>
            </div>
          )}
          {back && !plan && !running && (
            <button className="secondary" disabled={busy} onClick={() => open("rollback", back)}>
              <RotateCcw size={16} />
              {named(back) ? tr("Zurück zu") + " " + named(back) : tr("Zur vorigen Version zurück")}
            </button>
          )}
          <details className="su-tech">
            <summary>{tr("Technische Details")}</summary>
            <dl>
              {fact("Updates über", role)}
              {fact("Installierte Version", release(s.current))}
              {fact("Neue Version", release(candidate))}
              {fact("Vorige Version", release(s.previous))}
              {fact("Proton Mail Bridge", bridges && versions("proton_mail"))}
              {fact("Kalender und Kontakte · experimentell", bridges && versions("proton_dav"))}
              {fact(
                "Zurück nach dem Update",
                candidate && tr(s.returnable ? "Ohne Wiederherstellung möglich" : "Eventuell nur aus einer Sicherung"),
              )}
              {fact("Meldung", s.message && tr(s.message))}
              {fact(
                "Letzter Termin",
                s.last_plan &&
                  slot(s.last_plan) + " · " + tr(lapsed && why ? "Nicht installiert" : (outcomes[s.outcome || phase] ?? "Läuft")),
              )}
              {fact(
                "Mehr dazu",
                // No sentence for it: where the person who looks after the server finds the cause.
                !why &&
                  (missed || ["failed", "recovered", "recovery_failed"].includes(phase)) &&
                  tr(
                    cluster
                      ? "Die Dateien ship-*.log auf dem Rechner, der die Updates einspielt"
                      : docker
                        ? "updater/diagnostic.json im Datenordner von Lumen auf dem Server"
                        : "updater/diagnostic.json auf dem Datenträger des Update-Dienstes",
                  ),
              )}
              {fact("Sicherung", s.snapshot)}
              {fact(
                "Deine Rechner",
                devices.length > 0 &&
                  devices.map((d, i) => (
                    <div key={i}>
                      {[d.name, d.version || tr("Unbekannt"), d.seen && new Date(d.seen).toLocaleString(locale())]
                        .filter(Boolean)
                        .join(" · ")}
                    </div>
                  )),
              )}
            </dl>
          </details>
        </>
      )}
      <News>
        <div className="settings-row">
          <strong>{tr("Lizenz")}</strong>
          <span className="settings-tag">{about.license}</span>
        </div>
      </News>
      {dialog && s && (
        <Dialog title={titles[dialog.panel]} close={() => setDialog(null)}>
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          {(panel === "install" || panel === "rollback") && (
            <>
              {named(dialog.target) && (
                <p>
                  {tr("Version")} <strong>{named(dialog.target)}</strong>
                </p>
              )}
              {effects}
              {stale && <p role="alert">{tr("Die Auswahl ist nicht mehr aktuell. Bitte erneut prüfen.")}</p>}
              <footer>
                {cancel}
                <button className="primary" disabled={busy || !!plan || stale} onClick={book}>
                  {tr(panel === "rollback" ? "Vorige Version installieren" : "Jetzt installieren")}
                </button>
              </footer>
            </>
          )}
          {panel === "later" && (
            <>
              <label>
                <span>
                  {tr("Heute um")}
                  <small>{Intl.DateTimeFormat().resolvedOptions().timeZone}</small>
                </span>
                <input type="time" value={time} onChange={(e) => setTime(e.target.value)} />
              </label>
              {!start && <p role="alert">{tr("Bitte wähle eine spätere Uhrzeit für heute.")}</p>}
              {effects}
              {stale && <p role="alert">{tr("Die Auswahl ist nicht mehr aktuell. Bitte erneut prüfen.")}</p>}
              <footer>
                {cancel}
                <button className="primary" disabled={busy || stale || !start} onClick={book}>
                  {tr("Dann installieren")}
                </button>
              </footer>
            </>
          )}
          {panel === "policy" && (
            <>
              <label>
                {tr("Was soll Lumen tun?")}
                <select value={mode} onChange={(e) => setMode(e.target.value)}>
                  <option value="notify">{tr("Nur Bescheid sagen")}</option>
                  <option value="download">{tr("Herunterladen, ich installiere selbst")}</option>
                  <option value="automatic">{tr("Jeden Tag von selbst installieren")}</option>
                </select>
              </label>
              {mode === "automatic" && (
                <label>
                  {tr("Uhrzeit")}
                  <select value={clock.hour} onChange={(e) => setClock({ ...clock, hour: Number(e.target.value) })}>
                    {Array.from({ length: 24 }, (_, h) => (
                      <option key={h} value={h}>
                        {hourLabel(h)}
                      </option>
                    ))}
                  </select>
                  {!chooseZone && <small>{clock.zone}</small>}
                </label>
              )}
              {mode === "automatic" && chooseZone && (
                <label>
                  {tr("Zeitzone")}
                  <select value={clock.zone} onChange={(e) => setClock({ ...clock, zone: e.target.value })}>
                    <option>{s.zone ?? "UTC"}</option>
                    <option>{local.zone}</option>
                  </select>
                </label>
              )}
              {mode === "automatic" && s.zone !== undefined && <p>{tr("Das Update wartet, solange die Serversicherung läuft.")}</p>}
              <p>{tr("Vor jedem Update prüft Lumen die neue Version.")} {backup}</p>
              {databaseCopy}
              <footer>
                {cancel}
                <button
                  className="primary"
                  disabled={busy || !!plan}
                  onClick={() => {
                    const keepUTC = automatic && s.zone === null && clock.zone === "UTC";
                    const zone = mode === "automatic" && s.zone !== undefined && !keepUTC ? clock.zone : undefined;
                    void send({ mode, hour: clock.hour, zone }, "/policy", "PUT");
                  }}
                >
                  {tr("Einstellung speichern")}
                </button>
              </footer>
            </>
          )}
        </Dialog>
      )}
    </div>
  );
}
