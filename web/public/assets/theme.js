// Tema claro/oscuro. Va como archivo propio (no <script is:inline>) porque la CSP
// de Astro solo admite scripts en línea cuyo hash calcula, y este no lo incluye.
// Se carga de forma bloqueante en <head> para aplicar el tema antes de pintar.
(() => {
  const KEY = "certiface-theme";
  const root = document.documentElement;
  let theme = "dark";
  try { if (localStorage.getItem(KEY) === "light") theme = "light"; } catch {}

  const applyTheme = (value) => {
    root.dataset.theme = value;
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", value === "light" ? "#f6f3ed" : "#100c0b");
    document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
      const label = value === "light" ? "Cambiar a tema oscuro" : "Cambiar a tema claro";
      button.setAttribute("aria-label", label);
      button.setAttribute("title", label);
      const caption = button.querySelector(".theme-toggle-label");
      if (caption) caption.textContent = value === "light" ? "Oscuro" : "Claro";
    });
  };

  applyTheme(theme);
  document.addEventListener("DOMContentLoaded", () => applyTheme(root.dataset.theme));
  document.addEventListener("click", (event) => {
    if (!(event.target instanceof Element) || !event.target.closest("[data-theme-toggle]")) return;
    const next = root.dataset.theme === "light" ? "dark" : "light";
    applyTheme(next);
    try { localStorage.setItem(KEY, next); } catch {}
  });
  window.addEventListener("storage", (event) => {
    if (event.key === KEY) applyTheme(event.newValue === "light" ? "light" : "dark");
  });
})();
