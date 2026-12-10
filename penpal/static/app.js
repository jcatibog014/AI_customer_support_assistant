// Extras only: every page works without this file.

// The Appearance choice on the Settings page. theme.js applies it on every page.
function setUpTheme() {
  const section = document.querySelector("[data-theme-settings]");
  if (!section) return;
  const root = document.documentElement;
  section.hidden = false;
  section.querySelectorAll('input[name="theme"]').forEach((choice) => {
    choice.checked = choice.value === (root.dataset.theme || "system");
    choice.addEventListener("change", () => {
      try {
        if (choice.value === "system") {
          delete root.dataset.theme;
          localStorage.removeItem("pen-pal-theme");
        } else {
          root.dataset.theme = choice.value;
          localStorage.setItem("pen-pal-theme", choice.value);
        }
      } catch (error) {
        // Storage can be blocked. The theme still changes for this page.
      }
    });
  });
}

// The ☰ button on phones.
function setUpMenu() {
  const button = document.querySelector("[data-menu-button]");
  const menu = document.getElementById(button && button.getAttribute("aria-controls"));
  if (!button || !menu) return;
  button.hidden = false;
  const setOpen = (open) => {
    button.setAttribute("aria-expanded", open);
    menu.classList.toggle("is-open", open);
  };
  button.addEventListener("click", () => setOpen(button.getAttribute("aria-expanded") !== "true"));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") setOpen(false);
  });
}

// <details> menus (the account menu) close on an outside click or Escape.
function setUpPopovers() {
  const menus = () => document.querySelectorAll("details[data-popover][open]");
  document.addEventListener("click", (event) => {
    menus().forEach((menu) => {
      if (!menu.contains(event.target)) menu.open = false;
    });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    menus().forEach((menu) => {
      menu.open = false;
      menu.querySelector("summary").focus();
    });
  });
}

// "Are you sure?" in the app's own look (the browser's confirm box can't be styled).
// Answers true or false. Its main button says what the action does ("Delete meeting", "Run again").
let confirmDialog = null;
function ask(question, action, style) {
  const danger = style === "button-danger";
  if (typeof HTMLDialogElement !== "function") return Promise.resolve(confirm(question));
  if (!confirmDialog) {
    confirmDialog = document.createElement("dialog");
    confirmDialog.className = "confirm-dialog";
    confirmDialog.innerHTML =
      '<form method="dialog"><p class="confirm-question" id="confirm-question"></p>' +
      '<div class="form-actions"><button class="button button-quiet" value="cancel">Cancel</button>' +
      '<button class="button" value="ok" data-confirm-ok></button></div></form>';
    confirmDialog.setAttribute("aria-labelledby", "confirm-question");
    // A click on the dimmed page around it is a Cancel.
    confirmDialog.addEventListener("click", (event) => {
      if (event.target === confirmDialog) confirmDialog.close("cancel");
    });
    document.body.append(confirmDialog);
  }
  const ok = confirmDialog.querySelector("[data-confirm-ok]");
  confirmDialog.querySelector(".confirm-question").textContent = question;
  ok.textContent = action || "OK";
  ok.className = style ? `button ${style}` : "button";
  confirmDialog.classList.toggle("is-danger", danger);
  confirmDialog.returnValue = "";
  confirmDialog.showModal();
  // Deleting: Cancel has the focus, so Enter is the safe choice. Otherwise the action has it.
  (danger ? confirmDialog.querySelector('[value="cancel"]') : ok).focus();
  return new Promise((resolve) => {
    confirmDialog.addEventListener("close", () => resolve(confirmDialog.returnValue === "ok"), { once: true });
  });
}

// The words and colour of the button that was pressed, for the dialog's own button:
// red for a delete; otherwise the usual main button.
function actionOf(button) {
  const styles = ["button-danger"];
  return {
    action: button ? button.textContent.replace(/\s+/g, " ").trim() : "",
    style: (button && styles.find((style) => button.classList.contains(style))) || "",
  };
}

function setUpConfirm() {
  const approved = new WeakSet();
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", async (event) => {
      if (approved.has(form)) return approved.delete(form);
      event.preventDefault();
      const submitter = event.submitter || form.querySelector('[type="submit"]');
      const { action, style } = actionOf(submitter);
      if (await ask(form.dataset.confirm, action, style)) {
        approved.add(form);
        form.requestSubmit(submitter && submitter.form === form ? submitter : undefined);
      }
    });
  });
  // One button of a form that needs asking first (Delete, beside Save).
  document.querySelectorAll("button[data-confirm-button]").forEach((button) => {
    button.addEventListener("click", async (event) => {
      if (approved.has(button)) return approved.delete(button);
      event.preventDefault();
      const { action, style } = actionOf(button);
      if (await ask(button.dataset.confirmButton, action, style)) {
        approved.add(button);
        button.click();
      }
    });
  });
}

