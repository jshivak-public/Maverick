import { readdir } from "node:fs/promises";
import { spawn } from "node:child_process";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const scriptDirectory = path.dirname(fileURLToPath(import.meta.url));
const repositoryRoot = path.resolve(scriptDirectory, "..");
const sourceRoot = path.join(repositoryRoot, "src");

async function discoverTestFiles(directory) {
  const entries = await readdir(directory, { withFileTypes: true });
  const discovered = [];

  for (const entry of entries) {
    const absolutePath = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      discovered.push(...await discoverTestFiles(absolutePath));
    } else if (entry.isFile() && entry.name.endsWith(".test.mjs")) {
      discovered.push(absolutePath);
    }
  }

  return discovered;
}

function runNodeTests(testFiles) {
  const relativeFiles = testFiles
    .map((testFile) => path.relative(repositoryRoot, testFile))
    .sort((left, right) => left.localeCompare(right));

  if (relativeFiles.length === 0) {
    throw new Error(`No *.test.mjs files were found under ${sourceRoot}`);
  }

  console.log(`Discovered ${relativeFiles.length} frontend test files.`);

  const child = spawn(process.execPath, ["--test", ...relativeFiles], {
    cwd: repositoryRoot,
    env: process.env,
    stdio: "inherit",
    shell: false,
  });

  child.on("error", (error) => {
    console.error(`Unable to start the Node test runner: ${error.message}`);
    process.exitCode = 1;
  });

  child.on("exit", (code, signal) => {
    if (signal) {
      console.error(`Frontend tests terminated by signal ${signal}.`);
      process.exitCode = 1;
      return;
    }
    process.exitCode = code ?? 1;
  });
}

try {
  const testFiles = await discoverTestFiles(sourceRoot);
  runNodeTests(testFiles);
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
}
