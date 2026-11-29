"use strict";

const result = document.querySelector("#result");
const heading = document.querySelector("h1");

function append(parent, tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  parent.append(element);
  return element;
}

function render(view) {
  result.replaceChildren();
  append(result, "p", view.status).setAttribute("role", "status");
  if (view.rows.length) {
    const details = document.createElement("dl");
    for (const [label, value] of view.rows) {
      append(details, "dt", label);
      append(details, "dd", value);
    }
    result.append(details);
  }
  if (view.next) {
    const [label, state] = view.next;
    const link = append(result, "a", label);
    const url = new URL(location.href);
    url.searchParams.set("state", state);
    link.href = url;
  }
}

async function load() {
  const page = location.pathname === "/" ? "/install" : location.pathname;
  try {
    const response = await fetch("/api" + page + location.search);
    render(await response.json());
  } catch {
    render({status: "Management view unavailable", rows: [], next: null});
  }
  if (location.search) {
    heading.focus();
  }
}

load();
