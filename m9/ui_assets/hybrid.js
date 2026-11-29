"use strict";

const result = document.querySelector("#result");
const heading = document.querySelector("h1");

if (location.search) {
  heading.focus();
}

result.addEventListener("click", async (event) => {
  const link = event.target.closest("a");
  if (!link || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) {
    return;
  }
  event.preventDefault();
  try {
    const response = await fetch(link.href);
    const documentFromServer = new DOMParser().parseFromString(await response.text(), "text/html");
    const updated = documentFromServer.querySelector("#result");
    if (!updated) {
      throw new Error("missing result");
    }
    result.replaceChildren(...updated.children);
    // A fresh navigation is always available with Back or Reload.
    history.pushState({}, "", link.href);
    heading.focus();
  } catch {
    location.assign(link.href);
  }
});

window.addEventListener("popstate", () => location.reload());
