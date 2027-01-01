// Reads campaign pages with your own sign-in and hands them to RAVENHALL on this computer.
// It only reads. It never sees your password, and never joins, posts or submits anything.
importScripts("key.js"); // made by start.bat
const HOME = "http://localhost:8000", SITE = "https://contentrewards.com/c/campaigns/";
const ID = /^[0-9a-f]{8}-[0-9a-f-]{27}$/;
let busy = false;

async function home(path, body) {
  const r = await fetch(HOME + path, {
    method: body ? "POST" : "GET", credentials: "omit", cache: "no-store",
    headers: {"X-Ravenhall-Key": RAVENHALL_KEY, "Content-Type": "application/json"},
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

chrome.runtime.onMessage.addListener(m => { if (m.joined) read(m.joined).catch(e => console.log(e.message)); });
// Shows a reminder when a clip is ready to post, or a link still has to be submitted.
async function remind() {
  try {
    for (const r of await home("/link/reminders"))
      chrome.notifications.create(HOME + r.path + "#" + r.id, {type: "basic", iconUrl: "icon.png", title: r.title, message: r.message, requireInteraction: true});
  } catch (e) {} // RAVENHALL is not running
}
chrome.notifications.onClicked.addListener(id => { chrome.tabs.create({url: id}); chrome.notifications.clear(id); });
chrome.alarms.onAlarm.addListener(a => a.name === "remind" ? remind() : check());
chrome.alarms.get("remind").then(a => a || chrome.alarms.create("remind", {periodInMinutes: 1}));
chrome.alarms.get("check").then(a => a || chrome.alarms.create("check", {periodInMinutes: 15}));
chrome.runtime.onInstalled.addListener(check);
chrome.runtime.onStartup.addListener(check);
