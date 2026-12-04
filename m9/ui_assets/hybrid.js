"use strict";

const status = document.querySelector("#result [role=status]");
const details = document.querySelector("#result-details");
const heading = document.querySelector("h1");
let renderedState = location.search;
let pendingNavigation = null;

if (location.search) {
  heading.focus();
}

details.addEventListener("click", async (event) => {
  const link = event.target.closest("a");
  if (!link || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) {
    return;
  }
  event.preventDefault();
  if (pendingNavigation) {
    return;
  }
  const destination = link.href;
  const navigation = new AbortController();
  pendingNavigation = navigation;
  details.setAttribute("aria-busy", "true");
  try {
    const response = await fetch(destination, {signal: navigation.signal});
    const documentFromServer = new DOMParser().parseFromString(await response.text(), "text/html");
    if (navigation.signal.aborted) {
      return;
    }
    const updatedStatus = documentFromServer.querySelector("#result [role=status]");
    const updatedDetails = documentFromServer.querySelector("#result-details");
    if (!updatedStatus || !updatedDetails) {
      throw new Error("missing result");
    }
    // A fresh navigation is always available with Back or Reload.
    history.pushState({}, "", destination);
    renderedState = location.search;
    details.replaceChildren(...updatedDetails.children);
    status.textContent = updatedStatus.textContent;
    heading.focus();
  } catch {
    if (!navigation.signal.aborted) {
      location.assign(destination);
    }
  } finally {
    if (pendingNavigation === navigation) {
      pendingNavigation = null;
      details.removeAttribute("aria-busy");
    }
  }
});

window.addEventListener("popstate", () => {
  pendingNavigation?.abort();
  pendingNavigation = null;
  details.removeAttribute("aria-busy");
  if (renderedState !== location.search) {
    location.reload();
  }
});
