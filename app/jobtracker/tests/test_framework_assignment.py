"""Assigning a job to a framework agreement."""

import datetime

from django.test import TestCase
from django.utils import timezone

from chaotica_utils.models import User
from jobtracker.forms import AssignJobFramework
from jobtracker.models import Client, FrameworkAgreement, Job, OrganisationalUnit


class FrameworkAssignmentBase(TestCase):
    def setUp(self):
        self.root = User.objects.create_user(email="root-fw@test.com", password="pw")
        self.unit = OrganisationalUnit.objects.create(name="U-fw")
        self.client_obj = Client.objects.create(name="C-fw")
        self.job = Job.objects.create(
            title="J-fw",
            client=self.client_obj,
            unit=self.unit,
            created_by=self.root,
            account_manager=self.root,
        )
        today = timezone.localdate()
        self.open_fw = FrameworkAgreement.objects.create(
            client=self.client_obj, name="Open", start_date=today, total_days=10
        )
        self.closed_fw = FrameworkAgreement.objects.create(
            client=self.client_obj, name="Closed", start_date=today, total_days=10, closed=True
        )
        self.ended_fw = FrameworkAgreement.objects.create(
            client=self.client_obj,
            name="Ended",
            start_date=today - datetime.timedelta(days=60),
            end_date=today - datetime.timedelta(days=1),
            total_days=10,
        )


class OpenFrameworkChoiceTests(FrameworkAssignmentBase):
    def test_only_open_frameworks_offered(self):
        qs = AssignJobFramework(instance=self.job).fields["associated_framework"].queryset
        self.assertEqual(list(qs), [self.open_fw])

    def test_current_closed_framework_still_offered(self):
        self.job.associated_framework = self.closed_fw
        self.job.save()
        qs = AssignJobFramework(instance=self.job).fields["associated_framework"].queryset
        self.assertEqual(set(qs), {self.open_fw, self.closed_fw})

    def test_cannot_post_closed_framework(self):
        form = AssignJobFramework({"associated_framework": self.ended_fw.pk}, instance=self.job)
        self.assertFalse(form.is_valid())


class FrameworkBillingCodeTests(FrameworkAssignmentBase):
    def setUp(self):
        super().setUp()
        from django.test import Client as HttpClient
        from django.urls import reverse
        from jobtracker.models import BillingCode

        self.code = BillingCode.objects.create(code="WBS-FW-1", client=self.client_obj)
        self.open_fw.billing_code = self.code
        self.open_fw.save()
        self.http = HttpClient(HTTP_HOST="localhost")
        self.http.force_login(User.objects.create_superuser(email="su-fw@test.com", password="pw"))
        self.assign_url = reverse("assign_job_framework", kwargs={"slug": self.job.slug})

    def test_assigning_framework_copies_code(self):
        resp = self.http.post(self.assign_url, {"associated_framework": self.open_fw.pk})
        self.assertTrue(resp.json()["form_is_valid"])
        self.assertEqual(list(self.job.charge_codes), [self.code])

    def test_assigning_twice_does_not_duplicate(self):
        self.http.post(self.assign_url, {"associated_framework": self.open_fw.pk})
        self.http.post(self.assign_url, {"associated_framework": self.open_fw.pk})
        self.assertEqual(self.job.billing_code_assignments.count(), 1)

    def test_setting_code_later_applies_to_live_jobs_only(self):
        from jobtracker.enums import JobStatuses

        lost = Job.objects.create(
            title="J-lost", client=self.client_obj, unit=self.unit,
            created_by=self.root, account_manager=self.root,
        )
        fw = self.closed_fw
        for j in (self.job, lost):
            j.associated_framework = fw
            j.save()
        Job.objects.filter(pk=lost.pk).update(status=JobStatuses.LOST)
        fw.billing_code = self.code
        fw.save()
        self.assertEqual(fw.apply_billing_code_to_jobs(), (1, 0))
        self.assertTrue(self.job.billing_code_assignments.filter(code=self.code).exists())
        self.assertFalse(lost.billing_code_assignments.exists())

    def test_framework_form_offers_client_and_internal_codes(self):
        from jobtracker.forms import ClientFrameworkForm
        from jobtracker.models import BillingCode

        internal = BillingCode.objects.create(code="WBS-INT")
        other = BillingCode.objects.create(code="WBS-OTHER", client=Client.objects.create(name="C-other"))
        qs = ClientFrameworkForm(instance=self.open_fw, user=User.objects.get(email="su-fw@test.com")).fields["billing_code"].queryset
        self.assertIn(self.code, qs)
        self.assertIn(internal, qs)
        self.assertNotIn(other, qs)


