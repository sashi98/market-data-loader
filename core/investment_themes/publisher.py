# core/investment_themes/publisher.py -- TMT-MDL-US-0010
#
# Sends one investment theme JSON to tmt: POST {TMT_APP_BASE_URL}/api/admin/investment-themes/published
# (multipart "file"), logged in as the admin (TMT_ADMIN_USER_ID / TMT_ADMIN_PASSWORD, the same login the BCS uses).
# The token is kept between polls and renewed once on HTTP 401/403. Anything that means "not now" (backend down,
# starting, in maintenance, login refused, 5xx) raises TransientError so the file stays in the inbox.

import requests

from core import auth_client
from core.investment_themes.loader import TransientError, parse_body

PUBLISH_PATH = "/api/admin/investment-themes/published"
REQUEST_TIMEOUT_SECONDS = 60


class ThemePublisher:

    def __init__(self, env_values, post=None, login=None):
        self._base = env_values["TMT_APP_BASE_URL"].rstrip("/")
        self._user = env_values["TMT_ADMIN_USER_ID"]
        self._password = env_values["TMT_ADMIN_PASSWORD"]
        self._post = post or requests.post
        self._login = login or auth_client.login
        self._token = None

    def _get_token(self, renew=False):
        if self._token and not renew:
            return self._token
        try:
            self._token = self._login(self._base, self._user, self._password)
        except auth_client.AuthError as e:
            # Unreachable, starting, maintenance or a refused login: keep the files and try again next poll.
            self._token = None
            raise TransientError(f"login to TMT failed: {e}")
        return self._token

    def _send(self, path, token):
        with open(path, "rb") as fh:
            files = {"file": (path.name, fh, "application/json")}
            try:
                return self._post(self._base + PUBLISH_PATH, files=files,
                                  headers={"Authorization": f"Bearer {token}"}, timeout=REQUEST_TIMEOUT_SECONDS)
            except requests.exceptions.RequestException as e:
                raise TransientError(f"TMT not reachable: {e}")

    def __call__(self, path):
        """(HTTP status, parsed body) for one file; TransientError when it should be retried later."""
        response = self._send(path, self._get_token())
        if response.status_code in (401, 403):
            response = self._send(path, self._get_token(renew=True))
        if response.status_code in (401, 403):
            raise TransientError(f"TMT refused the admin login for {path.name} (HTTP {response.status_code})")
        if response.status_code >= 500 or response.status_code in (408, 429):
            raise TransientError(f"TMT answered HTTP {response.status_code} for {path.name}")
        return response.status_code, parse_body(response.text)
