import assert from "node:assert/strict";
import test from "node:test";
import { desktopReferenceRoute, desktopSessionApp, readAppRoute } from "../src/app-routes.ts";

const id = "720000ab-0000-4000-8000-000000000001";
test("Vault and Inbox are desktop presentations with separate app principals", () => {
  assert.equal(desktopSessionApp('vault'),'vault');
  assert.equal(desktopSessionApp('inbox'),'inbox');
  assert.equal(desktopSessionApp('media'),'audio');
  assert.equal(desktopSessionApp('settings'),undefined);
  assert.equal(desktopSessionApp('devices'),undefined);
});
test("native selection is bounded to the current app and canonical object identity", () => {
  for (const [app, page, kind] of [["notes", "note", "note"], ["projects", "projects", "project"], ["code", "code", "code"], ["audio", "media", "record"]])
    assert.deepEqual(desktopReferenceRoute({app: page, id}, app), {page, jump: {id, kind}});
});
test("selection never supplies credentials, paths, alternate apps or browser code", () => {
  for (const value of [null, [], {}, {app:"note",id,token:"secret"}, {app:"note",id,path:"/tmp/note"},
    {app:"projects",id}, {app:"note",id:"../private"}, {app:"note",id:id.toUpperCase()}, {app:"note",id:[]},
    {app:"note",id:"javascript:alert(1)"}]) assert.equal(desktopReferenceRoute(value,"notes"),null);
  assert.equal(desktopReferenceRoute({app:"note",id},undefined),null);
  assert.equal(desktopReferenceRoute({app:"note",id},"compose"),null);
  assert.equal(desktopReferenceRoute({app:"note",id},"__proto__"),null);
});

test("projects have no global workspace or spaces alias", () => {
  assert.equal(readAppRoute(new URL("https://lumen.example/?app=spaces")).page, "missing");
  assert.deepEqual(readAppRoute(new URL("https://lumen.example/?app=projects&workspace="+id)), {page:"projects",jump:null});
  assert.deepEqual(readAppRoute(new URL("https://lumen.example/?app=projects&project="+id)), {page:"projects",jump:{id,kind:"project"}});
  assert.deepEqual(readAppRoute(new URL("https://lumen.example/?app=files&folder="+id)), {page:"files",jump:{id,kind:"folder"}});
  assert.deepEqual(readAppRoute(new URL("https://lumen.example/?app=conversations&folder="+id)), {page:"conversations",jump:null});
});


test("project task reminders select the to-do inside Projects", () => {
 const project="10000000-0000-4000-8000-000000000001",item="20000000-0000-4000-8000-000000000001";
 assert.deepEqual(readAppRoute(new URL("https://lumen.test/?app=projects&project="+project+"&project_task="+item)),{page:"projects",jump:{id:project,kind:"project",task:item}});
 assert.deepEqual(readAppRoute(new URL("https://lumen.test/?app=files&folder="+item)),{page:"files",jump:{id:item,kind:"folder"}});
});
