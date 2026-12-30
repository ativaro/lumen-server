// Starts the page once more when its files did not arrive. The browser drops the requests that are under way when the
// network changes (another WLAN, a phone that wakes up), and a file that failed stays failed until the page is loaded
// again. After three tries it says so, with the words of src/en.json.
(() => {
  const key = 'lumen-start-tries', own = url => url.startsWith(location.origin + '/');
  let handled = false;
  const lost = () => {
    const box = document.querySelector('.lumen-startup');
    // Only while the page has not started: a file that fails later is the app's own business.
    if (handled || !box) return;
    handled = true;
    // The page did not get its files, so the app does not start on it: it finds no root, and the page loads again or says so.
    document.getElementById('root')?.replaceWith(box);
    let tries;
    try {
      const [count, at] = (sessionStorage.getItem(key) || '').split(':');
      tries = Date.now() - at < 60000 ? +count : 0;
      if (tries < 3) sessionStorage.setItem(key, `${tries + 1}:${Date.now()}`);
    } catch { tries = 3; } // nowhere to count: no second try
    if (tries < 3) return void setTimeout(() => location.reload(), 1000 * (tries + 1));
    let saved;
    try { saved = localStorage.getItem('lumen-language'); } catch {}
    const english = saved === 'en' || (saved !== 'de' && !/^de(?:-|$)/i.test(navigator.language));
    const notice = document.createElement('div'), reload = document.createElement('button');
    notice.className = 'error notice';
    notice.setAttribute('role', 'alert');
    notice.lang = english ? 'en' : 'de';
    notice.textContent = english ? 'No connection to the server. Please check your network connection.' : 'Keine Verbindung zum Server. Bitte prüfe deine Netzwerkverbindung.';
    reload.textContent = english ? 'Reload' : 'Neu laden';
    reload.onclick = () => location.reload();
    notice.append(reload);
    box.replaceChildren(notice);
    // A page that got none of its style sheets would show this notice bare: serif on white, a button of 21 px. It carries a small look of
    // its own, in a layer, so that every rule of the page wins over it and the notice looks as before where the sheets are there; for
    // that it sets only what the page's rules set on these elements too. (A sheet made here is allowed by the page's content security
    // policy; a style tag or a style attribute is not.)
    try {
      const base = new CSSStyleSheet();
      base.replaceSync(`@layer lumen-start {
        .lumen-startup { box-sizing: border-box; max-width: 640px; margin: 12vh auto; padding: 24px; font-family: system-ui, sans-serif; }
        .error.notice { display: flex; justify-content: space-between; align-items: center; padding: 14px 17px; border: 1px solid #e3a9a4; border-radius: 8px; color: #8c1d18; background: #fdecea; font-size: 14px; }
        .error.notice > button { min-height: 44px; border: 1px solid #8c1d18; color: #8c1d18; background: #fff; font: inherit; cursor: pointer; }
      }`);
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, base];
    } catch {} // a browser without it shows the notice as it did
  };
  // Only the page's own files (not what an extension adds).
  addEventListener('error', event => {
    const script = event.target;
    if (script?.tagName === 'SCRIPT' && own(script.src)) lost();
  }, true);
  // This is a plain script at the end of the page: every browser runs it, and the app's scripts, only once the style sheets
  // of the page are settled (a deferred one does not wait in Safari). One of ours without a single rule did not arrive: a
  // lost connection, or an answer that is no sheet. (Its event may be gone already, and not every browser says more.)
  // A page the service worker kept from before an update still loads this script deferred: nothing is judged there.
  if (!document.currentScript?.defer && [...document.querySelectorAll('link[rel=stylesheet]')].some(link => {
    try { return own(link.href) && !link.sheet.cssRules.length; } catch { return true; }
  })) lost();
  // A start that went well (the app has replaced the placeholder) forgets the tries of an earlier loss, so that a new loss gets
  // all three again. A page that lost files keeps its placeholder: its count stays.
  addEventListener('load', () => setTimeout(() => {
    if (!document.querySelector('.lumen-startup')) try { sessionStorage.removeItem(key); } catch {}
  }, 3000));
})();
