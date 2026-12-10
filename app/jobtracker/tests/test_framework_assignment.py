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
