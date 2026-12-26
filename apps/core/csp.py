"""Content-Security-Policy by path (chat.md sections 5 and 7). Django 5.2 has none built in.

A view that needs its own policy (the chat frame, the editor's test frame) sets the header itself.
"""

# The default: the flow editor, the public pages and anything new.
STRICT = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-src 'self'; form-action 'self'; base-uri 'none'; "
    "frame-ancestors 'none'"
)
# The editor's test chat: the strict policy, but the editor beside it may frame it.
OWN_FRAME = STRICT.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
# Admin pages: Unfold's Alpine evaluates its attributes ('unsafe-eval') and the templates carry
# <style> blocks and style attributes. Scripts still come only from our own files.
ADMIN = (
    "default-src 'none'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def policy_for(path):
    return ADMIN if path.startswith("/admin/") else STRICT


def CSPMiddleware(get_response):
    def middleware(request):
        response = get_response(request)
        response.headers.setdefault("Content-Security-Policy", policy_for(request.path_info))
        return response

    return middleware
