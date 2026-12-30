import assert from "node:assert/strict";
import { restorePhotoFeed, type PhotoFeed } from "../src/photo-feed.ts";

const page = (ids: string[], cursor: string | null): PhotoFeed => ({
  items: ids.map(id => ({ id })) as PhotoFeed["items"], next_cursor: cursor, processor_ready: true,
});
function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

{
  const next = deferred<PhotoFeed>(), published: [string[], boolean][] = [], reads: (string | null)[] = [];
  const load = restorePhotoFeed(cursor => { reads.push(cursor); return cursor ? next.promise : Promise.resolve(page(["1", "2"], "2")); }, 4,
    (data, complete) => published.push([data.items.map(p => p.id), complete]), () => true);
  await Promise.resolve();
  assert.deepEqual(published, [[["1", "2"], false]], "The first page is published before the next request completes");
  assert.deepEqual(reads, [null, "2"]);
  next.resolve(page(["3", "4"], null)); await load;
  assert.deepEqual(published.at(-1), [["1", "2", "3", "4"], true]);
}
for (const reason of ["abort", "account", "query", "revision"]) {
  const next = deferred<PhotoFeed>(), published: string[][] = [];
  let current = true;
  const load = restorePhotoFeed(cursor => cursor ? next.promise : Promise.resolve(page(["old"], "next")), 2,
    data => published.push(data.items.map(p => p.id)), () => current);
  await Promise.resolve(); current = false;
  next.resolve(page(["stale"], null)); await load;
  assert.deepEqual(published, [["old"]], reason + " prevents any later partial publication");
}
for (const status of [401, 403]) {
  const next = deferred<PhotoFeed>(); let visible: string[] = [], prepared = false, selected = "old";
  const failure = Object.assign(new Error("Access revoked"), { status });
  const load = restorePhotoFeed(cursor => cursor ? next.promise : Promise.resolve(page(["old"], "next")), 2,
    (data, complete) => { visible = data.items.map(p => p.id); prepared = complete; }, () => true)
    .catch(error => { assert.equal(error, failure); visible = []; selected = ""; prepared = false; });
  await Promise.resolve(); assert.deepEqual(visible, ["old"]); assert.equal(prepared, false);
  next.reject(failure); await load;
  assert.deepEqual(visible, []); assert.equal(selected, ""); assert.equal(prepared, false);
}
{
  const next = deferred<PhotoFeed>(); let current = true, failed = false;
  const load = restorePhotoFeed(cursor => cursor ? next.promise : Promise.resolve(page(["old"], "next")), 2,
    () => {}, () => current).catch(() => { if (current) failed = true; });
  await Promise.resolve(); current = false; next.reject(Object.assign(new Error("Old request"), { status: 403 })); await load;
  assert.equal(failed, false, "An obsolete error cannot clear the new context");
}
for (const cursor of [null, "same"]) {
  const published: boolean[] = [];
  await restorePhotoFeed(after => Promise.resolve(after ? page([], cursor) : page(["1"], "same")), 4,
    (_data, complete) => published.push(complete), () => true);
  assert.equal(published.at(-1), true, "An exhausted/unchanged cursor finishes restoration");
}
console.log("photo-feed: progressive publication, context guards, denied/stale responses and terminal cursors passed");
{
  const first = {...page(["b"],"b"), previous_cursor:"b", months:[{month:"2019-08",count:2}]};
  await restorePhotoFeed(after=>Promise.resolve(after?page(["c"],null):first),2,(data,done)=>{
    if(done){
      assert.deepEqual(data.months,first.months);
      assert.equal(data.previous_cursor,"b");
    }
  },()=>true);
}
{
  // She opens a photo while further pages are still being read: how much has to stay is asked after every page.
  let wanted = 2; const published: [string[], boolean][] = [];
  await restorePhotoFeed(async after => {
    if (!after) return page(["1"], "1");
    if (after === "1") { wanted = 3; return page(["2"], "2"); }
    return page(["3"], "3");
  }, () => wanted, (data, complete) => published.push([data.items.map(p => p.id), complete]), () => true);
  assert.deepEqual(published.at(-1), [["1", "2", "3"], true]);
}
{
  // A second evaluation moved picture 2 across the cursor.
  const pages = [page(["1","2"],"2"), page(["2","3"],null)];
  await restorePhotoFeed(async () => pages.shift()!, 4, (data,done) => {
    if (done) assert.deepEqual(data.items.map(item=>item.id),["1","2","3"]);
  }, () => true);
}
{
  const {readPhotoPage} = await import("../src/photo-feed.ts");
  let calls=0, waiting=false;
  const began=Date.now();
  const answer=await readPhotoPage(async () => ++calls===1 ?
    {...page([],null),sense:{state:"starting",searched:0,of:1,read:0,reason:null}} : page(["1"],null),
    new AbortController().signal,()=>{waiting=true;});
  assert.ok(waiting && calls===2 && Date.now()-began>=200);
  assert.equal(answer.items[0].id,"1");
}