class FrameworkCodeChangeTests(FrameworkBillingCodeTests):
    """Creating a framework with a client code, and changing a framework's
    code on jobs already on it."""

    def _update(self, code, previous):
        from django.urls import reverse

        url = reverse(
            "client_framework_update",
            kwargs={"client_slug": self.client_obj.slug, "pk": self.open_fw.pk},
        )
        return self.http.post(url, {
            "name": self.open_fw.name,
            "start_date": self.open_fw.start_date.isoformat(),
            "total_days": 10,
            "billing_code": code.pk,
            "previous_code": previous,
        })

    def _on_framework(self):
        self.job.associated_framework = self.open_fw
        self.job.save()
        self.open_fw.apply_billing_code(self.job)

    def _new_code(self):
        from jobtracker.models import BillingCode

        return BillingCode.objects.create(code="WBS-FW-2", client=self.client_obj)

    def test_create_accepts_the_clients_code(self):
        from django.urls import reverse

        url = reverse("client_framework_create", kwargs={"client_slug": self.client_obj.slug})
        self.http.post(url, {
            "name": "New",
            "start_date": timezone.localdate().isoformat(),
            "total_days": 5,
            "billing_code": self.code.pk,
        })
        self.assertEqual(FrameworkAgreement.objects.get(name="New").billing_code, self.code)

    def test_close_previous_code(self):
        self._on_framework()
        new = self._new_code()
        self._update(new, FrameworkAgreement.PREVIOUS_CODE_CLOSE)
        today = timezone.localdate()
        old = self.job.billing_code_assignments.get(code=self.code)
        self.assertEqual(old.end_date, today - datetime.timedelta(days=1))
        self.assertEqual(self.job.billing_code_assignments.get(code=new).start_date, today)

    def test_keep_previous_code(self):
        self._on_framework()
        new = self._new_code()
        self._update(new, FrameworkAgreement.PREVIOUS_CODE_KEEP)
        old = self.job.billing_code_assignments.get(code=self.code)
        self.assertIsNone(old.end_date)
        self.assertIsNone(self.job.billing_code_assignments.get(code=new).start_date)

    def test_replace_previous_code(self):
        self._on_framework()
        new = self._new_code()
        self._update(new, FrameworkAgreement.PREVIOUS_CODE_REPLACE)
        self.assertEqual(list(self.job.charge_codes), [new])

    def test_jobs_the_editor_cant_update_are_skipped(self):
        self._on_framework()
        self.open_fw.billing_code = self._new_code()
        self.open_fw.save()
        changed, skipped = self.open_fw.apply_billing_code_to_jobs(
            previous_code_id=self.code.pk,
            previous=FrameworkAgreement.PREVIOUS_CODE_REPLACE,
            can_update=lambda job: False,
        )
        self.assertEqual((changed, skipped), (0, 1))
        self.assertEqual(list(self.job.charge_codes), [self.code])

    def test_form_hides_codes_the_user_cant_reach(self):
        from jobtracker.forms import ClientFrameworkForm

        nobody = User.objects.create_user(email="nobody-fw@test.com", password="pw")
        qs = ClientFrameworkForm(instance=self.open_fw, user=nobody).fields["billing_code"].queryset
        # Only the framework's current code, which stays valid.
        self.assertEqual(list(qs), [self.code])
