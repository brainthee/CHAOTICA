"""Sign-in by default. Kept out of ``middleware/__init__`` (models import that
package, and this one imports auth)."""

from django.contrib.auth.middleware import LoginRequiredMiddleware


class SignInRequiredMiddleware(LoginRequiredMiddleware):
    """Every page needs a signed-in user unless it opts out.

    Signed-out callers are untrusted: they get the sign-in page and nothing
    else. A view opts out with ``django.contrib.auth.decorators.login_not_required``
    (sign-in, sign-up, password reset, calendar feeds keyed by a secret, the
    health check, honeypots). The list is pinned by
    ``chaotica_utils/tests/test_url_access_inventory.py``.

    Views that sign the caller in on the request opt out themselves:

    - the REST API (DRF marks its views; ``DEFAULT_PERMISSION_CLASSES`` is
      ``IsAuthenticated``);
    - the OAuth2 provider's authorize / token / revoke endpoints.

    ADFS doesn't mark its views, so its namespace is exempted here: its login
    starts the sign-in and its callback completes it.
    """

    SELF_AUTHENTICATING_NAMESPACES = {"django_auth_adfs"}

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        if match and self.SELF_AUTHENTICATING_NAMESPACES.intersection(match.namespaces):
            return None
        return super().process_view(request, view_func, view_args, view_kwargs)
