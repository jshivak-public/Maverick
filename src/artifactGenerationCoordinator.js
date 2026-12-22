let activeJob = null;
const waitingJobs = [];

function abortError() {
  try {
    return new DOMException("The queued artifact generation was cancelled.", "AbortError");
  } catch {
    const error = new Error("The queued artifact generation was cancelled.");
    error.name = "AbortError";
    return error;
  }
}

function pump() {
  if (activeJob) return;
  while (waitingJobs.length) {
    const job = waitingJobs.shift();
    if (!job || job.cancelled || job.signal?.aborted) {
      job?.reject?.(abortError());
      continue;
    }
    activeJob = job;
    Promise.resolve()
      .then(job.task)
      .then(job.resolve, job.reject)
      .finally(() => {
        job.cleanup();
        activeJob = null;
        pump();
      });
    return;
  }
}

/**
 * Serialize expensive canonical-artifact generators inside one browser tab.
 *
 * Schematic, firmware, and Virtual Prototype generation all read the same
 * architecture revision and can each return large streamed artifacts. Running
 * them at once needlessly competes for the model deployment and makes commit
 * timing difficult to explain. The second request now waits with its original
 * architecture snapshot, then commits only its own artifact field.
 */
export function runArtifactGenerationExclusive(options = {}, task) {
  const kind = String(options.kind || "artifact");
  const signal = options.signal;
  const onQueued = typeof options.onQueued === "function" ? options.onQueued : null;
  if (typeof task !== "function") return Promise.reject(new TypeError("Artifact generation task must be a function."));
  if (signal?.aborted) return Promise.reject(abortError());

  return new Promise((resolve, reject) => {
    const job = {
      kind,
      signal,
      task,
      cancelled: false,
      resolve,
      reject,
      cleanup: () => {},
    };
    const queued = Boolean(activeJob || waitingJobs.length);
    if (queued) onQueued?.(activeJob?.kind || waitingJobs[0]?.kind || "artifact");

    const handleAbort = () => {
      if (activeJob === job) return; // The task's own AbortSignal stops its fetch.
      job.cancelled = true;
      const index = waitingJobs.indexOf(job);
      if (index >= 0) waitingJobs.splice(index, 1);
      reject(abortError());
    };
    if (signal) {
      signal.addEventListener("abort", handleAbort, { once: true });
      job.cleanup = () => signal.removeEventListener("abort", handleAbort);
    }
    waitingJobs.push(job);
    pump();
  });
}

export function artifactGenerationCoordinatorState() {
  return {
    activeKind: activeJob?.kind || "",
    queuedKinds: waitingJobs.filter((job) => !job.cancelled).map((job) => job.kind),
  };
}
