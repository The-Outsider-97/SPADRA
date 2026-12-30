import { rmSync } from "node:fs";

/** Removes a suite's temporary folder. On Windows the files of a process that has just ended stay locked for a moment, and Node 24's own `maxRetries` does not wait for that case (EPERM), so the wait is here.
 *  A folder that is still locked after ten seconds is a server that did not stop: that is reported, not swallowed. */
export async function removeFolder(folder) {
  for (const end = Date.now() + 10000; ;) {
    try { rmSync(folder, { recursive: true, force: true }); return; }
    catch (error) {
      if (Date.now() > end || !["EPERM", "EBUSY", "ENOTEMPTY", "EACCES"].includes(error.code)) throw error;
      await new Promise((done) => setTimeout(done, 200));
    }
  }
}
