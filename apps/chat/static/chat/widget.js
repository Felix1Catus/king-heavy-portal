// The chat button for the website. Include it once, before </body>:
//   <a id="khe-call" href="tel:+1...">Call ...</a>
//   <script async src="https://PORTAL/chat/widget.js" data-fallback="khe-call"></script>
// The call link is the site's own HTML, so it works when the portal is down. When the chat is
// sent, the page gets the window event "khe-chat:lead" (put advert conversion calls there).
(function () {
  "use strict";
  var me = document.currentScript;
  if (!me || window.kheChat) return;
  window.kheChat = true;

  var portal = new URL(me.src).origin;
  var KEPT = "khe-chat-tracking";
  var NAMES = [
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "gclid", "gbraid", "wbraid", "fbclid",
  ];

  // Advert details arrive on the landing page; the visitor may chat from a later one.
  var tracking = {};
  new URLSearchParams(window.location.search).forEach(function (value, name) {
    if (NAMES.indexOf(name) >= 0) tracking[name] = value.slice(0, 200);
  });
  try {
    if (Object.keys(tracking).length) sessionStorage.setItem(KEPT, JSON.stringify(tracking));
    else tracking = JSON.parse(sessionStorage.getItem(KEPT)) || {};
  } catch (e) {}

  var CSS = [
    ":host { all: initial; }",
    "[hidden] { display: none !important; }",
    "button, a { font: 600 16px/1.3 system-ui, sans-serif; }",
    ".launch { position: fixed; right: 16px; bottom: calc(16px + env(safe-area-inset-bottom)); z-index: 2147483000;",
    "  min-height: 56px; padding: 0 22px; border: 2px solid #1d1f21; border-radius: 28px; background: #f5b301;",
    "  color: #1d1f21; cursor: pointer; box-shadow: 0 4px 14px rgba(0,0,0,.3); }",
    ".panel { position: fixed; right: 16px; bottom: 16px; z-index: 2147483001; width: 390px; height: 660px;",
    "  max-height: calc(100% - 32px); display: flex; flex-direction: column; background: #fff; color: #1d1f21;",
    "  border-radius: 14px; overflow: hidden; box-shadow: 0 8px 32px rgba(0,0,0,.35); }",
    ".head { display: flex; align-items: center; justify-content: space-between; padding: 6px 6px 6px 14px;",
    "  background: #1d1f21; color: #fff; font: 600 16px/1.3 system-ui, sans-serif; }",
    ".close { min-width: 48px; min-height: 44px; background: none; border: 0; color: #fff; cursor: pointer; }",
    "iframe { flex: 1; width: 100%; border: 0; }",
    ".down { padding: 24px 16px; text-align: center; font: 16px/1.5 system-ui, sans-serif; }",
    ".down a { display: block; margin-top: 16px; padding: 14px; border-radius: 10px; background: #f5b301;",
    "  color: #1d1f21; text-decoration: none; }",
    "button:focus-visible, a:focus-visible { outline: 3px solid #1a5fd0; outline-offset: 2px; }",
    "@media (max-width: 599px) {",
    "  .panel { inset: 0; width: 100%; height: 100%; height: 100dvh; max-height: none; border-radius: 0; }",
    "}",
  ].join("\n");

  function make(tag, className, text) {
    var element = document.createElement(tag);
    if (className) element.className = className;
    if (text) element.textContent = text;
    return element;
  }

  function mount() {
    var sheet;
    try {
      sheet = new CSSStyleSheet();
      sheet.replaceSync(CSS);
    } catch (e) {
      return; // a very old browser keeps the call link only
    }
    var host = make("div");
    host.id = "khe-chat";
    var root = host.attachShadow({ mode: "open" });
    root.adoptedStyleSheets = [sheet];

    var launch = make("button", "launch", "Get a quote");
    launch.type = "button";
    launch.setAttribute("aria-expanded", "false");
    launch.setAttribute("aria-controls", "panel");

    var panel = make("div", "panel");
    panel.id = "panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Chat with King Heavy Equipment");
    panel.hidden = true;
    var head = make("div", "head", "King Heavy Equipment");
    var close = make("button", "close", "Close");
    close.type = "button";
    head.appendChild(close);

    // Shown if the chat does not answer: the site's own phone link.
    var down = make("div", "down", "The chat is not loading. Please call us.");
    down.hidden = true;
    var call = document.getElementById(me.dataset.fallback || "");
    if (call && call.href) {
      var link = make("a", "", call.textContent.trim() || "Call us");
      link.href = call.href;
      link.target = "_top";
      down.appendChild(link);
    }
    panel.append(head, down);

    var frame = null;
    var timer = 0;
    var reported = {};

    function load() {
      var query = new URLSearchParams(tracking);
      query.set("host", window.location.origin);
      query.set("page", window.location.href.slice(0, 2000));
      frame = make("iframe");
      frame.title = "Chat";
      frame.src = portal + "/chat/frame?" + query.toString();
      panel.appendChild(frame);
      timer = window.setTimeout(function () {
        frame.hidden = true;
        down.hidden = false;
      }, 8000);
    }

    function show(open) {
      if (open && !frame) load();
      panel.hidden = !open;
      launch.hidden = open;
      launch.setAttribute("aria-expanded", String(open));
      (open ? close : launch).focus();
    }

    launch.addEventListener("click", function () { show(true); });
    close.addEventListener("click", function () { show(false); });
    panel.addEventListener("keydown", function (event) {
      if (event.key === "Escape") show(false);
    });
    window.addEventListener("message", function (event) {
      if (!frame || event.origin !== portal || event.source !== frame.contentWindow) return;
      var data = event.data || {};
      if (data.type === "khe:ready") {
        window.clearTimeout(timer);
        frame.hidden = false;
        down.hidden = true;
      } else if (data.type === "khe:close") {
        show(false);
      } else if (data.type === "khe:lead" && !reported[data.ref]) {
        reported[data.ref] = true;
        window.dispatchEvent(new CustomEvent("khe-chat:lead", { detail: { ref: data.ref } }));
      }
    });

    root.append(launch, panel);
    document.body.appendChild(host);
  }

  if (document.body) mount();
  else document.addEventListener("DOMContentLoaded", mount);
})();
