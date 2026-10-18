import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, setCsrf, type Profile } from "./api";
import { VaultPage } from "./vault";
import { tr, useLanguage } from "./i18n";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/600.css";
import "./style.css";
import "./mobile-vault.css";
import "./appearance.css";

// Session cookie stays HttpOnly; opt-in device unlock uses the narrowly scoped native Keychain bridge.
function MobileVault() {
  useLanguage();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [error, setError] = useState("");
  const [expired, setExpired] = useState(false);
  const [dirty, setDirty] = useState(false);
  const action = (fn: () => Promise<void>) => {
    setError("");
    void fn().catch((cause: unknown) => {
      if ((cause as { status?: number })?.status === 401) { setExpired(true); setProfile(null); }
      setError(cause instanceof Error ? cause.message : tr("Die Anfrage ist fehlgeschlagen."));
    });
  };
  useEffect(() => {
    const controller = new AbortController();
    void api<Profile>("/me", undefined, undefined, controller.signal).then((value) => {
      if (controller.signal.aborted) return;
      setCsrf(value.user.csrf); setProfile(value);
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) { setExpired(true); setError(cause instanceof Error ? cause.message : tr("Anmeldung erforderlich.")); }
    });
    return () => { controller.abort(); setCsrf(""); };
  }, []);
  useEffect(() => {
    const beforeUnload = (event: BeforeUnloadEvent) => { if (dirty) { event.preventDefault(); event.returnValue = ""; } };
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [dirty]);
  return <main className="mobile-vault" aria-label="Lumen Vault">
    {error && <div role="alert" className="mobile-vault-error">{error}</div>}
    {expired ? <p>{tr("Schließe den Tresor und verbinde dich in Lumen Mobile erneut mit dem Server.")}</p>
      : profile ? <VaultPage userId={profile.user.id} action={action} dirty={setDirty} persistentUnlock={false}/>
      : <p role="status">{tr("Lumen Vault wird geladen …")}</p>}
  </main>;
}
createRoot(document.getElementById("root")!).render(<MobileVault/>);
