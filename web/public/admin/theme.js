// Sets the saved theme before first paint (an external file, because the CSP forbids inline scripts).
// Light by default; dark only when the person chooses it. Same key as the approved mockups.
try {
  document.documentElement.dataset.theme = localStorage.getItem("cradle-theme") === "dark" ? "dark" : "light";
} catch {
  document.documentElement.dataset.theme = "light";
}
