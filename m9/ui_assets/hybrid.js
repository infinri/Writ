"use strict";

const status = document.querySelector("#result [role=status]");
const details = document.querySelector("#result-details");
const heading = document.querySelector("h1");
let renderedState = location.search;

if (location.search) {
  heading.focus();
}

details.addEventListener("click", async (event) => {
  const link = event.target.closest("a");
  if (!link || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) {
    return;
  }
  event.preventDefault();
  try {
    const response = await fetch(link.href);
    const documentFromServer = new DOMParser().parseFromString(await response.text(), "text/html");
    const updatedStatus = documentFromServer.querySelector("#result [role=status]");
    const updatedDetails = documentFromServer.querySelector("#result-details");
    if (!updatedStatus || !updatedDetails) {
      throw new Error("missing result");
    }
    details.replaceChildren(...updatedDetails.children);
    status.textContent = updatedStatus.textContent;
    // A fresh navigation is always available with Back or Reload.
    history.pushState({}, "", link.href);
    renderedState = location.search;
    heading.focus();
  } catch {
    location.assign(link.href);
  }
});

window.addEventListener("popstate", () => {
  if (renderedState !== location.search) {
    location.reload();
  }
});
