import {
  Kdbx,
  Credentials,
  ProtectedValue,
  CryptoEngine,
  Consts,
  Int64,
  VarDictionary,
  KdbxHeader,
  BinaryStream,
  KdbxContext,
} from "kdbxweb";
import type { KdbxEntry } from "kdbxweb";
import { argon2d, argon2id } from "hash-wasm";

// KDF limits match the native broker. Untrusted headers cannot request unlimited work.
CryptoEngine.setArgon2Impl(
  async (
    password,
    salt,
    memory,
    iterations,
    length,
    parallelism,
    type,
    version,
  ) => {
    if (
      version !== 0x13 ||
      memory < 8192 ||
      memory > 262144 ||
      iterations < 1 ||
      iterations > 16 ||
      parallelism < 1 ||
      parallelism > 4 ||
      length !== 32 ||
      ![0, 2].includes(type)
    )
      throw Error("Nicht unterstützte Tresorparameter.");
    const result = await (type === 2 ? argon2id : argon2d)({
      password: new Uint8Array(password),
      salt: new Uint8Array(salt),
      memorySize: memory,
      iterations,
      parallelism,
      hashLength: length,
      outputType: "binary",
    });
    return new Uint8Array(result).buffer;
  },
);
export const text = (entry: KdbxEntry, key: string): string => {
  const value = entry.fields.get(key);
  return value instanceof ProtectedValue ? value.getText() : (value ?? "");
};
const value = (entry: KdbxEntry) =>
  JSON.stringify(
    [...entry.fields].map(([key]) => [key, text(entry, key)]).sort(),
  );
