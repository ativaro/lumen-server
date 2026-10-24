import React, { useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import Photos from "../src/photos";
import "@fontsource/dm-sans/latin.css";
import "../src/style.css";
import "../src/appearance.css";
import "../src/panorama.css";

const requests: { path: string; at: number; account: string; aborted: boolean }[] = [];
const pending: (() => void)[] = [];
let account = "A", holdPlaces = false, nextStatus = 200;
const mode = new URLSearchParams(location.search).get("mode");
const controls = (window as any).__photoPerf = {
  requests, pending, hold: (value: boolean) => { holdPlaces = value; },
  failNext: () => { nextStatus = 403; }, release: () => { pending.splice(0).forEach(done => done()); },
};
const sidebarObserver = new MutationObserver(() => {
  if (!controls.sidebarAt && document.querySelector(".photos-nav button[aria-current]") && [...document.querySelectorAll(".photos-nav button")].some(node => node.textContent === "Album A")) {
    controls.sidebarAt = performance.now(); sidebarObserver.disconnect();
  }
});
sidebarObserver.observe(document.getElementById("root")!, { childList: true, subtree: true });
document.documentElement.dataset.theme = "graphite";
window.fetch = async (input, options = {}) => {
  const path = new URL(String(input), location.origin).pathname;
  const record = { path, account, at: performance.now(), aborted: false }; requests.push(record);
  options.signal?.addEventListener("abort", () => { record.aborted = true; }, { once: true });
  if (options.method && options.method !== "GET") throw Error("Read-only fixture");
  if (path === "/api/photos/settings") return Response.json({ enabled: true, available: true, libraries: [] });
  if (path === "/api/photos/albums") return Response.json({ items: [{ id: "album-" + account, title: "Album " + account, revision: 1, count: 1, covers: [], can_write: false }], next_cursor: null });
  if (path === "/api/photos/collections") return Response.json({ library: 1, favorites: 0, trash: 0 });
  if (path === "/api/photos/places") {
    const status = nextStatus; nextStatus = 200;
    const ordinal = requests.filter(r => r.path === path).length;
    const items = [{ id: "47:85", count: 1, latitude: 47.1, longitude: 8.5, cover_id: "photo-1", locality: { name: "Ort " + account + " " + ordinal, country: "CH" } }];
    if (mode === "latency") await new Promise(resolve => setTimeout(resolve, 800));
    if (holdPlaces) await new Promise<void>(resolve => pending.push(resolve));
    return status === 403 ? Response.json({ detail: "Places access revoked" }, { status }) : Response.json({ items, next_cursor: null });
  }
  if (path === "/api/photos") return Response.json({ processor_ready: true, next_cursor: null, items: [{
    id: "photo-1", name: "Bergreise.jpg", mime: "image/jpeg", family: "photo-1", revision: 1, folder_id: "pictures", favorite: false, trashed: false, can_write: false,
    size: 291, created: "2026-10-24T12:00:00Z", version: 1, width: 16, height: 12, ready: true, processed_at: "2026-10-24T12:00:00Z", metadata: null, task: null,
  }] });
  throw Error("Unexpected fixture request: " + path);
};
function Harness() {
  const [user, setUser] = useState("A"), [revision, setRevision] = useState(0), [visible, setVisible] = useState(true);
  account = user;
  controls.revise = () => setRevision(value => value + 1);
  controls.account = () => setUser(value => value === "A" ? "B" : "A");
  controls.toggle = () => setVisible(value => !value);
  const navigation = useMemo(() => ({ current: null }), [user]);
  controls.navigation = navigation;
  return <main className="panorama">{visible ? <Photos user={user} canCreate={false} navigation={navigation} serverRevision={revision} openDrive={() => {}} openTask={() => {}} openProject={() => {}}/> : <p>Other app</p>}</main>;
}
createRoot(document.getElementById("root")!).render(<Harness/>);
