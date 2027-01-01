// Copy buttons, countdowns and local times. Everything else works without this file.
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-copy]");
  if (!b) return;
  const words = b.textContent;
  try { await navigator.clipboard.writeText(document.getElementById(b.dataset.copy).textContent); b.textContent = "Copied"; }
  catch { b.textContent = "Select the text and copy it"; }
  setTimeout(() => { b.textContent = words; }, 2000);
});
function tick() {
  for (const el of document.querySelectorAll("[data-until]")) {
    const s = Math.round((new Date(el.dataset.until) - Date.now()) / 1000), n = Math.abs(s);
    const t = n >= 3600 ? `${Math.floor(n / 3600)} h ${Math.floor(n % 3600 / 60)} min` : `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
    el.textContent = s >= 0 ? `${t} left` : `${t} late`;
    el.className = s < 0 || s < 420 ? "count stop" : "count warn";
  }
}
if (document.querySelector("[data-until]")) { tick(); setInterval(tick, 1000); }
for (const t of document.querySelectorAll("time[datetime]"))
  t.textContent = new Date(t.dateTime).toLocaleString([], {weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});
const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
if (zone && document.body.dataset.zone && zone !== document.body.dataset.zone)
  fetch("/timezone", {method: "POST", body: new URLSearchParams({zone})});
