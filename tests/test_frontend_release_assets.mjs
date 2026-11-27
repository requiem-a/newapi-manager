import assert from "node:assert/strict";
import { mkdtemp, mkdir, writeFile, readFile, access, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { retainAssets, verifyAssets } from "../scripts/retain-frontend-assets.mjs";
const root=await mkdtemp(path.join(tmpdir(),"api-manager-assets-"));
try {
  const a=path.join(root,"a"),b=path.join(root,"b"),c=path.join(root,"c");
  for(const [dir,version] of [[a,"a"],[b,"b"],[c,"c"]]) {
    await mkdir(path.join(dir,"assets"),{recursive:true});
    await writeFile(path.join(dir,"index.html"),`<script src="/assets/entry-${version}.js"></script>`);
    await writeFile(path.join(dir,"assets",`entry-${version}.js`),`import("./page-${version}.js")`);
    await writeFile(path.join(dir,"assets",`page-${version}.js`),"export default 1");
  }
  await writeFile(path.join(a,"assets","secret.env"),"secret");
  await retainAssets(a);
  assert.equal((await retainAssets(b,a)).retained,2);
  await verifyAssets(b);
  assert.equal(await readFile(path.join(b,"assets","page-a.js"),"utf8"),"export default 1");
  await assert.rejects(access(path.join(b,"assets","secret.env")));
  await retainAssets(c,b);
  await verifyAssets(c);
  await assert.rejects(access(path.join(c,"assets","page-a.js")),"keep only one previous generation");
  await writeFile(path.join(c,"assets","page-b.js"),"collision");
  await assert.rejects(retainAssets(c,b),/collision/);
  await rm(path.join(c,"assets","page-c.js"));
  await assert.rejects(verifyAssets(c),/Missing frontend dependencies/);
} finally { await rm(root,{recursive:true,force:true}); }
console.log("release assets: previous generation, bounded retention, collision, missing dependencies and private file exclusion passed");
