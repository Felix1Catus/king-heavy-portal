// The chat frame: keeps the token across reloads, moves focus, shows failures and tells the
// website. htmx does the requests (chat.md sections 5 and 6).
(function () {
  "use strict";
  var TOKEN = "khe-chat-token";
  var SENT = "khe-chat-lead";

  // The editor's test chat keeps nothing, so it cannot pick up or disturb a real chat.
  var test = document.body.hasAttribute("data-test");

  // Storage may be blocked: the chat still works, a reload starts again.
  var store = test ? { get: function () { return null; }, set: function () {}, del: function () {} } : {
    get: function (key) { try { return sessionStorage.getItem(key); } catch (e) { return null; } },
    set: function (key, value) { try { sessionStorage.setItem(key, value); } catch (e) {} },
    del: function (key) { try { sessionStorage.removeItem(key); } catch (e) {} },
  };

  function tell(message) {
    var host = document.body.dataset.host;
    if (host && window.parent !== window) window.parent.postMessage(message, host);
  }

  var log = document.getElementById("log");
  var bar = document.getElementById("bar");
  var shown = document.getElementById("screen");
  var lastButton = null;

  // A screen has arrived: keep its token, report a lead, and bring the question into view.
  function arrived() {
    var screen = document.getElementById("screen");
    var reset = document.querySelector("#notice [data-reset]");
    if (reset && window.turnstile) {
      reset.removeAttribute("data-reset");
      window.turnstile.reset();
    }
    if (!screen || screen === shown) return;
    shown = screen;
    where();
    document.body.classList.remove("resuming");
    if (screen.hasAttribute("data-expired")) store.del(TOKEN);
    if (screen.dataset.token) {
      store.set(TOKEN, screen.dataset.token);
      var check = document.getElementById("turnstile");
      if (check) check.remove();
    }
    var ref = screen.dataset.lead;
    if (ref && store.get(SENT) !== ref) {
      store.set(SENT, ref);
      tell({ type: "khe:lead", ref: ref });
    }
    var questions = log.querySelectorAll(".bot");
    var question = questions[questions.length - 1];
    var wrong = screen.querySelector("[aria-invalid]");
    if (wrong) {
      wrong.focus();
    } else if (question) {
      question.tabIndex = -1;
      question.focus({ preventScroll: true });
      window.scrollTo(0, question.getBoundingClientRect().top + window.scrollY - 8);
    }
  }

  // The editor highlights the step the test chat is on.
  function where() {
    var screen = document.getElementById("screen");
    if (test && screen) tell({ type: "khe:test", step: screen.dataset.step || "", rev: Number(screen.dataset.rev) });
  }

  function resume() {
    var token = store.get(TOKEN);
    if (!token || !log) return;
    document.body.classList.add("resuming");
    window.htmx.ajax("POST", "/chat/resume", {
      target: "#screen", swap: "outerHTML", values: { t: token },
    });
  }

  function failed() {
    document.body.classList.remove("resuming");
    if (bar) {
      bar.hidden = false;
      bar.scrollIntoView({ block: "nearest" });
    }
  }

  document.addEventListener("htmx:beforeRequest", function () {
    if (bar) bar.hidden = true;
    var notice = document.getElementById("notice");
    if (notice) notice.textContent = "";
  });
  document.addEventListener("htmx:afterSettle", arrived);
  ["htmx:responseError", "htmx:sendError", "htmx:timeout"].forEach(function (name) {
    document.addEventListener(name, failed);
  });

  document.addEventListener("click", function (event) {
    var button = event.target.closest("button");
    if (!button) return;
    if (button.hasAttribute("data-restart")) {
      store.del(TOKEN);
      window.location.reload(); // a fresh first screen, checked again
    } else if (button.id === "retry") {
      bar.hidden = true;
      // Safe to repeat: the server drops an event it has already applied.
      if (lastButton && lastButton.isConnected) lastButton.click();
      else resume();
    } else if (button.form) {
      lastButton = button;
    }
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") tell({ type: "khe:close" });
  });

  // Added after htmx's own listener, so the forms are wired up by now.
  document.addEventListener("DOMContentLoaded", function () {
    document.body.classList.add("ready");
    resume();
  });
  tell({ type: "khe:ready" });
  where();
})();
