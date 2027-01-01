// Notices when the campaign you are looking at says "Joined", so RAVENHALL can start at once.
let told = "";
setInterval(() => {
  const id = (location.pathname.match(/^\/c\/campaigns\/([0-9a-f-]{36})/) || [])[1];
  if (!id || id === told || document.hidden || !chrome.runtime?.id) return;
  const joined = [...document.querySelectorAll("button,a,span,div")].some(e => !e.children.length && e.textContent.trim() === "Joined");
  if (joined) { told = id; chrome.runtime.sendMessage({joined: id}); }
}, 3000);
