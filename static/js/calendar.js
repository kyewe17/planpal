/**
 * PlanPal front-end helpers.
 *
 * Everything here is progressive enhancement: the availability calendar is a
 * normal HTML form, so toggling still works without JavaScript. With JS we
 * intercept clicks, paint optimistically and autosave in debounced batches.
 */
(function () {
  "use strict";

  const CSRF =
    document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  const TOAST_KINDS = new Set(["success", "error", "info"]);

  /* ------------------------------------------------------------------ */
  /* Toasts                                                              */
  /* ------------------------------------------------------------------ */
  function dismissLater(element, delay) {
    window.setTimeout(() => {
      element.classList.add("opacity-0", "transition", "duration-300");
      window.setTimeout(() => element.remove(), 350);
    }, delay);
  }

  function showToast(message, kind = "info") {
    const stack = document.getElementById("toast-stack");
    if (!stack || !message) return;
    const toast = document.createElement("div");
    toast.className = `toast toast-${TOAST_KINDS.has(kind) ? kind : "info"} pointer-events-auto w-full`;
    toast.setAttribute("role", kind === "error" ? "alert" : "status");
    toast.textContent = message;
    stack.appendChild(toast);
    dismissLater(toast, 4200);
  }

  // Auto-dismiss the server-rendered flash messages.
  document.querySelectorAll("[data-toast]").forEach((toast) => dismissLater(toast, 5200));

  /* ------------------------------------------------------------------ */
  /* Confirm-before-submit forms                                         */
  /* ------------------------------------------------------------------ */
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm || "Are you sure?")) {
        event.preventDefault();
      }
    });
  });

  /* ------------------------------------------------------------------ */
  /* Copy buttons (share link + join code)                               */
  /* ------------------------------------------------------------------ */
  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (error) {
      // Clipboard API needs HTTPS/localhost; fall back to a hidden textarea.
      const helper = document.createElement("textarea");
      helper.value = text;
      helper.setAttribute("readonly", "");
      helper.style.position = "fixed";
      helper.style.opacity = "0";
      document.body.appendChild(helper);
      helper.select();
      let copied = false;
      try {
        copied = document.execCommand("copy");
      } catch (err) {
        copied = false;
      }
      helper.remove();
      return copied;
    }
  }

  document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
      const copied = await copyText(button.dataset.copy || "");
      button.textContent = copied ? "Copied!" : "Press Ctrl+C";
      window.setTimeout(() => {
        button.textContent = button.dataset.copyLabel || "Copy";
      }, 1600);
      if (copied) showToast("Copied to clipboard.", "success");
    });
  });

  /* ------------------------------------------------------------------ */
  /* Month pager (availability calendar + heatmap)                       */
  /* ------------------------------------------------------------------ */
  function initMonthPager(root) {
    const sections = Array.from(root.querySelectorAll("[data-month]"));
    if (sections.length <= 1) return;

    const toolbar = root.querySelector("[data-cal-toolbar]");
    const title = root.querySelector("[data-cal-title]");
    const prev = root.querySelector("[data-cal-prev]");
    const next = root.querySelector("[data-cal-next]");
    let index = 0;

    const render = () => {
      sections.forEach((section, position) => {
        section.hidden = position !== index;
      });
      const label = sections[index].querySelector("[data-month-label]");
      if (title) title.textContent = label ? label.textContent.trim() : "";
      if (prev) prev.disabled = index === 0;
      if (next) next.disabled = index === sections.length - 1;
    };

    if (toolbar) toolbar.classList.remove("hidden");
    prev?.addEventListener("click", () => {
      if (index > 0) {
        index -= 1;
        render();
      }
    });
    next?.addEventListener("click", () => {
      if (index < sections.length - 1) {
        index += 1;
        render();
      }
    });
    render();
  }

  /* ------------------------------------------------------------------ */
  /* Availability toggling + autosave                                    */
  /* ------------------------------------------------------------------ */
  function initAvailability(root) {
    const endpoint = root.dataset.endpoint;
    const buttons = Array.from(root.querySelectorAll("[data-toggle]"));
    if (!endpoint || !buttons.length) return;

    const status = document.querySelector("[data-save-status]");
    const pending = new Map();
    const CYCLE = { "": "yes", yes: "maybe", maybe: "" };
    const ICONS = { yes: "\u2713", maybe: "~", "": "+" };

    let timer = null;
    let saving = false;
    let retries = 0;

    const setStatus = (text, tone = "") => {
      if (!status) return;
      status.textContent = text;
      status.dataset.tone = tone;
    };

    const paint = (button, state) => {
      button.classList.remove("state-yes", "state-maybe", "state-none");
      button.classList.add(state ? `state-${state}` : "state-none");
      button.dataset.state = state;
      button.setAttribute("aria-pressed", state ? "true" : "false");
      const icon = button.querySelector(".cal-slot-icon");
      if (icon) icon.textContent = ICONS[state] ?? "+";
      const label = button.getAttribute("aria-label") || "";
      button.setAttribute(
        "aria-label",
        label.replace(/:\s*(yes|maybe|unavailable)/i, `: ${state || "unavailable"}`)
      );
    };

    const paintCounts = (summary) => {
      if (!summary) return;
      const yes = document.querySelector("[data-my-yes]");
      const maybe = document.querySelector("[data-my-maybe]");
      if (yes && typeof summary.yes === "number") yes.textContent = summary.yes;
      if (maybe && typeof summary.maybe === "number") maybe.textContent = summary.maybe;
    };

    const flush = async () => {
      if (saving || pending.size === 0) return;

      const batch = Array.from(pending, ([key, state]) => {
        const [date, slot] = key.split("|");
        return { date, slot, state };
      });
      const snapshot = new Map(pending);
      pending.clear();
      saving = true;
      setStatus("Saving\u2026", "saving");

      try {
        const response = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF },
          body: JSON.stringify({ changes: batch }),
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok || payload.ok === false) {
          throw new Error(payload.error || `Save failed (HTTP ${response.status})`);
        }
        retries = 0;
        setStatus("All changes saved", "saved");
        paintCounts(payload.summary);
        (payload.errors || []).forEach((message) => showToast(message, "error"));
      } catch (error) {
        // Restore unsaved changes and retry a couple of times, then give up.
        snapshot.forEach((state, key) => {
          if (!pending.has(key)) pending.set(key, state);
        });
        retries += 1;
        if (retries <= 2) {
          setStatus("Couldn't save - retrying\u2026", "error");
          window.setTimeout(() => {
            saving = false;
            flush();
          }, 2000 * retries);
        } else {
          setStatus("Not saved - check your connection", "error");
          showToast(error.message || "Couldn't save your availability.", "error");
          retries = 0;
        }
        return;
      } finally {
        saving = false;
      }
    };

    buttons.forEach((button) => {
      button.addEventListener("click", (event) => {
        event.preventDefault();
        const key = `${button.dataset.date}|${button.dataset.slot}`;
        const nextState = CYCLE[button.dataset.state || ""] ?? "yes";
        paint(button, nextState);
        pending.set(key, nextState || "no");
        setStatus("Saving\u2026", "saving");
        window.clearTimeout(timer);
        timer = window.setTimeout(flush, 550);
      });
    });

    window.addEventListener("beforeunload", (event) => {
      if (pending.size > 0) {
        flush();
        event.preventDefault();
        event.returnValue = "";
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* Heatmap detail panel                                                */
  /* ------------------------------------------------------------------ */
  function initHeatmap(root) {
    const panel = document.querySelector("[data-heat-panel]");
    if (!panel) return;

    const title = panel.querySelector("[data-heat-title]");
    const subtitle = panel.querySelector("[data-heat-subtitle]");
    const yesOut = panel.querySelector("[data-heat-yes]");
    const maybeOut = panel.querySelector("[data-heat-maybe]");
    const close = panel.querySelector("[data-heat-close]");

    root.querySelectorAll("[data-heat]").forEach((button) => {
      button.addEventListener("click", () => {
        title.textContent = `${button.dataset.dayLabel} \u00b7 ${button.dataset.slot}`;
        subtitle.textContent = `${button.dataset.yesCount} of ${button.dataset.total} available, ${button.dataset.maybeCount} maybe`;
        yesOut.textContent = button.dataset.yes || "Nobody yet";
        maybeOut.textContent = button.dataset.maybe || "Nobody yet";
        panel.classList.remove("hidden");
        panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
    });

    close?.addEventListener("click", () => panel.classList.add("hidden"));
  }

  /* ------------------------------------------------------------------ */
  /* Date-range presets on the create/edit form                          */
  /* ------------------------------------------------------------------ */
  function initRangePresets() {
    const start = document.getElementById("start_date");
    const end = document.getElementById("end_date");
    if (!start || !end) return;

    // Local ISO string (toISOString would shift the date across time zones).
    const iso = (value) =>
      `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(
        value.getDate()
      ).padStart(2, "0")}`;

    document.querySelectorAll("[data-range-preset]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const today = new Date();
        today.setHours(12, 0, 0, 0);
        const from = new Date(today);
        let to = new Date(today);

        switch (chip.dataset.rangePreset) {
          case "weekend": {
            const untilFriday = (5 - today.getDay() + 7) % 7;
            from.setDate(from.getDate() + untilFriday);
            to = new Date(from);
            to.setDate(to.getDate() + 2); // Friday through Sunday
            break;
          }
          case "month":
            to.setDate(to.getDate() + 29);
            break;
          case "two-weeks":
          default:
            to.setDate(to.getDate() + 13);
        }

        start.value = iso(from);
        end.value = iso(to);
      });
    });
  }

  /* ------------------------------------------------------------------ */
  /* Boot                                                                */
  /* ------------------------------------------------------------------ */
  document.querySelectorAll("[data-calendar]").forEach((root) => {
    initMonthPager(root);
    if (root.querySelector("[data-toggle]")) initAvailability(root);
    if (root.hasAttribute("data-heatmap")) initHeatmap(root);
  });

  initRangePresets();
})();