const all = (db: Kdbx) => [...db.getDefaultGroup().allEntries()];
// Imported KDBX fields can hold arbitrary private text. Only a generated UUID may leave the vault as a chat reference.
const chatEntryId = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
export type EntrySummary = {
  id: string;
  title: string;
  kind: string;
  collection: string;
  favorite: boolean;
  trash: boolean;
  conflict: boolean;
  chatLink?: string;
};
export type CredentialBundle = { password: string; keyFile: string };
export class VaultSession {
  db?: Kdbx;
  base = new Map<string, string>();
  private active() {
    if (!this.db) throw Error("Tresor gesperrt.");
    return this.db;
  }
  async open(data: ArrayBuffer, password: string, keyFile?: ArrayBuffer) {
    const credentials = new Credentials(
      ProtectedValue.fromString(password),
      keyFile,
    );
    await this.load(data, credentials);
    return this.list();
  }
  private async load(data: ArrayBuffer, credentials: Credentials) {
    if (data.byteLength > 64 * 1024 ** 2) throw Error("Tresor ist zu groß.");
    const header = KdbxHeader.read(
      new BinaryStream(data),
      new KdbxContext({ kdbx: new Kdbx() }),
    );
    if (header.versionMajor !== 4 || !header.kdfParameters)
      throw Error("Eine KDBX4-Datei wird benötigt.");
    const id = header.kdfParameters.get("$UUID");
    if (
      !(id instanceof ArrayBuffer) ||
      !([Consts.KdfId.Argon2d, Consts.KdfId.Argon2id] as string[]).includes(
        btoa(String.fromCharCode(...new Uint8Array(id))),
      )
    )
      throw Error("Dieser Tresor benötigt Argon2.");
    const db = await Kdbx.load(data, credentials);
    if (all(db).length > 10000) throw Error("Zu viele Tresoreinträge.");
    this.db = db;
    this.accept();
  }
  async create(password: string, title: string) {
    if (password.length < 16)
      throw Error(
        "Bitte mindestens 16 Zeichen für die Tresorpassphrase verwenden.",
      );
    this.db = Kdbx.create(
      new Credentials(ProtectedValue.fromString(password)),
      title,
    );
    this.db.setVersion(4);
    this.db.setKdf(Consts.KdfId.Argon2id);
    const p = this.db.header.kdfParameters!;
    p.set("M", VarDictionary.ValueType.UInt64, Int64.from(64 * 1024 ** 2));
    p.set("I", VarDictionary.ValueType.UInt64, Int64.from(3));
    p.set("P", VarDictionary.ValueType.UInt32, 1);
    this.accept();
    return this.list();
  }
  list(): EntrySummary[] {
    return all(this.active()).map((e) => ({
      id: e.uuid.id,
      title: text(e, "Title"),
      kind:
        text(e, "LumenType") === "api"
          ? "token"
          : text(e, "LumenType") || "login",
      collection:
        text(e, "LumenCollection") ||
        (e.parentGroup === this.db!.getDefaultGroup()
          ? ""
          : e.parentGroup?.name || ""),
      favorite: text(e, "LumenFavorite") === "1",
      trash:
        text(e, "LumenTrash") === "1" ||
        e.parentGroup?.uuid.id === this.db!.meta.recycleBinUuid?.id,
      chatLink: text(e, "LumenChatLink").match(chatEntryId)?.[0],
      conflict: text(e, "LumenConflict") === "1",
    }));
  }
  private entry(id: string) {
    const e = all(this.active()).find((e) => e.uuid.id === id);
    if (!e) throw Error("Eintrag nicht gefunden.");
    return e;
  }
  /** Entries deleted for good: the file keeps a record of each. */
  deleted() {
    return this.active().deletedObjects.flatMap(d => d.uuid ? [d.uuid.id] : []);
  }
  catalogue() {
    return this.list().filter(e => !e.trash && !e.conflict && text(this.entry(e.id), "LumenHidden") !== "1").map(e => {
      const entry=this.entry(e.id);
      let origin="";
      try {
        const url=new URL(text(entry,"LumenApiBase") || text(entry,"URL"));
        if (["https:","http:"].includes(url.protocol) && !url.username && !url.password) origin=url.origin;
      } catch { /* Entries without a service remain discoverable. */ }
      return {id:e.id,title:e.title.slice(0,200),kind:["login","token","note","recovery"].includes(e.kind)?e.kind:"other",origin};
    });
  }
  actionCredentials(id: string, expectedOrigin: string) {
    const summary=this.catalogue().find(e=>e.id===id);
    if (!summary || summary.kind!=="token" || !summary.origin || summary.origin!==expectedOrigin)
      throw Error("Eintrag oder Ziel inzwischen geändert.");
    const e=this.entry(id), connector=text(e,"LumenApiConnector") || "api";
    if (!["api","bookstack"].includes(connector)) throw Error("Dieser Connector wird nicht unterstützt.");
    const token_id=text(e,"LumenApiTokenId") || text(e,"UserName");
    return {origin:summary.origin,auth:text(e,"LumenApiAuth") || (token_id?"token_pair":"bearer"),
      header:text(e,"LumenApiSecretHeader") || "X-API-Key",id_header:text(e,"LumenApiIdHeader"),
      token_id,token_secret:text(e,"Password")};
  }
  mcpCredentials(id: string, expectedOrigin: string, path: string) {
    const invalid=()=>new Error("MCP-Zugang oder Dienstziel inzwischen geändert.");
    const safeURL=(value:string)=>{
      if(!value || /[\u0000-\u001f\u007f\\]/.test(value))throw invalid();
      const url=new URL(value);
      if(url.protocol!=="https:" || url.username || url.password || url.hash)throw invalid();
      return url;
    };
    // Reject transport and origin changes before reading any credential fields.
    const origin=safeURL(expectedOrigin);
    if(origin.origin!==expectedOrigin)throw invalid();
    const summary=this.catalogue().find(e=>e.id===id);
    if(!summary || summary.kind!=="token" || summary.origin!==expectedOrigin)throw invalid();
    const entry=this.entry(id), auth=text(entry,"LumenApiAuth");
    if((auth && auth!=="bearer") || text(entry,"LumenApiTokenId") || text(entry,"UserName"))throw invalid();
    let endpoint=safeURL(text(entry,"LumenApiBase") || text(entry,"URL"));
    if(endpoint.origin!==expectedOrigin)throw invalid();
    if(path) {
      if(!path.startsWith("/") || path.startsWith("//") || /[\u0000-\u001f\u007f\\#]/.test(path))throw invalid();
      endpoint=safeURL(new URL(path,expectedOrigin).href);
      if(endpoint.origin!==expectedOrigin)throw invalid();
    }
    const token_secret=text(entry,"Password");
    if(!token_secret)throw invalid();
    return {origin:expectedOrigin,url:endpoint.href,token_secret};
  }
  httpCredentials(id: string, expectedOrigin: string) {
    const summary=this.catalogue().find(e=>e.id===id);
    if (!summary || !["login","token"].includes(summary.kind) || !summary.origin || summary.origin!==expectedOrigin)
      throw Error("Eintrag oder Ziel inzwischen geändert.");
    const e=this.entry(id);
    return {origin:summary.origin,auth:"login",username:text(e,"UserName") || text(e,"LumenApiTokenId"),password:text(e,"Password")};
  }
  field(id: string, key: string) {
    return text(this.entry(id), key);
  }
  get(id: string, reveal = false) {
    const e = this.entry(id);
    return {
      fields: Object.fromEntries(
        [...e.fields.keys()].map((k) => [
          k,
          reveal ||
          [
            "Title",
            "UserName",
            "URL",
            "Notes",
            "LumenType",
            "LumenCollection",
            "LumenFavorite",
            "LumenTrash",
            "LumenConflict",
            "LumenHidden",
          ].includes(k)
            ? text(e, k)
            : text(e, k)
              ? "••••••••••••"
              : "",
        ]),
      ),
      modified: e.times.lastModTime?.toISOString(),
      history: e.history.length,
    };
  }
  put(id: string | null, fields: Record<string, string>) {
    const db = this.active();
    if (
      !fields.Title?.trim() ||
      Object.keys(fields).length > 64 ||
      Object.entries(fields).some(
        ([k, v]) =>
          !k ||
          k.length > 128 ||
          typeof v !== "string" ||
          v.length > (["Title", "LumenCollection"].includes(k) ? 1024 : 16384),
      ) ||
      (!id && all(db).length >= 10000)
    )
      throw Error("Bitte prüfe deine Eingaben.");
    const e = id ? this.entry(id) : db.createEntry(db.getDefaultGroup());
    if (id) e.pushHistory();
    for (const [key, val] of Object.entries(fields))
      e.fields.set(key, ProtectedValue.fromString(val));
    // Editing credentials never grants native API access implicitly.
    e.fields.set("LumenApiEnabled", ProtectedValue.fromString("0"));
    e.times.update();
    return e.uuid.id;
  }
  flag(
    id: string,
    key: "LumenTrash" | "LumenFavorite" | "LumenConflict",
    flag: boolean,
  ) {
    if (!["LumenTrash", "LumenFavorite", "LumenConflict"].includes(key))
      throw Error("Ungültige Aktion.");
    const e = this.entry(id);
    e.pushHistory();
    e.fields.set(key, ProtectedValue.fromString(flag ? "1" : "0"));
    if (flag && key === "LumenTrash")
      e.fields.set("LumenApiEnabled", ProtectedValue.fromString("0"));
    e.times.update();
  }
  /** Deletes entries of the bin for good. KDBX keeps a deletion record per entry, so a merge with an older copy
   * brings nothing back; history goes with the entry, attachments nothing else holds leave the file too. */
  purge(ids: string[]) {
    const db = this.active(),
      bin = new Set(this.list().filter((e) => e.trash).map((e) => e.id));
    if (!ids.length || ids.some((id) => !bin.has(id)))
      throw Error("Papierkorb geändert oder leer. Bitte erneut prüfen.");
    for (const id of ids) db.move(this.entry(id), null);
    db.cleanup({ binaries: true });
  }
  async merge(data: ArrayBuffer) {
    const db = this.active(),
      remoteSession = new VaultSession();
    await remoteSession.load(data, db.credentials);
    const remote = remoteSession.active();
    if (db.getDefaultGroup().uuid.id !== remote.getDefaultGroup().uuid.id)
      throw Error("Dieser Stand gehört zu einem anderen Tresor.");
    const r = new Map(all(remote).map((e) => [e.uuid.id, e]));
    const trashed = new Set(this.list().filter((e) => e.trash).map((e) => e.id)),
      away = new Set(remoteSession.list().filter((e) => e.trash).map((e) => e.id)),
      gone = new Set(remote.deletedObjects.map((d) => d.uuid?.id));
    // A deletion not yet published loses against an entry that was changed or restored in the meantime.
    db.deletedObjects = db.deletedObjects.filter((d) => {
      const id = d.uuid?.id ?? "",
        other = r.get(id);
      return !other || !this.base.has(id) || (value(other) === this.base.get(id) && away.has(id));
    });
    let conflicts = 0;
    for (const e of all(db)) {
      const other = r.get(e.uuid.id),
        baseline = this.base.get(e.uuid.id),
        local = value(e);
      if (
        // Deleted for good elsewhere: what was changed here while it lay in the bin does not bring it back.
        !(gone.has(e.uuid.id) && trashed.has(e.uuid.id)) &&
        baseline !== local &&
        (other
          ? value(other) !== baseline && value(other) !== local
          : baseline !== undefined)
      ) {
        const copy = db.importEntry(e, db.getDefaultGroup(), db);
        copy.fields.set(
          "Title",
          ProtectedValue.fromString(text(e, "Title") + " · Konflikt"),
        );
        copy.fields.set("LumenConflict", ProtectedValue.fromString("1"));
        copy.fields.set("LumenTrash", ProtectedValue.fromString("0"));
        copy.fields.set("LumenApiEnabled", ProtectedValue.fromString("0"));
        // Preserve both states even when timestamps collide (KDBX uses time-based merge).
        if (other) e.copyFrom(other);
        conflicts++;
      }
    }
    db.merge(remote);
    return conflicts;
  }
  save() {
    const db = this.active();
    // Native files omit optional numbers; kdbxweb must not serialize them as empty XML.
    db.meta.mntncHistoryDays ??= 365;
    db.meta.keyChangeRec ??= -1;
    db.meta.keyChangeForce ??= -1;
    db.meta.historyMaxItems ??= 1000;
    db.meta.historyMaxSize ??= -1;
    for (const group of db.getDefaultGroup().allGroups()) group.icon ??= 48;
    for (const entry of all(db)) {
      entry.icon ??= 0;
      for (const h of entry.history) h.icon ??= 0;
    }
    return db.save();
  }
  accept() {
    const db = this.active();
    this.base = new Map(all(db).map((e) => [e.uuid.id, value(e)]));
    db.removeLocalEditState();
  }
  async credentials(): Promise<CredentialBundle> {
    const c = this.active().credentials;
    await c.ready;
    return {
      password: c.passwordHash?.toBase64() || "",
      keyFile: c.keyFileHash?.toBase64() || "",
    };
  }
  async openCredential(data: ArrayBuffer, bundle: CredentialBundle) {
    const c = new Credentials(null);
    await c.ready;
    c.passwordHash = bundle.password
      ? ProtectedValue.fromBase64(bundle.password)
      : undefined;
    c.keyFileHash = bundle.keyFile
      ? ProtectedValue.fromBase64(bundle.keyFile)
      : undefined;
    await this.load(data, c);
    return this.list();
  }
  async rekey(password: string) {
    if (password.length < 16)
      throw Error(
        "Bitte mindestens 16 Zeichen für die Tresorpassphrase verwenden.",
      );
    const before = await this.credentials(),
      next = new Credentials(ProtectedValue.fromString(password));
    await next.ready;
    if (before.password === next.passwordHash?.toBase64())
      throw Error("Die neue Passphrase muss sich unterscheiden.");
    this.active().credentials = next;
    this.active().meta.keyChanged = new Date();
  }
}
