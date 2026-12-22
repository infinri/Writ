"use strict";

const status = document.querySelector("#result [role=status]");
const details = document.querySelector("#result-details");
const heading = document.querySelector("h1");

function append(parent, tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  parent.append(element);
  return element;
}

function render(view) {
  details.replaceChildren();
  if (view.rows.length) {
    const rows = document.createElement("dl");
    for (const [label, value] of view.rows) {
      append(rows, "dt", label);
      append(rows, "dd", value);
    }
    details.append(rows);
  }
  if (view.next) {
    const [label, state] = view.next;
    const link = append(details, "a", label);
    const url = new URL(location.href);
    url.searchParams.set("state", state);
    link.href = url;
  }
  status.textContent = view.status;
}

async function load() {
  const page = location.pathname === "/" ? "/install" : location.pathname;
  try {
    const response = await fetch("/api" + page + location.search);
    render(await response.json());
  } catch {
    render({status: "Management view unavailable", rows: [], next: null});
  }
  if (location.search && !location.hash && document.activeElement === document.body) {
    heading.focus();
  }
}

load();
