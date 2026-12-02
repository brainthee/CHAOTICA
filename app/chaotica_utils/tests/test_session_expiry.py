"""Session expiry: what the browser's sign-in prompt (templates/js/session.js)
relies on from the server."""

import asyncio
from unittest import mock

from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from constance.test import override_config
from django.contrib.auth.models import AnonymousUser
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from chaotica_utils.models import User
from jobtracker.routing import websocket_urlpatterns


class SessionStatusTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.url = reverse("session_status")

    def test_signed_out_is_401_not_a_redirect(self):
        resp = self.client.get(self.url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"authenticated": False})

    def test_signed_in_reports_time_left_without_extending_it(self):
        user = User.objects.create_user(email="s@test.com", password="pw12345")
        self.client.force_login(user)
        # qsessions saves once to record the IP and user agent; after that a
        # GET leaves the session alone.
        self.client.get(self.url)
        session = self.client.session
        model = session.get_model_class()
        before = model.objects.get(session_key=session.session_key).expire_date

        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["authenticated"])
        self.assertGreater(data["expires_in"], 0)
        self.assertEqual(resp["Cache-Control"], "no-store")
        after = model.objects.get(session_key=session.session_key).expire_date
        self.assertEqual(before, after)

    def test_page_includes_the_watcher_only_when_signed_in(self):
        resp = self.client.get(reverse("login"))
        self.assertNotContains(resp, "chaotica:session-expired")
        user = User.objects.create_user(email="p@test.com", password="pw12345")
        self.client.force_login(user)
        resp = self.client.get(reverse("view_own_leave"))
        self.assertContains(resp, "chaotica:session-expired")


class LoginNextTests(TestCase):
    def test_sso_fallback_keeps_the_page_to_return_to(self):
        client = Client(HTTP_HOST="localhost")
        with mock.patch(
            "django_auth_adfs.views.OAuth2LoginView.as_view", side_effect=RuntimeError
        ):
            resp = client.get("/oauth2/login?next=/leave/manage/")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"], reverse("login") + "?sso_error=1&next=%2Fleave%2Fmanage%2F"
        )

    @override_config(ADFS_ENABLED=True, ADFS_AUTO_LOGIN=False)
    def test_microsoft_sign_in_keeps_the_page_to_return_to(self):
        client = Client(HTTP_HOST="localhost")
        resp = client.get(reverse("login") + "?next=/leave/manage/?tab=2")
        self.assertContains(resp, "?next=/leave/manage/%3Ftab%3D2")


class SignedOutSocketTests(SimpleTestCase):
    def _close_code(self, path):
        async def run():
            comm = WebsocketCommunicator(URLRouter(websocket_urlpatterns), path)
            comm.scope["user"] = AnonymousUser()
            connected, _ = await comm.connect()
            message = await comm.receive_output()
            await comm.wait()
            return connected, message

        return asyncio.run(run())

    def test_me_socket_closes_with_4401(self):
        connected, message = self._close_code("/ws/me/")
        self.assertTrue(connected)
        self.assertEqual(message, {"type": "websocket.close", "code": 4401})

    def test_schedule_socket_closes_with_4401(self):
        connected, message = self._close_code("/ws/schedule/global/")
        self.assertTrue(connected)
        self.assertEqual(message, {"type": "websocket.close", "code": 4401})
