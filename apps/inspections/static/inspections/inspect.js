/*
 * The return inspection pages. Without this file they still work: photos then go up with the form,
 * a few at a time. With it, each photo is made smaller and sent as soon as it is picked, what is
 * typed is saved as it goes, and the page is not left while something is still to be sent, so that
 * a weak signal loses nothing without saying so.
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
  const problem = document.getElementById("problem");
  const saved = document.getElementById("saved");
  const LONG_SIDE = 2000;
  const PATIENCE = 120000; // milliseconds: a slow upload is not a dead one

  class Failed extends Error {
    constructor(kind, message) {
      super(message);
      this.kind = kind; // "refused": sending it again would not help
    }
  }

  // From the cookie: signing in again in another tab makes a new token.
  function token() {
    const field = form.querySelector("[name=csrfmiddlewaretoken]");
    const found = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (found) field.value = found[1];
    return field.value;
  }

  async function send(url, data, patience, options) {
    data.set("csrfmiddlewaretoken", token());
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), patience);
    try {
      const response = await fetch(url, { method: "POST", body: data, signal: stop.signal, ...options });
      if (response.redirected || response.status === 403) {
        throw new Failed("signed-out", "You are signed out.");
      }
      if (response.status === 400) throw new Failed("refused", await response.text());
      if (response.status === 413) throw new Failed("refused", "That photo is too large to send.");
      if (response.status === 404 || response.status === 409) {
        throw new Failed("closed", "This inspection can no longer be changed. Reload the page.");
      }
      if (!response.ok) throw new Failed("server", "The server did not take it.");
      return await response.text();
    } catch (error) {
      if (error instanceof Failed) throw error;
      throw new Failed("offline", "No signal.");
    } finally {
      clearTimeout(timer);
    }
  }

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

  // Photos: one queue for each slot, so that what is done to a slot happens in order.
  const queues = new Map();
  const slotOf = (key) => form.querySelector(`.slot[data-key="${key}"]`);
  function queueOf(key) {
    if (!queues.has(key)) {
      queues.set(key, { jobs: [], current: null, failed: null, refused: [], warned: false });
    }
    return queues.get(key);
  }
  const unsent = () => [...queues].filter(([, queue]) => queue.jobs.length);
  const turnedDown = () => [...queues].filter(([, queue]) => queue.refused.length && !queue.warned);

  // One picture on the air at a time: on a weak signal, many together all run out of patience.
  let air = Promise.resolve();
  function inTurn(work) {
    const done = air.then(work);
    air = done.catch(() => {});
    return done;
  }
  const named = (list) => list.map(([key]) => slotOf(key).dataset.name).join(", ");

  function line(text, bad) {
    const item = document.createElement("p");
    item.textContent = text;
    if (bad) item.className = "bad";
    return item;
  }

  function choice(text, chosen) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.addEventListener("click", chosen);
    return button;
  }

  function signIn() {
    const link = document.createElement("a");
    link.href = form.dataset.login;
    link.target = "_blank";
    link.textContent = "Sign in again (opens a new tab), then come back.";
    return link;
  }

  function settle() {
    if (!unsent().length && !turnedDown().length) problem.hidden = true;
  }

  function show(key) {
    const queue = queueOf(key);
    const photos = queue.jobs.filter((job) => job.file).length;
    const lines = queue.refused.map((text) => line(text, true));
    if (queue.refused.length) {
      lines.push(
        choice("OK", () => {
          queue.refused = [];
          show(key);
          settle();
        }),
      );
    }
    if (queue.failed) {
      const what = photos ? `${photos} photo${photos > 1 ? "s" : ""} not sent.` : "Not removed.";
      lines.push(line(`${queue.failed.message} ${what}`, true));
      if (queue.failed.kind === "signed-out") lines.push(signIn());
      lines.push(
        choice("Try again", () => {
          queue.failed = null;
          run(key);
        }),
        choice(photos ? "Discard" : "Cancel", () => {
          queue.jobs = [];
          queue.failed = null;
          show(key);
          settle();
        }),
      );
    } else if (queue.current) {
      const sending = photos > 1 ? `Sending ${photos} photos…` : "Sending…";
      lines.push(line(queue.current.file ? sending : "Removing…"));
    }
    slotOf(key).querySelector(".status").replaceChildren(...lines);
  }

  // The server answers with the slot as it now looks. The file box stays the one it was, so that a
  // picture being chosen while another arrives is not lost.
  function apply(slot, html) {
    const box = document.createElement("template");
    box.innerHTML = html.trim();
    const fresh = box.content.firstElementChild;
    slot.querySelector(".shots")?.remove();
    const shots = fresh.querySelector(".shots");
    if (shots) slot.querySelector(".slot-name").after(shots);
    slot.querySelector(".take span").textContent = fresh.querySelector(".take span").textContent;
    const input = slot.querySelector(".take input");
    input.setAttribute("aria-label", fresh.querySelector(".take input").getAttribute("aria-label"));
    slot.classList.toggle("taken", fresh.classList.contains("taken"));
  }

  async function run(key) {
    const queue = queueOf(key);
    if (queue.current || queue.failed) return;
    while (queue.jobs.length) {
      const job = (queue.current = queue.jobs[0]);
      show(key);
      try {
        const data = new FormData();
        data.set("key", key);
        const slot = slotOf(key);
        if (job.file) {
          apply(
            slot,
            await inTurn(async () => {
              data.set("image", await smaller(job.file), "photo.jpg");
              return send(form.dataset.photos, data, PATIENCE);
            }),
          );
          // A new picture answers the refusal of the one it replaces.
          if (!slot.querySelector(".take input").multiple) queue.refused = [];
        } else {
          data.set("delete", job.photo);
          apply(slot, await send(form.dataset.photos, data, PATIENCE));
          slot.querySelector(".take input").focus({ preventScroll: true }); // "Remove" is gone
        }
        queue.jobs.splice(queue.jobs.indexOf(job), 1);
      } catch (error) {
        slotOf(key)
          .querySelectorAll(".remove")
          .forEach((button) => (button.disabled = false));
        if (error.kind !== "refused") {
          queue.failed = error;
          break;
        }
        queue.jobs.splice(queue.jobs.indexOf(job), 1); // the others can still go
        queue.refused.push(job.name ? `${job.name}: ${error.message}` : error.message);
        queue.warned = false;
      }
    }
    queue.current = null;
    show(key);
    settle();
  }

  function add(key, jobs) {
    const queue = queueOf(key);
    queue.failed = null; // doing something more with the slot also tries what was waiting
    queue.jobs.push(...jobs);
    run(key);
    show(key);
  }

  function pick(input) {
    const files = [...input.files];
    if (!files.length) return;
    input.value = ""; // sent from here, so not again with the form
    const key = input.closest(".slot").dataset.key;
    const queue = queueOf(key);
    // A slot that holds one photo keeps only the newest pick of those still waiting.
    if (!input.multiple) queue.jobs = queue.jobs.filter((job) => job === queue.current || !job.file);
    add(key, files.map((file) => ({ file, name: files.length > 1 ? file.name : "" })));
  }

  // Answers: saved as they are given.
  let timer;
  let unsaved = false; // so that a page left open and unchanged never writes over newer answers
  let notSaved = false; // the last attempt did not reach the server
  let chain = Promise.resolve();
  // Only what was changed here is sent: a page showing older answers cannot put them back.
  const changed = new Set(["returned_at"]); // shown with the time now, kept from the first save

  function say(text, bad) {
    saved.replaceChildren(text);
    saved.classList.toggle("bad", Boolean(bad));
  }

  async function saveNow() {
    clearTimeout(timer);
    const data = new FormData();
    for (const [name, value] of new FormData(form)) {
      if (changed.has(name)) data.append(name, value);
    }
    unsaved = false;
    try {
      const rejected = await send(form.dataset.save, data, 30000, { keepalive: true });
      notSaved = false;
      say(rejected ? `Not saved: ${rejected}` : "Answers saved.", Boolean(rejected));
      return true;
    } catch (error) {
      unsaved = notSaved = true;
      say(`Not saved. ${error.message}`, true);
      if (error.kind === "signed-out") saved.append(" ", signIn());
      return false;
    }
  }
  const save = () => (chain = chain.then(saveNow)); // in order, never two at once

  function saveSoon() {
    unsaved = true;
    clearTimeout(timer);
    timer = setTimeout(save, 700);
  }

  function tell(text) {
    problem.textContent = text;
    problem.hidden = false;
  }

  // The page is left only once everything is on the server.
  let checked = false;
  let leaving = false; // from the tap until the next page, the photos are not to be touched

  function hold(on) {
    leaving = on;
    form.querySelectorAll(".slot input, .slot .remove").forEach((control) => {
      control.disabled = on;
    });
  }

  // Whether leaving now would lose a photo, or record the inspection without one unnoticed.
  function stopped(button) {
    const waiting = unsent();
    if (waiting.length) {
      const failed = waiting.some(([, queue]) => queue.failed);
      tell(
        failed
          ? `Photos not sent: ${named(waiting)}. Tap Try again or Discard there first.`
          : `Still sending: ${named(waiting)}. Wait for it to finish.`,
      );
      save();
      slotOf(waiting[0][0]).scrollIntoView({ block: "center" });
      return true;
    }
    const refused = button.value === "submit" ? turnedDown() : [];
    if (refused.length) {
      tell(`Not accepted: ${named(refused)}. Take it again, or tap Submit once more without it.`);
      refused.forEach(([, queue]) => (queue.warned = true));
      slotOf(refused[0][0]).scrollIntoView({ block: "center" });
      return true;
    }
    return false;
  }

  async function leave(button) {
    if (leaving || stopped(button)) return;
    problem.hidden = true;
    hold(true);
    const ok = await save();
    if (!ok || stopped(button)) {
      hold(false);
      if (!ok) tell("Not sent: your answers could not be saved. Stay on this page and try again.");
      return;
    }
    token();
    checked = true;
    form.requestSubmit(button); // the submit event is handled before this returns
    checked = false;
    setTimeout(() => hold(false), 20000); // the next page never came
  }

  function note(input) {
    changed.add(input.name);
    saveSoon();
  }
  form.addEventListener("change", (event) => {
    if (event.target.type === "file") pick(event.target);
    else note(event.target);
  });
  form.addEventListener("input", (event) => {
    if (event.target.type === "file") return;
    // The answer is being given: stop saying that it is missing.
    event.target.closest(".field")?.querySelectorAll(".error").forEach((error) => error.remove());
    note(event.target);
  });

  form.addEventListener("submit", (event) => {
    const button = event.submitter;
    if (button?.name === "delete_photo") {
      event.preventDefault();
      button.disabled = true;
      add(button.closest(".slot").dataset.key, [{ photo: button.value }]);
    } else if (!checked && button && form.requestSubmit) {
      event.preventDefault();
      leave(button);
    }
  });

  // Opening the camera may close the page: save before it goes.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden" && unsaved) saveNow();
  });
  const atRisk = () => unsent().length > 0 || notSaved;
  let agreed = false;
  window.addEventListener("beforeunload", (event) => {
    if (agreed || !atRisk()) return;
    event.preventDefault();
    event.returnValue = "";
  });
  // Safari on an iPhone does not ask on leaving, so a link on the page asks here.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[href]");
    if (!link || link.target === "_blank" || !atRisk()) return;
    agreed = window.confirm("Not everything has been sent yet. Leave and lose it?");
    if (!agreed) event.preventDefault();
  });
  window.addEventListener("pageshow", (event) => {
    // Back can bring the whole page back as it was, with answers older than the server's.
    if (event.persisted) {
      window.location.reload();
      return;
    }
    agreed = false;
    hold(false);
  });
  window.addEventListener("online", () => {
    if (unsaved) save();
    for (const [key, queue] of queues) {
      if (queue.failed?.kind !== "offline") continue;
      queue.failed = null;
      run(key);
    }
  });

  // A photo picked before this file had loaded.
  form.querySelectorAll("input[type=file]").forEach(pick);
})();
