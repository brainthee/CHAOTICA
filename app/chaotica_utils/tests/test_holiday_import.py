"""Holiday auto-add: preview first, then only the ticked holidays are created."""

import datetime

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from chaotica_utils.models import Holiday, User


class HolidayImportPreviewTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(email="admin@hol.com", password="pw")
        self.client = Client(HTTP_HOST="localhost")
        self.client.force_login(self.admin)
        self.url = reverse("holiday_import_lib")
        self.year = timezone.localdate().year

    def test_preview_creates_nothing_and_ticks_national_only(self):
        resp = self.client.post(self.url, {"country": "GB"})
        data = resp.json()
        self.assertFalse(data["form_is_valid"])
        self.assertEqual(Holiday.objects.count(), 0)
        html = data["html_form"]
        self.assertIn("Christmas Day", html)
        self.assertIn('name="step" value="confirm"', html)
        # Christmas is national (ticked); St Andrew's Day is Scotland-only (unticked).
        xmas = "{}-12-25::Christmas Day".format(self.year)
        self.assertRegex(html, r'value="{}"\s+data-national="1"\s+checked'.format(xmas))
        self.assertIn("Regional", html)

    def test_confirm_creates_only_ticked(self):
        xmas = "{}-12-25::Christmas Day".format(self.year)
        resp = self.client.post(self.url, {"country": "GB", "step": "confirm", "pick": [xmas]})
        self.assertTrue(resp.json()["form_is_valid"])
        self.assertEqual(Holiday.objects.count(), 1)
        hol = Holiday.objects.get()
        self.assertEqual(hol.date, datetime.date(self.year, 12, 25))
        self.assertEqual(hol.subdivs, [])

    def test_existing_holiday_not_duplicated_and_marked(self):
        Holiday.objects.create(date=datetime.date(self.year, 12, 25), country="GB", reason="Christmas Day")
        xmas = "{}-12-25::Christmas Day".format(self.year)
        html = self.client.post(self.url, {"country": "GB"}).json()["html_form"]
        self.assertIn("Already added", html)
        self.client.post(self.url, {"country": "GB", "step": "confirm", "pick": [xmas]})
        self.assertEqual(Holiday.objects.count(), 1)

    def test_get_returns_country_form(self):
        data = self.client.get(self.url).json()
        self.assertIn("Preview", data["html_form"])