// A select that saves itself (a role, a filter): no Save button needed.
function setUpAutoSubmit() {
  document.querySelectorAll("[data-auto-submit]").forEach((control) => {
    const button = control.form.querySelector("[data-auto-submit-button]");
    if (button) button.hidden = true;
    control.addEventListener("change", () => control.form.requestSubmit());
  });
}

// The Copy button beside a link or a box of text. It says "Copied" for a moment.
function setUpCopy() {
  document.querySelectorAll("[data-copy]").forEach((button) => {
    const field = document.getElementById(button.dataset.copy);
    const original = button.innerHTML;
    button.hidden = false;
    button.addEventListener("click", async () => {
      field.select();
      try {
        await navigator.clipboard.writeText(field.value);
      } catch (error) {
        document.execCommand("copy");
      }
      button.textContent = "Copied";
      setTimeout(() => (button.innerHTML = original), 1500);
    });
  });
}

// The print page's button (Print or save as PDF).
function setUpPrint() {
  const button = document.querySelector("[data-print]");
  if (!button) return;
  button.hidden = false;
  button.addEventListener("click", () => window.print());
}

function setUpToasts() {
  const leave = (toast) => {
    toast.classList.add("is-leaving");
    setTimeout(() => toast.remove(), 400);
  };
  document.querySelectorAll(".toast").forEach((toast) => {
    const close = toast.querySelector("[data-toast-close]");
    close.hidden = false;
    close.addEventListener("click", () => leave(toast));
    if (!toast.hasAttribute("data-toast-fade")) return;
    const wait = Number(toast.dataset.toastWait) || 6000;
    let timer = setTimeout(() => leave(toast), wait);
    const hold = () => clearTimeout(timer);
    const resume = () => {
      if (toast.matches(":hover") || toast.contains(document.activeElement)) return;
      clearTimeout(timer);
      timer = setTimeout(() => leave(toast), 4000);
    };
    toast.addEventListener("mouseenter", hold);
    toast.addEventListener("focusin", hold);
    toast.addEventListener("mouseleave", resume);
    toast.addEventListener("focusout", () => setTimeout(resume));
  });
}

// A Save button sleeps (grey) until something in its form changes.
function setUpWatchChanges() {
  document.querySelectorAll("button[data-watch-changes]").forEach((button) => {
    const form = button.form;
    if (!form) return;
    button.classList.add("is-idle");
    const wake = () => button.classList.remove("is-idle");
    form.addEventListener("input", wake);
    form.addEventListener("change", wake);
  });
}

// While background work runs (indexing), ask the server how it is going every 2 seconds; reload when it is done.
// (Without JavaScript the page says to reload it.)
function setUpStatusWatch() {
  const box = document.querySelector("[data-status-url]");
  if (!box) return;
  const words = box.querySelector("[data-status-words]");
  let misses = 0;
  const check = async () => {
    try {
      const response = await fetch(box.dataset.statusUrl, { headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error(String(response.status));
      const state = await response.json();
      misses = 0;
      if (state.finished) return window.location.reload();
      if (words && state.words) words.textContent = state.words;
      const bar = box.querySelector("progress");
      if (bar && state.total) {
        bar.max = state.total;
        bar.value = state.done;
      }
    } catch (error) {
      misses += 1; // a lost connection: keep asking, a little slower
    }
    setTimeout(check, misses ? 5000 : 2000);
  };
  setTimeout(check, 2000);
}

// The upload box: it shows the chosen files' names, and takes files dropped on it.
function setUpDropBox() {
  document.querySelectorAll("[data-drop-box]").forEach((box) => {
    const input = box.querySelector('input[type="file"]');
    const chosen = box.querySelector("[data-drop-chosen]");
    const show = () => {
      const names = Array.from(input.files).map((file) => file.name);
      chosen.textContent = names.join(", ");
      chosen.hidden = names.length === 0;
    };
    input.addEventListener("change", show);
    ["dragenter", "dragover"].forEach((type) => box.addEventListener(type, (event) => {
      event.preventDefault();
      box.classList.add("is-over");
    }));
    ["dragleave", "drop"].forEach((type) => box.addEventListener(type, () => box.classList.remove("is-over")));
    box.addEventListener("drop", (event) => {
      event.preventDefault();
      if (event.dataTransfer && event.dataTransfer.files.length) {
        input.files = event.dataTransfer.files;
        show();
      }
    });
  });
}

// A form marked data-js-flag tells the server JavaScript is on (js=1): the New chat form then
// doesn't wait for the answer, because the chat page streams it.
function setUpJsFlag() {
  document.querySelectorAll("form[data-js-flag]").forEach((form) => {
    const flag = document.createElement("input");
    Object.assign(flag, { type: "hidden", name: "js", value: "1" });
    form.append(flag);
  });
}

// Ctrl+Enter (or Cmd+Enter) in a question box sends it.
function setUpSubmitKeys() {
  document.querySelectorAll("textarea[data-submit-keys]").forEach((box) => {
    box.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        box.form.requestSubmit();
      }
    });
  });
}

