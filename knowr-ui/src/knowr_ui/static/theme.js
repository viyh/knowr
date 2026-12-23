// Sets the saved theme before the page is drawn; without one, the system's theme applies.
const saved = localStorage.getItem("knowr-theme");
if (saved === "light" || saved === "dark") document.documentElement.dataset.theme = saved;
