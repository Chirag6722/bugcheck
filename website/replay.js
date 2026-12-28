// The terminal plays the saved run again. Without this script all lines are there from the beginning.
{
  const box = document.querySelector(".terminal"), lines = [...box.querySelectorAll("pre span")], command = lines[0], text = command.textContent, whole = [...command.childNodes];
  const button = document.createElement("button"), wait = time => new Promise(done => setTimeout(done, time));
  let run = 0;
  button.type = "button"; button.className = "button";
  const show = () => { command.replaceChildren(...whole); for (const line of lines) line.classList.remove("hide", "now"); button.textContent = "Replay"; };
  const play = async () => {
    const mine = ++run, stopped = () => mine !== run;
    for (const line of lines) { line.classList.add("hide"); line.classList.remove("now"); }
    command.classList.remove("hide"); button.textContent = "Stop";
    // The command appears as if somebody types it. The rest of it stays invisible in its place, so no line jumps
    const rest = document.createElement("span"); rest.className = "hide";
    for (let at = 0; at < text.length; at += 3) {
      rest.textContent = text.slice(at); command.replaceChildren(text.slice(0, at), rest);
      await wait(24); if (stopped()) return;
    }
    command.replaceChildren(...whole);
    for (const line of lines.slice(1)) {
      const step = line.dataset.step;
      await wait(step ? 750 : line.textContent.includes("stuck at") || line.textContent.includes("flipped") ? 150 : 60);
      if (stopped()) return;
      if (step) { for (const other of lines) other.classList.remove("now"); line.classList.add("now"); }
      line.classList.remove("hide");
    }
    await wait(900); if (!stopped()) show();
  };
  button.addEventListener("click", () => { if (button.textContent === "Stop") { run++; show(); } else play(); });
  show(); box.querySelector(".title").append(button);
  // It plays by itself one time, when the reader comes to it. Not for people who switched off animations
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) new IntersectionObserver(([seen], watch) => { if (seen.isIntersecting) { watch.disconnect(); play(); } }, { threshold: .35 }).observe(box);
}
