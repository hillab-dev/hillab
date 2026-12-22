// hillab.run: the attempt strip, the platform tabs and the copy buttons. Without this script
// the page still reads in full: the strip is drawn in HTML, every platform is shown, and the
// install command is plain text.

(() => {
  "use strict";

  // The attempt strip is a radio group: one attempt is selected at a time and the readout
  // under the strip describes it. Arrow keys move along the strip, oldest to newest.
  const strip = document.getElementById("strip");
  const readout = document.getElementById("readout");
  if (strip && readout) {
    const items = [...strip.querySelectorAll("li")];
    const glyph = (status) =>
      `<svg class="g" aria-hidden="true"><use href="#g-${status}"/></svg>`;
    const esc = (s) => s.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);

    const describe = (li) => {
      const d = li.dataset;
      const retried = d.r
        ? `<span class="tag t-retried">${glyph("retried")}retried</span>`
        : "";
      const extra = d.x ? `<span class="why-line">${esc(d.x)}</span>` : "";
      return (
        `<span class="tag t-${d.s}">${glyph(d.s)}${d.s}</span>${retried}` +
        `<span class="mono">${esc(d.t)}</span>` +
        `<span class="mono">${d.d} s</span>` +
        `<span class="mono">${esc(d.at)}</span>` +
        `<span class="mono muted">${esc(d.c)}</span>${extra}`
      );
    };

    const select = (li, focus) => {
      for (const other of items) {
        const on = other === li;
        other.setAttribute("aria-checked", String(on));
        other.tabIndex = on ? 0 : -1;
      }
      readout.innerHTML = describe(li);
      if (focus) li.focus();
    };

    strip.setAttribute("role", "radiogroup");
    for (const li of items) {
      li.setAttribute("role", "radio");
      li.setAttribute("aria-label", li.querySelector(".vh").textContent);
      li.addEventListener("click", () => select(li, false));
    }
    strip.addEventListener("keydown", (e) => {
      const i = items.indexOf(document.activeElement);
      if (i < 0) return;
      const next = {
        ArrowRight: i + 1, ArrowDown: i + 1, ArrowLeft: i - 1, ArrowUp: i - 1,
        Home: 0, End: items.length - 1,
      }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      select(items[Math.max(0, Math.min(items.length - 1, next))], true);
    });
    // Older and Newer move the selection by one attempt: the strip's segments are as wide as
    // the attempts took, so on a phone some are too narrow to tap reliably.
    const step = document.querySelector(".step");
    const buttons = step ? [...step.querySelectorAll("button[data-step]")] : [];
    const current = () => items.findIndex((li) => li.getAttribute("aria-checked") === "true");
    const syncStep = () => {
      const i = current();
      for (const b of buttons) {
        const to = i + Number(b.dataset.step);
        b.disabled = to < 0 || to >= items.length;
      }
    };
    for (const b of buttons) {
      b.addEventListener("click", () => {
        const to = current() + Number(b.dataset.step);
        if (to >= 0 && to < items.length) select(items[to], false);
      });
    }
    strip.addEventListener("click", syncStep);
    strip.addEventListener("keydown", syncStep);
    for (const b of buttons) {
      b.addEventListener("click", () => {
        syncStep();
        // At either end the pressed button turns off: keep focus on the one still usable.
        if (b.disabled) buttons.find((other) => other !== b)?.focus();
      });
    }
    if (step) step.hidden = false;

    select(items.find((li) => li.dataset.sel) || items[items.length - 1], false);
    syncStep();

    // Some attempts have a reason under them and some don't. Reserve the tallest one's height
    // so the page below stays put. Measured in a hidden copy: the readout is a live region.
    const reserve = () => {
      const probe = readout.cloneNode(false);
      probe.removeAttribute("id");
      probe.removeAttribute("aria-live");
      probe.setAttribute("aria-hidden", "true");
      probe.style.cssText = `position:absolute;visibility:hidden;min-height:0;width:${readout.getBoundingClientRect().width}px`;
      readout.after(probe);
      let tallest = 0;
      for (const li of items) {
        probe.innerHTML = describe(li);
        tallest = Math.max(tallest, probe.getBoundingClientRect().height);
      }
      probe.remove();
      readout.style.minHeight = `${Math.ceil(tallest)}px`;
    };
    reserve();
    document.fonts?.ready.then(reserve);
    window.addEventListener("resize", reserve);
  }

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
