const settings = document.querySelector("#settings");
const preferences = settings.querySelector("form");
const views = document.querySelectorAll("[data-view]");
const viewKey = "gustator.view";

function switchView(mode) {
  document.body.classList.toggle("list", mode === "list");
  for (const button of views) button.setAttribute("aria-pressed", button.dataset.view === mode);
}

switchView(localStorage.getItem(viewKey) === "list" ? "list" : "grid");
for (const button of views) {
  button.addEventListener("click", () => {
    localStorage.setItem(viewKey, button.dataset.view);
    switchView(button.dataset.view);
  });
}

function openSettings() {
  settings.showModal();
  if (document.body.dataset.connected === "no") preferences.elements.key.focus();
}

document.addEventListener("click", event => {
  if (event.target.closest("[data-open]")) openSettings();
  if (event.target.closest("[data-close]") || event.target === settings) settings.close();
});

preferences.addEventListener("input", () => {
  const { target, maximum } = preferences.elements;
  target.setCustomValidity(+target.value > +maximum.value ? "Target must fit the maximum." : "");
});

// Save without navigating away from a pasted source or an attached file.
preferences.addEventListener("submit", async event => {
  event.preventDefault();
  const data = new FormData(preferences, event.submitter);
  const response = await fetch("/settings", { method: "POST", body: data });
  if (!response.redirected) {
    window.alert("Check the word limits and API key format.");
    return;
  }
  const page = new DOMParser().parseFromString(await response.text(), "text/html");
  document.body.dataset.connected = page.body.dataset.connected;
  document.querySelector(".connection").replaceWith(page.querySelector(".connection"));
  document.querySelector(".words")?.replaceWith(page.querySelector(".words"));
  preferences.innerHTML = page.querySelector("#preferences").innerHTML;
  settings.close();
});

function setupComposer(form) {
  const { url, text, file, post } = form.elements;
  const paste = form.querySelector(".paste");
  const box = form.querySelector(".source-text");
  const attachment = form.querySelector(".attachment");
  const note = form.querySelector(".validation");
  const comparison = form.querySelector(".post");
  const fileButton = form.querySelector(".upload");
  function showComparison() {
    comparison.hidden = !/^https?:\/\/(?:www\.|mobile\.)?(x|twitter)\.com\//i.test(url.value);
    post.disabled = comparison.hidden;
  }
  function showText(visible) {
    box.hidden = !visible;
    paste.setAttribute("aria-expanded", visible);
    text.disabled = !visible;
    if (visible) text.focus();
  }
  url.addEventListener("input", showComparison);
  showComparison();
  showText(false);
  paste.addEventListener("click", () => {
    if (file.value) attachment.click();
    showText(box.hidden);
  });
  fileButton.addEventListener("click", () => file.click());
  file.addEventListener("change", () => {
    if (!file.files.length) return;
    showText(false);
    attachment.hidden = false;
    attachment.querySelector("span").textContent = file.files[0].name;
  });
  attachment.addEventListener("click", () => {
    file.value = "";
    attachment.hidden = true;
  });
  form.addEventListener("submit", event => {
    note.hidden = true;
    if (!url.value && (text.disabled || !text.value.trim()) && !file.value) {
      event.preventDefault();
      note.textContent = "Paste a link or text, or select a file to continue.";
      note.hidden = false;
    } else if (document.body.dataset.connected === "no") {
      event.preventDefault();
      openSettings();
    } else {
      form.querySelector(".primary").disabled = true;
    }
  });
}

document.addEventListener("submit", event => {
  const message = event.target.dataset.confirm;
  if (message && !window.confirm(message)) event.preventDefault();
});
document.querySelector(".status-form select")?.addEventListener("change", event => event.target.form.requestSubmit());
document.querySelectorAll(".composer").forEach(setupComposer);
document.addEventListener("htmx:afterSwap", event => {
  if (event.detail.target.id === "result") document.querySelectorAll(".composer").forEach(setupComposer);
});
window.addEventListener("pageshow", () => {
  document.querySelectorAll(".composer .primary").forEach(button => button.disabled = false);
});
