// Reads campaign pages with your own sign-in and hands them to RAVENHALL on this computer.
// It never sees your password. It joins a campaign only when the autopilot you switched on asks for it, and never posts or submits.
importScripts("key.js"); // made by start.bat
const HOME = "http://localhost:8000", SITE = "https://contentrewards.com/c/campaigns/";
const ID = /^[0-9a-f]{8}-[0-9a-f-]{27}$/;
let busy = false;

async function home(path, body) {
  const r = await fetch(HOME + path, {
    method: body ? "POST" : "GET", credentials: "omit", cache: "no-store",
    headers: {"X-Ravenhall-Key": RAVENHALL_KEY, "X-Ravenhall-Version": chrome.runtime.getManifest().version, "Content-Type": "application/json"},
    body: body && JSON.stringify(body)
  });
  if (!r.ok) throw new Error("RAVENHALL answered " + r.status);
  return r.json();
}

async function read(id) {
  if (!ID.test(id)) return {stop: false};
  const r = await fetch(SITE + id, {credentials: "include", cache: "no-store"});
  return home("/link/page", {id, status: r.status, html: r.ok ? await r.text() : ""});
}

async function check() {
  if (busy) return;
  busy = true;
  try {
    const {ids} = await home("/link/todo");
    for (const id of ids) {
      if ((await read(id)).stop) break;
      await new Promise(done => setTimeout(done, 5000)); // go slowly
    }
  } catch (e) {
    console.log("RAVENHALL link: " + e.message); // usually RAVENHALL is not running; the next check tries again
  } finally {
    busy = false;
  }
}

// Joins one campaign at a time, in a background tab. Only a tab opened here may press the button, so no website can trigger it.
let joining = null;
async function join() {
  if (joining) return;
  try {
    const {id} = await home("/link/join");
    if (!id || !ID.test(id)) return;
    const tab = await chrome.tabs.create({url: SITE + id + "#ravenhall-join", active: false});
    joining = {id, tab: tab.id};
    setTimeout(() => joined(tab.id, false, "The page didn't answer in time."), 28000);
  } catch (e) {} // RAVENHALL is not running
}
async function joined(tab, ok, note) {
  if (!joining || joining.tab !== tab) return;
  const {id} = joining;
  joining = null;
  try {
    await home("/link/joined", {id, ok, note: String(note).slice(0, 900)});
    if (ok) await read(id);
  } finally {
    chrome.tabs.remove(tab).catch(() => {});
  }
}

chrome.runtime.onMessage.addListener((m, from, answer) => {
  if (m.mayJoin) answer(!!joining && from.tab?.id === joining.tab && m.mayJoin === joining.id);
  else if ("joinDone" in m) joined(from.tab?.id, m.joinDone, m.note || "").catch(e => console.log(e.message));
  else if (m.joined) read(m.joined).catch(e => console.log(e.message));
});
// Shows a reminder when a clip is ready to post, or a link still has to be submitted.
async function remind() {
  try {
    for (const r of await home("/link/reminders"))
      chrome.notifications.create(HOME + r.path + "#" + r.id, {type: "basic", iconUrl: "icon.png", title: r.title, message: r.message, requireInteraction: true});
  } catch (e) {} // RAVENHALL is not running
}
chrome.notifications.onClicked.addListener(id => { chrome.tabs.create({url: id}); chrome.notifications.clear(id); });
chrome.alarms.onAlarm.addListener(a => a.name === "remind" ? (remind(), join()) : check());
chrome.alarms.get("remind").then(a => a || chrome.alarms.create("remind", {periodInMinutes: 1}));
chrome.alarms.get("check").then(a => a || chrome.alarms.create("check", {periodInMinutes: 15}));
chrome.runtime.onInstalled.addListener(check);
chrome.runtime.onStartup.addListener(check);
