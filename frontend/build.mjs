import {build} from "esbuild";
import {copyFile, mkdir, rm, writeFile} from "node:fs/promises";
await mkdir("dist", {recursive: true});
// Build in memory and write through Node's fs: this host's esbuild native writer
// can report EPERM after creating the files on a freshly-added worktree directory.
const result = await build({
  entryPoints: ["src.jsx"], outdir: "dist", bundle: true, minify: true,
  loader: {".css": "css"}, write: false,
});
for (const out of result.outputFiles) {
  const name = out.path.replace(/\\/g, "/").split("/").pop();
  if (!["src.js", "src.css"].includes(name)) throw new Error(`unexpected build output: ${name}`);
  await rm(out.path, {force: true});
  await writeFile(out.path, out.contents);
}
await mkdir("dist/brand/derived", {recursive: true});
for (const name of ["argoism-light.svg", "argoism-dark.svg", "argoism-logo.svg", "argoism-logo.png"]) {
  await copyFile("brand/" + name, "dist/brand/" + name);
}
for (const name of [
  "argoism-mark-black.svg", "argoism-mark-white.svg",
  "argoism-wordmark-light.svg", "argoism-wordmark-dark.svg",
  "argoism-mark-16.png", "argoism-mark-20.png", "argoism-mark-24.png",
  "argoism-mark-32.png", "argoism-mark-48.png", "argoism-mark-64.png",
  "argoism-mark-128.png", "argoism-mark-256.png", "argoism-mark-512.png",
  "argoism-mark-white-256.png", "argoism.ico",
]) {
  await copyFile("brand/derived/" + name, "dist/brand/derived/" + name);
}
await copyFile("app.webmanifest", "dist/app.webmanifest");
await copyFile("index.html", "dist/index.html");
