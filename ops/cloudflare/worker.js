// Demo front door (Worker "kt-online-portal"): passes every request on to the demo server.
// The app itself stays on the server; a Worker cannot run Django or PostgreSQL.
const SERVER = "https://34-75-32-99.sslip.io";

export default {
  async fetch(request) {
    const url = new URL(request.url);
    const here = url.origin;
    const headers = new Headers(request.headers);
    // Django compares Origin and Referer with the server's own name. Only our own address is
    // renamed, so another site's form is still refused.
    if (headers.get("Origin") === here) headers.set("Origin", SERVER);
    const referer = headers.get("Referer");
    if (referer?.startsWith(here + "/")) headers.set("Referer", SERVER + referer.slice(here.length));
    const reply = await fetch(SERVER + url.pathname + url.search, {
      method: request.method,
      headers,
      body: request.body,
      redirect: "manual",
    });
    const location = reply.headers.get("Location");
    if (!location?.startsWith(SERVER)) return reply;
    const moved = new Response(reply.body, reply);
    moved.headers.set("Location", here + location.slice(SERVER.length));
    return moved;
  },
};
