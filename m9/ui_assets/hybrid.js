"use strict";

const status = document.querySelector("#result [role=status]");
const details = document.querySelector("#result-details");
const heading = document.querySelector("h1");
let renderedState = location.search;
let pendingNavigation = null;

if (location.search && !location.hash && document.activeElement === document.body) {
  heading.focus();
}

details.addEventListener("click", async (event) => {
  const link = event.target.closest("a");
  if (!link || event.defaultPrevented || event.button !== 0 || event.altKey
      || event.ctrlKey || event.metaKey || event.shiftKey
      || link.hasAttribute("target") || link.hasAttribute("download")) {
    return;
  }
  const destination = new URL(link.href);
  if (destination.origin !== location.origin || destination.pathname !== location.pathname
      || destination.hash) {
    return;
  }
  event.preventDefault();
  if (pendingNavigation) {
    return;
  }
  const navigation = new AbortController();
  const initialFocus = document.activeElement;
  pendingNavigation = navigation;
  details.setAttribute("aria-busy", "true");
  try {
    const response = await fetch(destination, {signal: navigation.signal, redirect: "error"});
    if (![200, 409].includes(response.status)
        || response.headers.get("Content-Type")?.split(";")[0].trim() !== "text/html") {
      throw new Error("unexpected management response");
    }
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
    if (location.href !== destination.href) {
      history.pushState({}, "", destination);
    }
    renderedState = location.search;
    // Move focus when the initiating control is still active or when the
    // active control would disappear. A user who moved elsewhere keeps focus.
    const active = document.activeElement;
    const focusResult = details.contains(active)
      || (active === document.body && initialFocus === document.body);
    details.replaceChildren(...updatedDetails.children);
    status.textContent = updatedStatus.textContent;
    if (focusResult) {
      heading.focus();
    }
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