// An answer being written: open its stream (server-sent events) and show the words as they
// come. At "done" the server sends the finished card (citations, sources), which replaces it.
function streamAnswer(card, onEnd) {
  const status = card.querySelector("[data-answer-status]");
  const query = card.querySelector("[data-answer-query]");
  const live = card.querySelector("[data-answer-live]");
  const source = new EventSource(card.dataset.streamUrl);
  card.removeAttribute("data-stream-url");
  let finished = false;
  const words = (event) => JSON.parse(event.data).words;
  source.addEventListener("status", (event) => { status.textContent = words(event); });
  source.addEventListener("query", (event) => {
    query.textContent = `Searching for: ${words(event)}`;
    query.hidden = false;
  });
  source.addEventListener("text", (event) => {
    status.textContent = "Writing the answer";
    live.textContent += words(event);
  });
  source.addEventListener("done", (event) => {
    finished = true;
    source.close();
    const box = document.createElement("div");
    box.innerHTML = JSON.parse(event.data).html;
    const done = box.firstElementChild;
    card.replaceWith(done);
    setUpFeedback(done);
    onEnd();
  });
  source.addEventListener("error", () => {
    if (finished) return;
    source.close();
    window.location.reload(); // the page shows how far the answer got
  });
}

function setUpChat() {
  const turns = document.querySelector("[data-turns]");
  const form = document.querySelector("form[data-ask-form]");
  const button = form && form.querySelector("[data-ask-button]");
  const problem = form && form.querySelector("[data-ask-problem]");
  const ready = () => { if (button) button.disabled = false; };
  document.querySelectorAll("article[data-stream-url]").forEach((card) => streamAnswer(card, ready));
  document.querySelectorAll("[data-feedback]").forEach((feedbackForm) => setUpFeedback(feedbackForm.closest("article")));
  if (!form || !turns) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    data.append("js", "1");
    button.disabled = true;
    problem.hidden = true;
    try {
      const response = await fetch(form.action, { method: "POST", body: data, headers: { Accept: "application/json" } });
      const answer = await response.json();
      if (!response.ok) throw new Error(answer.problem || "The question couldn't be sent. Please try again.");
      turns.insertAdjacentHTML("beforeend", answer.html);
      form.querySelector("textarea").value = "";
      const card = turns.lastElementChild.querySelector("article");
      card.dataset.streamUrl = answer.stream;
      card.scrollIntoView({ behavior: "smooth", block: "start" });
      streamAnswer(card, ready);
    } catch (error) {
      problem.textContent = error.message;
      problem.hidden = false;
      button.disabled = false;
    }
  });
}

// The thumbs under an answer: pressed without reloading the page.
function setUpFeedback(card) {
  const form = card && card.querySelector("form[data-feedback]");
  if (!form || form.dataset.ready) return;
  form.dataset.ready = "1";
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    data.append("value", event.submitter.value);
    data.append("js", "1");
    const response = await fetch(form.action, { method: "POST", body: data, headers: { Accept: "application/json" } });
    if (!response.ok) return;
    const { feedback } = await response.json();
    form.querySelector('[value="up"]').setAttribute("aria-pressed", String(feedback === 1));
    form.querySelector('[value="down"]').setAttribute("aria-pressed", String(feedback === -1));
  });
}

// Startup: every part looks for its own elements and does nothing if they aren't on the page.
const setUps = [setUpToasts, setUpWatchChanges, setUpTheme, setUpMenu, setUpPopovers, setUpConfirm,
  setUpAutoSubmit, setUpCopy, setUpStatusWatch, setUpPrint, setUpDropBox, setUpJsFlag, setUpSubmitKeys, setUpChat];
document.addEventListener("DOMContentLoaded", () => setUps.forEach((setUp) => setUp()));
