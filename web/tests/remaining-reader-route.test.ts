import assert from "node:assert/strict";
import test from "node:test";
import { readAppRoute } from "../src/app-routes.ts";

const file = "b13ed6d7-8f6b-4bbc-bf01-e4356f2772fa";
const route = (query: string) => readAppRoute(new URL("https://lumen.example.invalid/?" + query));

// Navigation only: account/origin authorization and the embedded shell are separate gates.
test("Reader invocation preserves the existing server file identity", () => {
  assert.deepEqual(route("app=reader&file=" + file), {
    page: "reader", jump: { id: file, kind: "reader" },
  });
});

test("Reader and Drive URLs select the same identity with their respective view kind", () => {
  const reader = route("app=reader&file=" + file);
  const drive = route("app=files&file=" + reader.jump!.id);
  assert.deepEqual(drive, { page: "files", jump: { id: file, kind: "file" } });
});

test("Opening Reader without a file is an explicit empty selection", () => {
  assert.deepEqual(route("app=reader"), { page: "reader", jump: null });
});

test("A local path parameter is ignored rather than used as a server file selection", () => {
  assert.deepEqual(route("app=reader&path=file%3A%2F%2F%2Fsynthetic.pdf"), {
    page: "reader", jump: null,
  });
});

test("A file query does not retarget an unrelated app", () => {
  assert.deepEqual(route("app=vault&file=" + file), { page: "vault", jump: null });
});

test("Arbitrary app URLs remain missing routes", () => {
  for (const app of ["javascript:synthetic", "https://other.example.invalid/reader", "unknown-app"])
    assert.deepEqual(route("app=" + encodeURIComponent(app) + "&file=" + file), {
      page: "missing", jump: null,
    });
});

test("Project query does not replace the selected file identity", () => {
  assert.deepEqual(route("app=reader&file=" + file + "&project=synthetic-project"), {
    page: "reader", jump: { id: file, kind: "reader" },
  });
});


test("Note and memory source links preserve their distinct destination", () => {
  assert.deepEqual(route("app=note&note="+file), {page:"note",jump:{id:file,kind:"note"}});
  assert.deepEqual(route("app=memory&document="+file), {page:"memory",jump:{id:file,kind:"memory"}});
});


test("Calendar source URL preserves exact occurrence without retargeting other apps",()=>{
 const occurrence='2026-11-09T08:00:00+00:00',query='calendar='+file+'&event='+file+'&occurrence='+encodeURIComponent(occurrence);
 assert.deepEqual(route('app=inbox&'+query).jump,{id:file,kind:'calendar_event',task:file,occurrence});
 assert.equal(route('app=note&'+query).jump,null);
 assert.equal(route('app=inbox&calendar='+file+'&event='+file+'&occurrence=javascript:bad').jump?.occurrence,undefined);
});

test('Calendar UUID source routes normalize case for native client links',()=>{assert.equal(route('app=inbox&calendar='+file.toUpperCase()).jump?.id,file);});


test('Contact source links select the exact contact only in Inbox',()=>{
 assert.deepEqual(route('app=inbox&contact='+file.toUpperCase()),{page:'inbox',jump:{id:file,kind:'inbox_contact'}});
 assert.equal(route('app=note&contact='+file).jump,null);
 assert.equal(route('app=inbox&contact=javascript:bad').jump,null);
});


test("Notes restores trash selection and a historical revision from the URL", () => {
  assert.deepEqual(route("app=note&notes_view=trash").jump, {kind:"note_trash", id:""});
  assert.deepEqual(route("app=note&notes_view=trash&note="+file).jump, {kind:"note_trash", id:file});
  assert.deepEqual(route("app=note&notes_view=versions&note="+file+"&note_revision=3").jump, {kind:"note_versions", id:file, revision:3});
  assert.deepEqual(route("app=note&notes_view=versions&note="+file+"&note_revision=-1").jump, {kind:"note_versions", id:file});
  assert.equal(route("app=memory&notes_view=trash").jump, null);
});
