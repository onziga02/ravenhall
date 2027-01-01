// Notices when the campaign you are looking at says "Joined", so RAVENHALL can start at once.
let told = "";
setInterval(() => {
  const id = (location.pathname.match(/^\/c\/campaigns\/([0-9a-f-]{36})/) || [])[1];
  if (!id || id === told || document.hidden || !chrome.runtime?.id) return;
  const joined = [...document.querySelectorAll("button,a,span,div")].some(e => !e.children.length && e.textContent.trim() === "Joined");
  if (joined) { told = id; chrome.runtime.sendMessage({joined: id}); }
}, 3000);

// Presses "Join Campaign" when the add-on opened this tab for that. It stops at anything it doesn't fully understand.
const words = e => e.textContent.replace(/\s+/g, " ").trim();
const wait = ms => new Promise(done => setTimeout(done, ms));
const seen = e => e.getClientRects().length > 0;
async function joinCampaign() {
  const id = (location.pathname.match(/^\/c\/campaigns\/([0-9a-f-]{36})/) || [])[1];
  if (location.hash !== "#ravenhall-join" || !id) return;
  let may = false; // a fast page can ask before the add-on has noted the tab
  for (let i = 0; i < 4 && !may; i++) {
    if (i) await wait(700);
    may = await chrome.runtime.sendMessage({mayJoin: id});
  }
  if (!may) return;
  const done = (ok, note) => chrome.runtime.sendMessage({joinDone: ok, note});
  const isJoined = () => [...document.querySelectorAll("button,span,div")].some(e => !e.children.length && words(e) === "Joined");
  let pressed = 0;
  for (let i = 0; i < 20; i++) {
    await wait(1000);
    if (isJoined()) return done(true, "");
    const box = [...document.querySelectorAll('[role="dialog"],[role="alertdialog"]')].filter(seen).pop();
    if (!box) {
      const b = [...document.querySelectorAll("button")].find(b => words(b) === "Join Campaign" && !b.disabled && seen(b));
      if (b && !pressed) { pressed = 1; b.click(); }
      continue;
    }
    if (!pressed) return done(false, "Something was open on the page: " + words(box));
    // questions, files, payments, sign-ins and puzzles are for a person
    if (box.querySelector('textarea,select,iframe,input:not([type="checkbox"]):not([type="hidden"])') || /captcha|verify you|card number|pay to join|entry fee|deposit|sign in|log in|\bapply (to|now|for)\b|application/i.test(words(box)))
      return done(false, "It asks for something only you can answer: " + words(box));
    for (const t of box.querySelectorAll('input[type="checkbox"],[role="checkbox"]'))
      if (!(t.checked || t.getAttribute("aria-checked") === "true")) t.click();
    await wait(300);
    const b = [...box.querySelectorAll("button")].find(b => !b.disabled && /^(join|join campaign|confirm|continue|i agree|agree|accept|agree (and|&) join|accept (and|&) join|got it)$/i.test(words(b)));
    if (!b || pressed > 4) return done(false, "RAVENHALL didn't recognise the next step: " + words(box));
    pressed++;
    b.click();
  }
  done(false, pressed ? "The page didn't confirm it." : "There was no Join button.");
}
joinCampaign();
