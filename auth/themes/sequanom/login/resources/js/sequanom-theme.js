(() => {
  const root = document.documentElement;
  const key = "sequanom.login.theme";
  const media = matchMedia("(prefers-color-scheme: dark)");
  let selected = null;
  try {
    const saved = localStorage.getItem(key);
    if (saved === "light" || saved === "dark") selected = saved;
  } catch {
  }
  const apply = () => {
    const value = selected || (media.matches ? "dark" : "light");
    root.dataset.sequanomTheme = value;
    root.classList.toggle("pf-v5-theme-dark", value === "dark");
    const button = document.getElementById("sequanom-theme-toggle");
    if (button) {
      button.textContent = value === "dark" ? "Light" : "Dark";
      button.setAttribute("aria-label", value === "dark" ? "Switch to light theme" : "Switch to dark theme");
    }
  };
  apply();
  document.addEventListener("DOMContentLoaded", () => {
    const header = document.getElementById("kc-header");
    if (!header) return;
    const button = document.createElement("button");
    button.type = "button";
    button.id = "sequanom-theme-toggle";
    header.append(button);
    button.addEventListener("click", () => {
      selected = root.dataset.sequanomTheme === "dark" ? "light" : "dark";
      try {
        localStorage.setItem(key, selected);
      } catch {
      }
      apply();
    });
    apply();
  });
  media.addEventListener("change", () => {
    if (!selected) apply();
  });
})();
