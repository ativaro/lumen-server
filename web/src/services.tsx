import { useEffect, useState, type FormEvent } from "react";
import { KeyRound, Plus, LockKeyhole } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import { RemoteMCP } from "./remote-mcp";
import { AllowAddresses, missingSignIn, signInAddress, SignInFields } from "./service-setup";
type Action = (fn: () => Promise<unknown>) => Promise<void>;
type Operation = { id: string; title: string; method: string; path: string };
type Service = {
  id: string;
  title: string;
  origin: string;
  revision: number;
  always_on: boolean;
  unlocked: boolean;
  operations: Operation[];
  /** How the token is sent now; the text in front of it, an ID and a secret stay on the server. */
  sent?: { auth: string; header: string; prefix: string; text: boolean; token_url?: string; scope?: string };
};
const sendings: Record<string, string> = { bearer: "Bearer", api_key: "In einer eigenen Kopfzeile", token_pair: "Token-ID + Secret", client_credentials: "Anwendungs-ID + Geheimnis" };
const saved: Record<string, string> = {
  accepted: "Gespeichert. Der Dienst hat den Schlüssel angenommen.",
  unclear: "Gespeichert. Die Antwort des Dienstes zeigt nicht, ob er den Schlüssel angenommen hat.",
};
const first = (): Operation[] => [{ id: "status", title: "", method: "GET", path: "" }];
type Call = {
  id: string;
  service_id: string;
  service_revision: number;
  title: string;
  origin: string;
  operation: string;
  body: object;
  state: string;
  result: unknown;
  status_code: number | null;
  expires: string;
};
const callStates: Record<string, string> = {
  pending: "Wartet auf deine Erlaubnis",
  executing: "Wird ausgeführt",
  completed: "Vom Dienst angenommen",
  uncertain: "Ausgang unklar – im Dienst prüfen",
  failed: "Fehlgeschlagen",
  declined: "Abgelehnt",
};
export function Services({
  admin,
  action,
}: {
  admin: boolean;
  action: Action;
}) {
  const [services, setServices] = useState<Service[]>([]),
    [calls, setCalls] = useState<Call[]>([]),
    [origins, setOrigins] = useState<
      { origin: string; host_managed: boolean }[]
    >([]);
  const [creating, setCreating] = useState(false),
    [auth, setAuth] = useState("bearer"),
    [address, setAddress] = useState(""),
    [signInUrl, setSignInUrl] = useState(""),
    [scope, setScope] = useState(""),
    [busy, setBusy] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [remoteRefresh, setRemoteRefresh] = useState(0);
  const [operations, setOperations] = useState<Operation[]>(first);
  // The access that is being changed, why the service did not take the changed key, and what the last save said.
  const [editing, setEditing] = useState<Service | null>(null),
    [refused, setRefused] = useState(""),
    [done, setDone] = useState("");
  // A link from elsewhere (Infrastruktur: „In den Dienstzugängen ändern“) names the access to change.
  const wanted = new URLSearchParams(location.search).get("connection");
  const refresh = async () => {
    const [s, c, o] = await Promise.all([
      api("/services"),
      api("/services/calls"),
      api("/services/origins"),
    ]);
    setServices(s);
    setCalls(c);
    setOrigins(o);
    setRemoteRefresh(value => value + 1);
  };
  const run = async (fn: () => Promise<unknown>) => {
    if (busy) return;
    setBusy(true);
    try {
      await action(async () => {
        await fn();
        await refresh();
      });
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    action(refresh);
  }, []);
  const change = (service: Service | null) => {
    setEditing(service);
    setCreating(false);
    setRefused("");
    setDone("");
    setAuth(service ? "" : "bearer");
    setAddress(service?.origin ?? "");
    setSignInUrl(service?.sent?.token_url ?? "");
    setScope(service?.sent?.scope ?? "");
    setOperations(service ? service.operations : first());
    if (!service && wanted) {
      const url = new URL(location.href);
      url.searchParams.delete("connection");
      history.replaceState(history.state, "", url);
    }
  };
  useEffect(() => {
    // Read anew: the access may have been made or changed after this page was loaded.
    if (wanted)
      void action(async () => {
        const list = await api<Service[]>("/services");
        setServices(list);
        const service = list.find((row) => row.id === wanted);
        if (service) change(service);
      });
  }, [wanted]);
  const httpsOrigins=origins.filter(o=>o.origin.startsWith("https://"));
  // The stored text before the token and a stored ID stay with the address they were entered for: at another one
  // they are entered anew, so their fields are there.
  const elsewhere = Boolean(editing) && address !== editing?.origin, was = editing?.sent?.auth;
  const moved = Boolean(editing?.sent?.text) && elsewhere;
  const again = !elsewhere ? "" : moved ? "api_key" : was === "token_pair" || was === "client_credentials" ? was : "";
  const way = auth || again;
  // Whether the stored ID and secret still count: the same kind at the same address, for a sign-in the same one.
  const keeps = Boolean(editing) && (!way || way === was && !elsewhere && (way !== "client_credentials" || signInAddress(signInUrl) === editing?.sent?.token_url));
  const signsIn = (way || was) === "client_credentials";
  // At another address every token or secret is entered anew; so is it where a sign-in comes, goes or changes.
  const anew = !editing || elsewhere || !keeps && (way === "client_credentials" || was === "client_credentials");
  const shut = signsIn ? missingSignIn(way ? signInUrl : editing?.sent?.token_url ?? "", origins.length ? origins.map(o => o.origin) : null) : "";
  // In a box of its own: the settings draw a button that stands directly in a form as a quiet one.
  const allow = shut && <div><AllowAddresses missing={[shut]} mayAllow={admin} busy={busy} allow={() => void run(() => api("/services/origins", { origin: shut }))} recheck={() => void run(async () => {})}/></div>;
  return (
    <section className="panel form-panel service-panel">
      <div className="section-heading">
        <div>
          <h2>
            <KeyRound size={21} /> {tr("Dienstzugänge")}
          </h2>
          <p>
            {tr(
              "Erlaubte Aktionen für deine verbundenen Dienste. Zugangswerte bleiben auf diesem Server.",
            )}
          </p>
        </div>
        <button
          className="secondary"
          onClick={() => action(refresh)}
          disabled={busy}
        >
          {tr("Aktualisieren")}
        </button>
      </div>
      <p className="muted">
        {tr(
          "Dies ist delegierter Serverzugriff. Die Serververwaltung kann diese Zugangswerte entschlüsseln. Verwende eingeschränkte Diensttoken; dein persönlicher Tresor bleibt getrennt.",
        )}
      </p>
      <RemoteMCP action={action} refreshKey={remoteRefresh} />
      {submitted && (
        <p role="status">
          {tr(
            "Auftrag erstellt. Den Fortschritt siehst du unter „Aufträge“. Unter „Dienstanfragen“ kannst du einzelne Änderungen erlauben oder ablehnen.",
          )}
        </p>
      )}
      {admin && (
        <details>
          <summary>{tr("Erlaubte Dienstziele verwalten")}</summary>
          <p>
            {tr(
              "HTTPS empfohlen. HTTP nur nach ausdrücklicher Risikobestätigung für Vault-Abläufe. Die Zielfreigabe gibt keine Zugangsdaten frei.",
            )}{" "}
            {tr(
              "Für SSH-Systeme der Infrastruktur das Ziel als ssh://adresse:port freigeben; danach kann jedes Konto dorthin ein System mit eigenem Schlüssel erfassen.",
            )}
          </p>
          {origins.map((o) => (
            <div className="list-row" key={o.origin}>
              <code>{o.origin}</code>
              {!o.host_managed && (
                <button
                  className="text-button"
                  disabled={busy}
                  onClick={() => {
                    if (confirm(tr("Dieses Ziel für weitere Aufrufe sperren?")))
                      run(() =>
                        api(
                          "/services/origins",
                          { origin: o.origin },
                          "DELETE",
                        ),
                      );
                  }}
                >
                  {tr("Ziel sperren")}
                </button>
              )}
            </div>
          ))}
          <form
            className="inline-form"
            onSubmit={(e) => {
              e.preventDefault();
              const f = e.currentTarget;
              const origin = String(new FormData(f).get("origin"))
                .trim()
                .replace(/\/$/, "");
              run(async () => {
                await api("/services/origins", { origin, allow_plaintext:new FormData(f).get("allow_plaintext")==="on" });
                f.reset();
              });
            }}
          >
            <label>
              {tr("Dienstziel")}
              <input
                name="origin"
                type="url"
                placeholder="https://service.example"
                required
                maxLength={300}
              />
            </label>
            <label><input name="allow_plaintext" type="checkbox" />{tr("HTTP-Ziel erlauben: Verbindungen sind unverschlüsselt.")}</label>
            <button className="secondary" disabled={busy}>
              {tr("Ziel erlauben")}
            </button>
          </form>
        </details>
      )}
      {services.map((service) => (
        <details key={service.id} className="service-entry">
          <summary>
            <strong>{service.title}</strong>
            <span className="muted">
              {service.origin} ·{" "}
              {tr(service.unlocked ? "Entsperrt" : "Gesperrt")}
            </span>
          </summary>
          <p>
            {tr(
              service.always_on
                ? "Automatisch nach Serverneustart verfügbar"
                : "Nach Neustart gesperrt · Freigabe für 15 Minuten",
            )}
          </p>
          {!service.unlocked && (
            <form
              className="inline-form"
              onSubmit={(e) => {
                e.preventDefault();
                const f = e.currentTarget;
                const password = String(new FormData(f).get("password"));
                f.reset();
                run(() =>
                  api("/services/" + service.id + "/unlock", { password }),
                );
              }}
            >
              <label>
                {tr("Deine Konto-Passphrase")}
                <input
                  name="password"
                  type="password"
                  autoComplete="current-password"
                  required
                  maxLength={512}
                />
              </label>
              <button className="secondary" disabled={busy}>
                <LockKeyhole size={16} />
                {tr("Entsperren")}
              </button>
            </form>
          )}
          {service.always_on && (
            <form
              className="service-operation"
              onSubmit={(e) => {
                e.preventDefault();
                const form = e.currentTarget;
                const prompt = String(new FormData(form).get("prompt"));
                run(async () => {
                  await api("/tasks", {
                    prompt,
                    service_ids: [service.id],
                    idempotency_key: crypto.randomUUID(),
                  });
                  form.reset();
                  setSubmitted(true);
                });
              }}
            >
              <label>
                {tr("Auftrag mit diesem Dienst")}
                <textarea
                  aria-label={tr("Auftrag mit diesem Dienst")}
                  name="prompt"
                  required
                  rows={3}
                />
              </label>
              <p>
                {tr(
                  "Lumen darf nur die hier festgelegten Aktionen verwenden. Eine Änderung führt es erst aus, wenn du sie erlaubst.",
                )}
              </p>
              <button className="primary" disabled={busy}>
                {tr("Lumen beauftragen")}
              </button>
            </form>
          )}
          {service.operations.map((op) => (
            <ServiceOperation
              key={op.id}
              service={service}
              operation={op}
              busy={busy}
              run={run}
            />
          ))}
          <div className="inline-actions">
            <button className="text-button" disabled={busy} onClick={() => change(service)}>
              {tr("Zugang ändern")}
            </button>
            <button
              className="text-button"
              disabled={busy}
              onClick={() => {
                if (confirm(tr("Diesen Dienstzugang widerrufen?")))
                  run(() => api("/services/" + service.id, undefined, "DELETE"));
              }}
            >
              {tr("Zugriff widerrufen")}
            </button>
          </div>
        </details>
      ))}
      {done && <p role="status">{tr(done)}</p>}
      {!creating && !editing ? (
        <button className="secondary" onClick={() => { change(null); setCreating(true); }}>
          <Plus size={16} />
          {tr("Dienst verbinden")}
        </button>
      ) : (
        <form
          className="service-form"
          key={editing?.id ?? "new"}
          onSubmit={(e: FormEvent<HTMLFormElement>) => {
            e.preventDefault();
            const f = e.currentTarget;
            const data = new FormData(f);
            const anyway = (e.nativeEvent as SubmitEvent).submitter?.getAttribute("name") === "anyway";
            const body = {
              id: editing?.id ?? crypto.randomUUID(),
              ...(editing ? { revision: editing.revision, keep: true, check: !anyway } : {}),
              title: data.get("title"),
              origin: data.get("origin"),
              auth: way,
              header: way === "api_key" ? data.get("header") : "Authorization",
              lead: data.get("lead") || "",
              prefix: way === "token_pair" ? data.get("prefix") : "Token",
              token_id: data.get("token_id") || "",
              token_secret: data.get("token_secret"),
              ...(way === "client_credentials" ? { token_url: signInAddress(signInUrl), scope: scope.trim() } : {}),
              always_on: data.get("always_on") === "on",
              operations,
            };
            // Credentials never enter component state or browser storage; clear immediately after submission.
            // A change keeps them in the form until it is stored, so that „Trotzdem speichern“ has them.
            if (!editing)
              f.querySelectorAll<HTMLInputElement>(
                'input[type="password"]',
              ).forEach((input) => (input.value = ""));
            setRefused("");
            setDone("");
            run(async () => {
              let answer: { checked?: string };
              try {
                answer = await api("/services", body);
              } catch (cause) {
                if ((cause as { status?: number }).status !== 424) throw cause;
                setRefused((cause as Error).message);
                return;
              }
              change(null);
              if (editing) setDone(anyway ? "Gespeichert, ohne den Schlüssel zu prüfen." : saved[answer.checked ?? ""] ?? "Gespeichert.");
            });
          }}
        >
          <h3>{editing ? `${tr("Dienstzugang ändern")}: ${editing.title}` : tr("Neuer Dienstzugang")}</h3>
          <label>
            {tr("Name")}
            <input name="title" required maxLength={100} defaultValue={editing?.title} />
          </label>
          <label>
            {tr("Dienstziel")}
            <select
              aria-label={tr("Dienstziel")}
              name="origin"
              required
              value={address}
              onChange={(e) => setAddress(e.target.value)}
            >
              <option value="" disabled>
                {tr("Erlaubtes Ziel wählen")}
              </option>
              {editing && !httpsOrigins.some((o) => o.origin === editing.origin) && <option>{editing.origin}</option>}
              {httpsOrigins.map((o) => (
                <option key={o.origin}>{o.origin}</option>
              ))}
            </select>
          </label>
          {!httpsOrigins.length && (
            <p>
              {tr("Die Serververwaltung muss zuerst ein HTTPS-Ziel erlauben.")}
            </p>
          )}
          <label>
            {tr("Anmeldung")}
            <select
              aria-label={tr("Anmeldung")}
              value={way}
              onChange={(e) => setAuth(e.target.value)}
            >
              {editing && <option value="" disabled={Boolean(again)}>{`${tr("Wie bisher")} (${editing.sent?.auth === "api_key" ? tr("Kopfzeile „{0}“").replace("{0}", () => String(editing.sent?.header)) : tr(sendings[editing.sent?.auth ?? "bearer"])})`}</option>}
              {Object.entries(sendings).map(([value, label]) => <option key={value} value={value}>{tr(label)}</option>)}
            </select>
          </label>
          {way === "api_key" && (
            <>
              <label>
                {tr("Name der Kopfzeile")}
                <input
                  name="header"
                  defaultValue={editing?.sent?.auth === "api_key" ? editing.sent.header : "X-API-Key"}
                  pattern="[A-Za-z](?:[A-Za-z0-9_]|-){0,63}"
                  required
                />
              </label>
              <label>
                {tr("Text vor dem Token (falls nötig)")}
                <input name="lead" pattern="[ -~]*" maxLength={4000} autoComplete="off" spellCheck={false} />
              </label>
              {editing?.sent?.text && <p className="muted">{tr(moved ? "Der bisherige Text davor bleibt bei der alten Adresse. Trag ihn für die neue neu ein." : "Der bisherige Text davor wird nicht angezeigt. Trag ihn neu ein.")}</p>}
            </>
          )}
          {way === "token_pair" && (
            <>
              <label>
                {tr("Präfix")}
                <input
                  name="prefix"
                  defaultValue={editing?.sent?.auth === "token_pair" ? editing.sent.prefix : "Token"}
                  required
                  pattern="(?:[A-Za-z0-9_]|-){1,30}"
                />
              </label>
              <label>
                Token-ID
                <input
                  name="token_id"
                  type="password"
                  autoComplete="off"
                  required={!keeps}
                  maxLength={4000}
                />
              </label>
              {keeps && <p className="muted">{tr("Leer behält die bisherige Token-ID.")}</p>}
            </>
          )}
          {way === "client_credentials" && (
            <>
              <label>
                {tr("Anwendungs-ID")}
                <input name="token_id" autoComplete="off" autoCapitalize="none" spellCheck={false} required={!keeps} maxLength={4000} />
              </label>
              {keeps && <p className="muted">{tr("Leer behält die bisherige Anwendungs-ID.")}</p>}
            </>
          )}
          <label>
            {tr(signsIn ? "Geheimnis" : "Token / Secret")}
            <input
              name="token_secret"
              type="password"
              autoComplete="new-password"
              required={anew}
              autoFocus={!!editing}
              minLength={8}
              maxLength={4000}
            />
          </label>
          {!anew && <p className="muted">{tr(signsIn ? "Leer behält das bisherige Geheimnis. Es wird nie angezeigt." : "Leer behält den bisherigen Token. Er wird nie angezeigt.")}</p>}
          {way === "client_credentials"
            ? <SignInFields url={signInUrl} setUrl={setSignInUrl} scope={scope} setScope={setScope} required>{allow}</SignInFields>
            : allow}
          <h3>{tr("Erlaubte Aktionen")}</h3>
          <p>
            {tr(
              "Jede Aktion hat einen festen Pfad. Lesen läuft direkt; jede Änderung erlaubst du.",
            )}
          </p>
          {operations.map((op, index) => (
            <fieldset key={index}>
              <legend>
                {tr("Aktion")} {index + 1}
              </legend>
              {(["id", "title", "path"] as const).map((key) => (
                <label key={key}>
                  {tr({ id: "Kennung", title: "Titel", path: "API-Pfad" }[key])}
                  <input
                    required
                    value={op[key]}
                    maxLength={key === "path" ? 500 : key === "id" ? 60 : 100}
                    pattern={key === "id" ? "(?:[a-zA-Z0-9_]|-)+" : undefined}
                    placeholder={key === "path" ? "/api/status" : undefined}
                    onChange={(e) =>
                      setOperations(
                        operations.map((v, i) =>
                          i === index ? { ...v, [key]: e.target.value } : v,
                        ),
                      )
                    }
                  />
                </label>
              ))}
              <label>
                {tr("Methode")}
                <select
                  aria-label={tr("Methode")}
                  value={op.method}
                  onChange={(e) =>
                    setOperations(
                      operations.map((v, i) =>
                        i === index ? { ...v, method: e.target.value } : v,
                      ),
                    )
                  }
                >
                  {["GET", "POST", "PATCH", "PUT", "DELETE"].map((method) => (
                    <option key={method}>{method}</option>
                  ))}
                </select>
              </label>
              {operations.length > 1 && (
                <button
                  type="button"
                  className="text-button"
                  onClick={() =>
                    setOperations(operations.filter((_, i) => i !== index))
                  }
                >
                  {tr("Entfernen")}
                </button>
              )}
            </fieldset>
          ))}
          {operations.length < 20 && (
            <button
              type="button"
              className="secondary"
              onClick={() =>
                setOperations([
                  ...operations,
                  {
                    id: "action" + (operations.length + 1),
                    title: "",
                    path: "",
                    method: "GET",
                  },
                ])
              }
            >
              {tr("Aktion hinzufügen")}
            </button>
          )}
          <label className="checkbox-label">
            <input name="always_on" type="checkbox" defaultChecked={editing?.always_on} />
            {tr("Auch nach Serverneustart automatisch nutzen dürfen")}
          </label>
          <p className="muted">
            {tr(
              "Ohne diese Auswahl sperrt ein Neustart den Zugang. Jede Schreibaktion erlaubst du weiterhin einzeln.",
            )}
          </p>
          {refused && <p className="error" role="alert">{refused}</p>}
          <div className="inline-form">
            <button className="primary" disabled={busy || !editing && !httpsOrigins.length || Boolean(shut)}>
              {tr(editing ? "Prüfen und speichern" : "Verschlüsselt speichern und freigeben")}
            </button>
            {refused && <button className="secondary" name="anyway" disabled={busy || Boolean(shut)}>{tr("Trotzdem speichern")}</button>}
            <button
              type="button"
              className="secondary"
              onClick={() => change(null)}
            >
              {tr("Abbrechen")}
            </button>
          </div>
        </form>
      )}
      {!!calls.length && (
        <details id="service-requests" open={location.hash === "#service-requests" || undefined}>
          <summary>{tr("Dienstanfragen")}</summary>
          <p>
            {tr(
              "Ein unklarer Ausgang wird nicht automatisch wiederholt. Prüfe in diesem Fall den Dienst.",
            )}
          </p>
          {calls.map((call) => {
            const service = services.find((s) => s.id === call.service_id);
            const op = service?.operations.find((o) => o.id === call.operation);
            const valid =
              service?.revision === call.service_revision &&
              Date.parse(call.expires) > Date.now();
            return (
              <article key={call.id} className="service-call">
                <strong>
                  {call.title} · {op?.title || call.operation}
                </strong>
                <p>
                  {tr(callStates[call.state])}
                  {call.status_code ? " · HTTP " + call.status_code : ""}
                </p>
                <code>
                  {op?.method} {call.origin}
                  {op?.path}
                </code>
                <pre>{JSON.stringify(call.body, null, 2)}</pre>
                {call.state === "pending" && valid && (
                  <p role="status">
                    {tr("Offen bis")}{" "}
                    {new Date(call.expires).toLocaleString(locale())}.{" "}
                    {tr("Ohne Antwort gilt die Anfrage danach als abgelehnt.")}
                  </p>
                )}
                {call.state === "pending" && (
                  <div className="inline-form">
                    <button
                      className="primary"
                      disabled={busy || !valid || !service?.unlocked}
                      onClick={() =>
                        run(() =>
                          api("/services/calls/" + call.id + "/approve", {}),
                        )
                      }
                    >
                      {tr("Genau diese Anfrage ausführen")}
                    </button>
                    <button
                      className="secondary"
                      disabled={busy}
                      onClick={() =>
                        run(() =>
                          api("/services/calls/" + call.id + "/decline", {}),
                        )
                      }
                    >
                      {tr("Ablehnen")}
                    </button>
                    {!valid && (
                      <span>{tr("Abgelaufen oder Zugang geändert")}</span>
                    )}
                  </div>
                )}
                {(call.result as { lumen_answer_not_kept?: string } | null)?.lumen_answer_not_kept ? (
                  <p>{tr("Die Antwort wurde nicht gespeichert: Beim Eintreffen ließ sich nicht bestätigen, dass Lumen sie behalten darf.")}</p>
                ) : call.state === "failed" && call.status_code === null && (call.result as { lumen_not_sent?: string } | null)?.lumen_not_sent ? (
                  <p>{tr("Es wurde nichts gesendet.")} {tr((call.result as { lumen_not_sent: string }).lumen_not_sent)}</p>
                ) : call.result !== null && (
                  <details>
                    <summary>{tr("Antwort anzeigen")}</summary>
                    <pre>{JSON.stringify(call.result, null, 2)}</pre>
                  </details>
                )}
              </article>
            );
          })}
        </details>
      )}
    </section>
  );
}
function ServiceOperation({
  service,
  operation: op,
  busy,
  run,
}: {
  service: Service;
  operation: Operation;
  busy: boolean;
  run: (fn: () => Promise<unknown>) => Promise<void>;
}) {
  return (
    <form
      className="service-operation"
      onSubmit={(e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        run(async () => {
          const body =
            op.method === "GET" ? {} : JSON.parse(String(data.get("body")));
          if (!body || Array.isArray(body) || typeof body !== "object")
            throw new Error(tr("Bitte ein JSON-Objekt eingeben."));
          await api("/services/" + service.id + "/calls", {
            id: crypto.randomUUID(),
            operation: op.id,
            body,
          });
        });
      }}
    >
      <strong>{op.title}</strong>
      <code>
        {op.method} {op.path}
      </code>
      {op.method !== "GET" && (
        <label>
          {tr("Anfrageinhalt (JSON)")}
          <textarea
            aria-label={tr("Anfrageinhalt (JSON)")}
            name="body"
            defaultValue="{}"
            maxLength={32000}
            rows={3}
          />
        </label>
      )}
      <button className="secondary" disabled={busy || !service.unlocked}>
        {tr(
          op.method === "GET"
            ? "Jetzt lesen"
            : "Anfrage zur Prüfung vorbereiten",
        )}
      </button>
    </form>
  );
}
