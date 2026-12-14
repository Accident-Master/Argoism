import {build} from "esbuild";
import {copyFile, mkdir} from "node:fs/promises";
await mkdir("dist", {recursive: true});
await build({entryPoints: ["src.jsx"], outdir: "dist", bundle: true, minify: true, loader: {".css": "css"}});
await copyFile("index.html", "dist/index.html");
