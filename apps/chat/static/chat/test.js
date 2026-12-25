// Shows that the event the website's advert tracking listens for has fired.
window.addEventListener("khe-chat:lead", (event) => {
  document.getElementById("lead-event").textContent =
    "Lead event fired (reference " + event.detail.ref + ").";
});
