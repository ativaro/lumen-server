import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import { ToolActivity } from "../src/tool-activity";
import type { Task } from "../src/api";
import { LanguageSwitch, useLanguage } from "../src/i18n";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "../src/style.css";
import "../src/appearance.css";
import "../src/panorama.css";

type Step = { id: string; name: string; label: string; state: string; error: null; source: string; uncertain?: boolean; step?: string | null; created?: string };
const rows: Record<string, Step[]> = {
  first: [{id:"engine:"+"1".repeat(24),name:"m_0123456789ab_read_counter",label:"Dienstwerkzeug: read counter",state:"started",error:null,source:"engine"}],
  second: [{id:"engine:"+"2".repeat(24),name:"m_0123456789ab_write_counter",label:"Dienstwerkzeug: write counter",state:"started",error:null,source:"engine"}],
  third: [{id:"engine:"+"3".repeat(24),name:"skill",label:"Anleitung verwenden",state:"queued",error:null,source:"engine"}],
  // Calls that held a change for her yes: `step` is what became of the change.
  held: [
    {id:"held-1",name:"lumen_notes_create",label:"Notiz anlegen",state:"completed",error:null,source:"receipt",step:"proposed"},
    {id:"held-2",name:"lumen_notification_remind",label:"Erinnerung anlegen",state:"completed",error:null,source:"receipt",step:"done"},
    {id:"held-3",name:"lumen_inbox_task_create",label:"Aufgabe speichern",state:"completed",error:null,source:"receipt",step:"declined"},
    {id:"held-4",name:"lumen_project_update",label:"Projekt ändern",state:"completed",error:null,source:"receipt",step:"failed"},
    {id:"held-5",name:"lumen_notes_search",label:"Notizen und Projekte suchen",state:"completed",error:null,source:"receipt",step:null},
    {id:"held-6",name:"lumen_notes_delete",label:"Notiz löschen",state:"expired",error:null,source:"receipt",step:"expired"},
    {id:"held-7",name:"lumen_trash",label:"In den Papierkorb legen oder zurückholen",state:"completed",error:null,source:"receipt",step:"partly"},
    {id:"held-8",name:"lumen_inbox_calendar_edit",label:"Termin ändern",state:"completed",error:null,source:"receipt",step:"withdrawn"},
    // A call that only asked her, and the call that did it after her yes.
    {id:"asked-1",name:"lumen_computer_hand_over",label:"Browser an dich übergeben",state:"completed",error:null,source:"receipt",step:"allowed"},
    {id:"asked-2",name:"lumen_computer_hand_over",label:"Browser an dich übergeben",state:"completed",error:null,source:"receipt",step:null},
  ],
  // Tools that had no name on this page (the server says what each is called with its steps).
  unnamed: [
    {id:"unnamed-1",name:"lumen_inbox_read",label:"Mail lesen",state:"completed",error:null,source:"receipt"},
    {id:"unnamed-2",name:"lumen_weather_places",label:"Wetterorte suchen",state:"completed",error:null,source:"receipt"},
    {id:"unnamed-3",name:"lumen_gone_since",label:"Serverwerkzeug",state:"completed",error:null,source:"receipt"},
  ],
  evidence: [
    {id:"receipt-1",name:"m_0123456789ab_read_counter",label:"Dienstwerkzeug: read counter",state:"completed",error:null,source:"receipt",created:"2026-11-04T12:00:00Z"},
    {id:"receipt-2",name:"m_0123456789ab_write_counter",label:"Dienstwerkzeug: write counter",state:"failed",error:null,source:"receipt",uncertain:true},
  ],
};
const held = new Set<string>(), pending = new Map<string, (() => void)[]>();
let select: (id: string) => void = () => {};
(window as any).activityFixture = {
  complete: () => { rows.first[0].state="completed"; },
  hold: (id: string) => held.add(id),
  waiting: (id: string) => !!pending.get(id)?.length,
  release: (id: string) => { held.delete(id);for(const finish of pending.get(id)??[])finish();pending.delete(id); },
  select: (id: string) => select(id),
};
window.fetch = async (input, init={}) => {
  const path=String(input), id=/^\/api\/tasks\/([^/]+)\/tools$/.exec(path)?.[1];
  if (!id || (init.method??"GET")!=="GET") throw Error("Unexpected synthetic API route");
  if(held.has(id))await new Promise<void>(resolve => pending.set(id,[...(pending.get(id)??[]),resolve]));
  return new Response(JSON.stringify(rows[id]??[]),{headers:{"Content-Type":"application/json"}});
};
function Fixture(){
  useLanguage();
  const [id,setId]=useState("first");select=setId;
  const task={id,state:"running",title:"Lumen synthetische Arbeitsschritte",revision:1,prompt:"Synthetic",result:null,error:null,created:new Date().toISOString()} as Task;
  return <main className="panorama" style={{maxWidth:600,padding:24,margin:"auto"}}>
    <LanguageSwitch/><h1>Lumen Arbeitsschritte</h1><ToolActivity task={task} expanded/>
  </main>;
}
createRoot(document.getElementById("root")!).render(<Fixture/>);
