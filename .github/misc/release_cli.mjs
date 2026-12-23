#!/usr/bin/env node
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../..");
const cli = path.join(here, "node_modules", "semantic-release", "bin", "semantic-release.js");
if (!existsSync(cli)) {
  console.error(
    "semantic-release is not installed; run npm ci --prefix .github/misc first."
  );
  process.exit(2);
}

function repositoryUrl() {
  let remote = "";
  const git =
    process.platform === "win32" ? String.raw`C:\Program Files\Git\cmd\git.exe` : "/usr/bin/git";
  try {
    remote = execFileSync(git, ["config", "--get", "remote.origin.url"], {
      cwd: root,
      encoding: "utf8",
    }).trim();
  } catch {
    return "";
  }
  if (!remote) return "";
  if (remote.startsWith("git@")) {
    const rest = remote.slice(4);
    const separator = rest.indexOf(":");
    if (separator > 0) {
      remote = `https://${rest.slice(0, separator)}/${rest.slice(separator + 1)}`;
    }
  } else if (remote.startsWith("ssh://")) {
    const parsed = new URL(remote);
    remote = `https://${parsed.hostname}${parsed.pathname}`;
  }
  return remote.replace(/\.git$/, "");
}

const args = [cli, "--extends", path.join(here, ".releaserc.json")];
const repo = repositoryUrl();
if (repo) args.push("-r", repo);
args.push(...process.argv.slice(2));
const result = spawnSync(process.execPath, args, { cwd: root, stdio: "inherit" });
process.exit(result.status ?? 1);
