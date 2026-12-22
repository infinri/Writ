const target = new URL(document.querySelector("a").href);
target.search = window.location.search;
target.hash = window.location.hash;
window.location.replace(target.href);
