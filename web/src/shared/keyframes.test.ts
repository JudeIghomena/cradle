// Page styles are ported from each mockup's own <style> block, where keyframe names were page local.
// In the bundle they share one global namespace, so a repeated name means the later file silently wins.
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(__dirname, "..");

function cssFiles(dir: string): string[] {
  return readdirSync(dir, { recursive: true, encoding: "utf8" })
    .filter((f) => f.endsWith(".css") && !f.split("/").pop()!.startsWith("._"))
    .map((f) => join(dir, f));
}

function keyframes(file: string): string[] {
  return [...readFileSync(file, "utf8").matchAll(/@keyframes\s+([\w-]+)/g)].map((m) => m[1]!);
}

describe.each(["user", "admin"])("%s bundle keyframes", (app) => {
  it("defines every keyframe name in one stylesheet only", () => {
    const owner = new Map<string, string>();
    const clashes: string[] = [];
    for (const file of [...cssFiles(join(SRC, "shared/styles")), ...cssFiles(join(SRC, app))]) {
      for (const name of new Set(keyframes(file))) {
        const first = owner.get(name);
        if (first) clashes.push(`${name}: ${first} and ${file}`);
        else owner.set(name, file);
      }
    }
    expect(owner.size).toBeGreaterThan(0);
    expect(clashes).toEqual([]);
  });
});
