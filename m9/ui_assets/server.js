"use strict";

if (location.search && !location.hash && document.activeElement === document.body) {
  document.querySelector("h1").focus();
}
