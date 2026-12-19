// The phone's own pieces (19 Dec 2026), for the website and the admin console: the account sheet behind the round
// button, the browser bar's colour, and "Add to home screen". The layout is in phone.css; the tabs are marked by
// setTop() and filled by main.js, like the sidebar.

import { $ } from "./core.js";

const installed = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const isApple = /iPhone|iPad|iPod/.test(navigator.userAgent);
let offer = null;            // Chrome's install question, kept for our button
window.addEventListener("beforeinstallprompt", (e) => { offer = e; });
window.addEventListener("appinstalled", () => { offer = null; });

/** The browser bar takes the page's colour, in light and dark. */
function paintBar() { $("themeColor").content = getComputedStyle(document.documentElement).getPropertyValue("--shell").trim(); }

export function initPhone() {
  const sheet = $("account"), press = (id) => { sheet.close(); $(id).click(); };
  $("accountBtn").addEventListener("click", () => {
    $("acName").textContent = $("whoAmI").textContent;
    $("acThemeLabel").textContent = $("themeLabel").textContent;
    $("acThemeIcon").setAttribute("href", $("themeIcon").getAttribute("href"));
    $("acInstall").hidden = installed();
    $("acInstallHelp").hidden = true;
    sheet.showModal();
  });
  $("acClose").addEventListener("click", () => sheet.close());
  sheet.addEventListener("click", (e) => { if (e.target === sheet) sheet.close(); });      // outside the sheet
  $("acTheme").addEventListener("click", () => press("themeBtn"));
  $("acSignOut").addEventListener("click", () => press("signOut"));
  $("acPassword")?.addEventListener("click", () => sheet.close());
  window.addEventListener("hashchange", () => { if (sheet.open) sheet.close(); });
  $("acInstall").addEventListener("click", async () => {
    if (offer) {                                       // Android: Chrome asks; if it can't, the words below help
      const ask = offer;
      offer = null;
      try { await ask.prompt(); sheet.close(); return; } catch { /* fall through */ }
    }
    $("acInstallHelp").textContent = isApple ? "Tap the browser's Share button, then Add to Home Screen."
      : "Open the browser's menu, then choose Add to Home screen or Install app.";
    $("acInstallHelp").hidden = false;
  });
  paintBar();
  new MutationObserver(paintBar).observe(document.documentElement, { attributeFilter: ["data-theme"] });
}
