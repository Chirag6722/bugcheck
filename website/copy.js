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
}
