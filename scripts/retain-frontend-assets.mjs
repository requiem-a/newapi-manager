import { readdir, readFile, writeFile, copyFile, mkdir } from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";

const manifest = ".current-assets";
const allowed = /^[\w.-]+\.(?:js|css|woff2?|png|svg|webp|ico)$/;
export async function retainAssets(currentRoot, previousRoot) {
  const currentDir = path.join(currentRoot, "assets");
  const current = (await readdir(currentDir)).filter((name) => allowed.test(name));
  // Record only this build so retention is bounded to current + previous.
  await writeFile(path.join(currentRoot, manifest), current.join("\n") + "\n");
  if (!previousRoot) return { current: current.length, retained: 0 };
  const previousDir = path.join(previousRoot, "assets");
  let previous;
  try { previous = (await readFile(path.join(previousRoot, manifest), "utf8")).trim().split("\n"); }
  catch (error) {
    if (error.code !== "ENOENT") throw error;
    previous = (await readdir(previousDir)).filter((name) => allowed.test(name));
  }
  await mkdir(currentDir, { recursive: true });
  let retained = 0;
  for (const name of previous) {
    if (!allowed.test(name)) throw new Error("Invalid previous asset name");
    const oldBytes = await readFile(path.join(previousDir, name));
    if (current.includes(name)) {
      if (!oldBytes.equals(await readFile(path.join(currentDir, name)))) throw new Error(`Asset name collision: ${name}`);
    } else { await copyFile(path.join(previousDir, name), path.join(currentDir, name)); retained++; }
  }
  return { current: current.length, retained };
}

export async function verifyAssets(root) {
  const files = ["index.html", ...(await readdir(path.join(root, "assets"))).filter((name) => /\.(?:js|css)$/.test(name)).map((name) => `assets/${name}`)];
  const missing = [];
  for (const file of files) {
    const text = await readFile(path.join(root, file), "utf8");
    for (const match of text.matchAll(/["']((?:\.\/|\/assets\/)[^"'?#\s]+\.(?:js|css))["']/g)) {
      const target = match[1].startsWith("/") ? path.join(root, match[1].slice(1)) : path.resolve(root, path.dirname(file), match[1]);
      try { await readFile(target); } catch { missing.push(`${file} -> ${match[1]}`); }
    }
  }
  if (missing.length) throw new Error(`Missing frontend dependencies: ${missing.join(", ")}`);
  return files.length;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const result = await retainAssets(process.argv[2], process.argv[3]);
  result.checked = await verifyAssets(process.argv[2]);
  console.log(JSON.stringify(result));
}
