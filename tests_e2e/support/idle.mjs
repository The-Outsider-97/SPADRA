// Wait for the page the way a person does: a moment for the click to be handled, then until SPADRA has answered. A fixed delay alone fails on a computer that is busy.
const watched = new WeakMap();

function watch(page) {
  let open = watched.get(page);
  if (!open) {
    open = new Set();
    watched.set(page, open);
    page.on("request", (r) => { if (new URL(r.url()).pathname.startsWith("/api/")) open.add(r); });
    for (const end of ["requestfinished", "requestfailed"]) page.on(end, (r) => open.delete(r));
    page.on("framenavigated", (f) => { if (f === page.mainFrame()) open.clear(); });
  }
  return open;
}

/** At least `ms`, and then until no request has been open for 60 ms (at most `limit`: what the test checks next then says what is wrong). */
export async function idle(page, ms = 350, limit = 15000) {
  const open = watch(page), until = Date.now() + limit;
  await page.waitForTimeout(ms);
  for (let quiet = 0; quiet < 3 && Date.now() < until;) { quiet = open.size ? 0 : quiet + 1; await page.waitForTimeout(20); }
}
