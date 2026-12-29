// A "Copy" button at each command. Without this script the page is complete, only without the buttons.
for (const box of document.querySelectorAll(".command")) {
  const button = document.createElement("button"), code = box.querySelector("code");
  button.type = "button"; button.className = "button"; button.textContent = "Copy";
  button.setAttribute("aria-label", "Copy this command");
  const say = word => { button.textContent = word; button.setAttribute("aria-label", word); setTimeout(() => { button.textContent = "Copy"; button.setAttribute("aria-label", "Copy this command"); }, 2000); };
  button.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(code.textContent); say("Copied"); }
    catch { getSelection().selectAllChildren(code); say(document.execCommand("copy") ? "Copied" : "Marked"); }
  });
  box.append(button);
  // A line breaks only at a space, and not inside "~/result.json". Who types it by hand would put a space there. The text stays the same
  code.replaceChildren(...code.textContent.split(/(\s+)/).map((part, place) => {
    if (place % 2) return part;
    const word = document.createElement("span"); word.textContent = part; return word;
  }));
}
