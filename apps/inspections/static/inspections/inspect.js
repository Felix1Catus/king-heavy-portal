/*
 * The return inspection pages. Without this file they still work: photos then go up with the form.
 * With it, each photo is made smaller and sent as soon as it is picked, and what is typed is saved,
 * so that a weak signal or a phone closing the page loses nothing.
 */
"use strict";
(() => {
  const copy = document.querySelector("[data-copy]");
  if (copy) {
    copy.addEventListener("click", async () => {
      const box = document.getElementById(copy.dataset.copy);
      try {
        await navigator.clipboard.writeText(box.value);
        copy.textContent = "Copied";
      } catch {
        box.select();
        copy.textContent = "Press and hold the text to copy it";
      }
    });
  }

  const form = document.getElementById("check");
  if (!form) return;
  const submit = form.querySelector("[data-submit]");
  const token = form.querySelector("[name=csrfmiddlewaretoken]").value;
  const LONG_SIDE = 2000;
  let sending = 0;

  async function smaller(file) {
    try {
      const picture = await createImageBitmap(file, { imageOrientation: "from-image" });
      const scale = Math.min(1, LONG_SIDE / Math.max(picture.width, picture.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(picture.width * scale);
      canvas.height = Math.round(picture.height * scale);
      canvas.getContext("2d").drawImage(picture, 0, 0, canvas.width, canvas.height);
      picture.close();
      const blob = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.85));
      return blob || file;
    } catch {
      return file; // the server resizes what the phone could not
    }
  }

  async function post(data) {
    data.set("csrfmiddlewaretoken", token);
    let response;
    try {
      response = await fetch(form.dataset.photos, { method: "POST", body: data });
    } catch {
      throw new Error("No signal. Try again.");
    }
    if (response.redirected) throw new Error("You were signed out. Reload the page and sign in.");
    if (response.status === 400) throw new Error(await response.text());
    if (!response.ok) throw new Error("That did not work. Reload the page and try again.");
    return response.text();
  }

  // The server answers with the slot as it now looks: swap it in.
  function swap(slot, html) {
    const box = document.createElement("template");
    box.innerHTML = html.trim();
    const fresh = box.content.firstElementChild;
    slot.replaceWith(fresh);
    return fresh;
  }

  function failed(slot, message, again) {
    const status = slot.querySelector(".status");
    status.classList.add("failed");
    status.textContent = message;
    if (!again) return;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "Try again";
    button.addEventListener("click", again);
    status.append(button);
  }

  function busy(change) {
    sending += change;
    submit.disabled = sending > 0;
    submit.textContent = sending > 0 ? "Sending photos…" : "Submit inspection";
  }

  async function upload(slot, files) {
    const status = slot.querySelector(".status");
    status.classList.remove("failed");
    status.textContent = "Sending…";
    const left = [...files];
    let html = "";
    busy(1);
    try {
      while (left.length) {
        const data = new FormData();
        data.set("key", slot.dataset.key);
        data.set("image", await smaller(left[0]), "photo.jpg");
        html = await post(data);
        left.shift();
      }
      swap(slot, html);
    } catch (error) {
      const shown = html ? swap(slot, html) : slot;
      failed(shown, error.message, () => upload(shown, left));
    } finally {
      busy(-1);
    }
  }

  let timer;
  let unsaved = false; // so that a page left open and unchanged never writes over newer answers
  async function save() {
    clearTimeout(timer);
    const data = new FormData(form);
    for (const name of [...data.keys()]) if (name.startsWith("photo-")) data.delete(name);
    unsaved = false;
    try {
      const response = await fetch(form.dataset.save, { method: "POST", body: data, keepalive: true });
      if (!response.ok) unsaved = true;
    } catch {
      unsaved = true; // offline: the next change saves it all
    }
  }
  function saveSoon() {
    unsaved = true;
    clearTimeout(timer);
    timer = setTimeout(save, 700);
  }

  function send(input) {
    if (!input.files.length) return;
    const files = [...input.files];
    input.value = ""; // sent now, so not again with the form
    upload(input.closest(".slot"), files);
  }
  form.addEventListener("change", (event) => {
    if (event.target.type === "file") send(event.target);
    else saveSoon();
  });
  // A photo picked before this file had loaded.
  form.querySelectorAll("input[type=file]").forEach(send);
  form.addEventListener("input", (event) => {
    if (event.target.type === "file") return;
    // The answer is being given: stop saying that it is missing.
    event.target.closest(".field")?.querySelectorAll(".error").forEach((error) => error.remove());
    saveSoon();
  });
  // Opening the camera may close the page: save before it goes.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden" && unsaved) save();
  });

  form.addEventListener("submit", async (event) => {
    clearTimeout(timer);
    const button = event.submitter;
    if (!button || button.name !== "delete_photo") {
      if (sending > 0) event.preventDefault();
      return;
    }
    event.preventDefault();
    const slot = button.closest(".slot");
    const data = new FormData();
    data.set("delete", button.value);
    button.disabled = true;
    try {
      swap(slot, await post(data));
    } catch (error) {
      button.disabled = false;
      failed(slot, error.message);
    }
  });
})();
