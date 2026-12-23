// hillab.run: the platform tabs and the copy buttons. Without this script the page still reads
// in full: every platform is shown, and the install command is plain text.

(() => {
  "use strict";

  // Platform tabs. Each has a link of its own (/#esp-idf), so a page can point at one platform.
  const tablist = document.getElementById("platform-tabs");
  if (tablist) {
    const tabs = [...tablist.querySelectorAll("[role=tab]")];
    const panel = (tab) => document.getElementById(tab.getAttribute("aria-controls"));
    const show = (tab) => {
      for (const other of tabs) {
        const on = other === tab;
        other.setAttribute("aria-selected", String(on));
        other.tabIndex = on ? 0 : -1;
        panel(other).hidden = !on;
      }
    };
    const choose = (tab) => {
      show(tab);
      history.replaceState(null, "", `#${panel(tab).id}`);
    };
    const fromHash = () => tabs.find((tab) => `#${panel(tab).id}` === location.hash);

    for (const tab of tabs) {
      panel(tab).setAttribute("role", "tabpanel");
      panel(tab).setAttribute("aria-labelledby", tab.id);
      tab.addEventListener("click", () => choose(tab));
    }
    tablist.addEventListener("keydown", (e) => {
      const i = tabs.indexOf(document.activeElement);
      const next = {
        ArrowRight: (i + 1) % tabs.length, ArrowLeft: (i - 1 + tabs.length) % tabs.length,
        Home: 0, End: tabs.length - 1,
      }[e.key];
      if (i < 0 || next === undefined) return;
      e.preventDefault();
      choose(tabs[next]);
      tabs[next].focus();
    });
    window.addEventListener("hashchange", () => {
      const tab = fromHash();
      if (!tab) return;
      show(tab);
      panel(tab).scrollIntoView();
    });
    tablist.hidden = false;
    show(fromHash() || tabs[0]);
    if (fromHash()) panel(fromHash()).scrollIntoView();
  }

  // Copy buttons, shown only where the clipboard is available. The result is announced through
  // a status region, since a button's changing text isn't read out.
  const status = document.getElementById("copy-status");
  const announce = (text) => {
    if (!status) return;
    status.textContent = "";
    setTimeout(() => (status.textContent = text), 50);
  };
  if (navigator.clipboard) {
    for (const button of document.querySelectorAll("button[data-copy]")) {
      const label = button.querySelector("span");
      button.hidden = false;
      button.addEventListener("click", async () => {
        const text = document.getElementById(button.dataset.copy).textContent;
        try {
          await navigator.clipboard.writeText(text);
          label.textContent = "Copied";
          button.dataset.done = "";
          announce("Copied the install command.");
        } catch {
          label.textContent = "Select and copy";
          announce("Couldn't copy. Select the command and copy it.");
        }
        setTimeout(() => {
          label.textContent = "Copy";
          delete button.dataset.done;
        }, 2000);
      });
    }
  }
})();
