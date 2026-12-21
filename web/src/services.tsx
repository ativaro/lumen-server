import { useEffect, useState } from "react";
import { KeyRound, Plus, LockKeyhole } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import { RemoteMCP } from "./remote-mcp";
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
};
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
    [busy, setBusy] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [remoteRefresh, setRemoteRefresh] = useState(0);
  const [operations, setOperations] = useState<Operation[]>([
    { id: "status", title: "", method: "GET", path: "" },
  ]);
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
  const httpsOrigins=origins.filter(o=>o.origin.startsWith("https://"));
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
                  maxLength={20000}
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
        </details>
      ))}
      {!creating ? (
        <button className="secondary" onClick={() => setCreating(true)}>
          <Plus size={16} />
          {tr("Dienst verbinden")}
        </button>
      ) : (
        <form
          className="service-form"
          onSubmit={(e) => {
            e.preventDefault();
            const f = e.currentTarget;
            const data = new FormData(f);
            const body = {
              id: crypto.randomUUID(),
              title: data.get("title"),
              origin: data.get("origin"),
              auth,
              header: auth === "api_key" ? data.get("header") : "Authorization",
              prefix: auth === "token_pair" ? data.get("prefix") : "Token",
              token_id: data.get("token_id") || "",
              token_secret: data.get("token_secret"),
              always_on: data.get("always_on") === "on",
              operations,
            };
            // Credentials never enter component state or browser storage; clear immediately after submission.
            f.querySelectorAll<HTMLInputElement>(
              'input[type="password"]',
            ).forEach((input) => (input.value = ""));
            run(async () => {
              await api("/services", body);
              setCreating(false);
              setOperations([
                { id: "status", title: "", method: "GET", path: "" },
              ]);
            });
          }}
        >
          <h3>{tr("Neuer Dienstzugang")}</h3>
          <label>
            {tr("Name")}
            <input name="title" required maxLength={100} />
          </label>
          <label>
            {tr("Dienstziel")}
            <select
              aria-label={tr("Dienstziel")}
              name="origin"
              required
              defaultValue=""
            >
              <option value="" disabled>
                {tr("Erlaubtes Ziel wählen")}
              </option>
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
              value={auth}
              onChange={(e) => setAuth(e.target.value)}
            >
              <option value="bearer">Bearer</option>
              <option value="api_key">API-Key</option>
              <option value="token_pair">Token-ID + Secret</option>
            </select>
          </label>
          {auth === "api_key" && (
            <label>
              {tr("Header")}
              <input
                name="header"
                defaultValue="X-API-Key"
                pattern="Authorization|X-(?:[A-Za-z0-9]|-){1,60}"
                required
              />
            </label>
          )}
          {auth === "token_pair" && (
            <>
              <label>
                {tr("Präfix")}
                <input
                  name="prefix"
                  defaultValue="Token"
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
                  required
                  maxLength={4000}
                />
              </label>
            </>
          )}
          <label>
            {tr("Token / Secret")}
            <input
              name="token_secret"
              type="password"
              autoComplete="new-password"
              required
              minLength={8}
              maxLength={4000}
            />
          </label>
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
            <input name="always_on" type="checkbox" />
            {tr("Auch nach Serverneustart automatisch nutzen dürfen")}
          </label>
          <p className="muted">
            {tr(
              "Ohne diese Auswahl sperrt ein Neustart den Zugang. Jede Schreibaktion erlaubst du weiterhin einzeln.",
            )}
          </p>
          <div className="inline-form">
            <button className="primary" disabled={busy || !httpsOrigins.length}>
              {tr("Verschlüsselt speichern und freigeben")}
            </button>
            <button
              type="button"
              className="secondary"
              onClick={() => setCreating(false)}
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
                {call.result !== null && (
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
