import { spawn, spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, "..");
const host = process.env.HOST || "127.0.0.1";
const port = process.env.PORT || "8000";
const apiOnly = process.argv.includes("--api-only");

function findPython() {
  const candidates =
    process.platform === "win32"
      ? [
          ["py", ["-3"]],
          ["python", []],
          ["python3", []],
        ]
      : [
          ["python3", []],
          ["python", []],
        ];
  for (const [cmd, args] of candidates) {
    const res = spawnSync(cmd, [...args, "--version"], { encoding: "utf8" });
    const output = `${res.stdout || ""}${res.stderr || ""}`;
    if (res.status === 0 && /Python 3\./i.test(output)) {
      return { cmd, args };
    }
  }
  return null;
}

async function isApiHealthy() {
  try {
    const res = await fetch(`http://${host}:${port}/api/v1/health`, {
      signal: AbortSignal.timeout(1000),
    });
    if (!res.ok) return false;
    const data = await res.json().catch(() => ({}));
    return Boolean(data && data.ok);
  } catch {
    return false;
  }
}

let apiProc = null;
let viteProc = null;
let shuttingDown = false;

function shutdown(code = 0) {
  if (shuttingDown) return;
  shuttingDown = true;
  if (viteProc && !viteProc.killed) viteProc.kill("SIGTERM");
  if (apiProc && !apiProc.killed) apiProc.kill("SIGTERM");
  setTimeout(() => process.exit(code), 150);
}

process.on("SIGINT", () => shutdown(0));
process.on("SIGTERM", () => shutdown(0));

async function main() {
  const alreadyRunning = await isApiHealthy();
  if (alreadyRunning) {
    console.log(`[API] Server sudah aktif di http://${host}:${port}, memakai instance yang ada.`);
    if (apiOnly) return;
  } else {
    const py = findPython();
    if (!py) {
      console.error(
        "Error: Python 3 tidak ditemukan. Pasang Python 3 (dan centang 'Add Python to PATH' di Windows) untuk menjalankan backend SQLite server.py."
      );
      process.exit(1);
    }
    console.log(`[API] Menjalankan ${py.cmd} ${[...py.args, "server.py"].join(" ")} ...`);
    apiProc = spawn(py.cmd, [...py.args, "server.py"], {
      cwd: rootDir,
      stdio: "inherit",
      env: process.env,
    });
    apiProc.on("exit", (code) => {
      if (!shuttingDown && code !== 0) {
        console.error(`[API] server.py berhenti dengan kode ${code}.`);
        if (apiOnly) shutdown(code || 1);
      }
    });
  }

  if (apiOnly) return;

  const viteBin = path.join(rootDir, "node_modules", "vite", "bin", "vite.js");
  console.log("[VITE] Menjalankan Vite dev server...");
  viteProc = spawn(process.execPath, [viteBin], {
    cwd: rootDir,
    stdio: "inherit",
    env: process.env,
  });
  viteProc.on("exit", (code) => {
    shutdown(code ?? 0);
  });
  viteProc.on("error", (err) => {
    console.error("[VITE] Gagal menjalankan Vite. Pastikan sudah menjalankan `npm install` terlebih dahulu.");
    console.error(err.message);
    shutdown(1);
  });
}

main();
