"""Picking a tester lifts test mode for that person, so it asks what the test list asks."""

from apps.accounts.reauth import ReauthForm


class TesterForm(ReauthForm):
    """Password and authenticator code. Needs `request`."""

    def __init__(self, request, data=None):
        self.request = request
        super().__init__(data)
