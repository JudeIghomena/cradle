// Checks on the built apps that unit tests cannot see. Run after `npm run build`.
// 1. Every image a built stylesheet loads exists in that app's build (each host serves only its own build).
// 2. The netops sign in page links no netops styles: the shell and its error page must stay lazy chunks.
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const dist = fileURLToPath(new URL("../dist/", import.meta.url));
const failures = [];

for (const app of ["user", "admin"]) {
  const assets = join(dist, app, "assets");
  for (const file of readdirSync(assets).filter((f) => f.endsWith(".css"))) {
    const css = readFileSync(join(assets, file), "utf8");
    for (const [, url] of css.matchAll(/url\(\s*["']?(\/[^"')]+)["']?\s*\)/g)) {
      if (!existsSync(join(dist, app, url))) failures.push(`${app}: ${file} loads ${url}, which is not in dist/${app}`);
    }
  }
}

const adminHtml = readFileSync(join(dist, "admin", "index.html"), "utf8");
const links = [...adminHtml.matchAll(/<link\b[^>]*>/g)].map(([tag]) => tag).filter((tag) => /rel="stylesheet"/.test(tag));
if (links.length === 0) failures.push("admin: found no stylesheet link in index.html, so the netops styles check could not run");
for (const href of links.map((tag) => /href="([^"]+)"/.exec(tag)?.[1]).filter(Boolean)) {
  const css = readFileSync(join(dist, "admin", href), "utf8");
  if (/\.console\b/.test(css)) failures.push(`admin: the sign in page links ${href}, which holds netops shell styles`);
}

if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
console.log("Build checks passed.");
