"""Service categories: grouping, the optional unit link + restriction setting,
the pickers (phase forms, job form, AJAX autocomplete), the category pages,
the scheduler focus, reporting/API exposure and the seed fixture."""

import json
from io import StringIO

from constance.test import override_config
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from jobtracker.forms import JobForm, PhaseForm, ServiceCategoryForm
from jobtracker.models import OrganisationalUnit, Service, ServiceCategory
from jobtracker.selectors.catalogue import (
    category_breakdown,
    group_services,
    grouped_service_choices,
    services_for_unit,
)
from jobtracker.utils import SchedulerFocus

from .test_job_phase_cascades import CascadeTestBase


class ServiceCategoryBase(CascadeTestBase):
    def setUp(self):
        super().setUp()
        self.http.force_login(self.actor)
        self.appsec = ServiceCategory.objects.create(name="Application Security", order=20)
        self.ir = ServiceCategory.objects.create(name="Incident Response", order=50)
        self.infra = ServiceCategory.objects.create(name="Infrastructure", order=10)
        self.web = Service.objects.create(name="Web App", category=self.appsec)
        self.dfir = Service.objects.create(name="DFIR", category=self.ir)
        self.ext = Service.objects.create(name="External Infra", category=self.infra)
        self.misc = Service.objects.create(name="Bespoke")  # uncategorised
        self.ir_unit = OrganisationalUnit.objects.create(name="IR Unit")
        self.ir_unit.service_categories.add(self.ir)


class GroupingTests(ServiceCategoryBase):
    def test_groups_order_by_category_order_and_uncategorised_last(self):
        groups = group_services(Service.objects.all())
        self.assertEqual(
            [g[0] for g in groups], [self.infra, self.appsec, self.ir, None]
        )

    def test_unit_categories_listed_first(self):
        groups = group_services(Service.objects.all(), unit=self.ir_unit)
        self.assertEqual(groups[0][0], self.ir)
        self.assertIsNone(groups[-1][0])

    def test_choices_are_optgroups(self):
        choices = grouped_service_choices(Service.objects.all())
        self.assertEqual(choices[0][0], "")
        labels = [c[0] for c in choices[1:]]
        self.assertEqual(
            labels, ["Infrastructure", "Application Security", "Incident Response", "Uncategorised"]
        )
        self.assertEqual(choices[1][1], [(self.ext.pk, "External Infra")])

    def test_choices_flat_when_nothing_categorised(self):
        Service.objects.update(category=None)
        choices = grouped_service_choices(Service.objects.all())
        self.assertTrue(all(isinstance(c[1], str) for c in choices))

    def test_category_breakdown(self):
        self._phase(service=self.web)
        self._phase(service=self.web)
        self._phase(service=self.misc)
        rows = category_breakdown(self.job.phases.all())
        self.assertEqual([r["name"] for r in rows], ["Application Security", "Uncategorised"])
        self.assertEqual(rows[0]["count"], 2)
        Service.objects.update(category=None)
        self.assertEqual(category_breakdown(self.job.phases.all()), [])


class RestrictionTests(ServiceCategoryBase):
    def test_off_by_default_no_narrowing(self):
        qs = services_for_unit(Service.objects.all(), self.unit)
        self.assertEqual(qs.count(), 4)

    @override_config(SERVICE_CATEGORY_RESTRICT_TO_UNITS=True)
    def test_claimed_category_reserved_to_its_units(self):
        # self.unit offers nothing: sees unclaimed + uncategorised, not IR.
        other = set(services_for_unit(Service.objects.all(), self.unit))
        self.assertEqual(other, {self.web, self.ext, self.misc})
        # The IR unit sees IR plus everything unclaimed.
        mine = set(services_for_unit(Service.objects.all(), self.ir_unit))
        self.assertEqual(mine, {self.web, self.ext, self.misc, self.dfir})

    @override_config(SERVICE_CATEGORY_RESTRICT_TO_UNITS=True)
    def test_category_claimed_only_by_deleted_unit_is_open(self):
        self.ir_unit.soft_delete()
        self.assertIn(self.dfir, services_for_unit(Service.objects.all(), self.unit))
        # A second, live claimant reserves it again.
        live = OrganisationalUnit.objects.create(name="Live IR")
        live.service_categories.add(self.ir)
        self.assertNotIn(self.dfir, services_for_unit(Service.objects.all(), self.unit))
        self.assertIn(self.dfir, services_for_unit(Service.objects.all(), live))

    @override_config(SERVICE_CATEGORY_RESTRICT_TO_UNITS=True)
    def test_keep_retains_existing_service(self):
        qs = services_for_unit(Service.objects.all(), self.unit, keep=self.dfir)
        self.assertIn(self.dfir, qs)

    @override_config(SERVICE_CATEGORY_RESTRICT_TO_UNITS=True)
    def test_phase_form_hides_reserved_but_keeps_current(self):
        form = PhaseForm(job=self.job)
        self.assertNotIn(self.dfir, form.fields["service"].queryset)
        phase = self._phase(service=self.dfir)
        form = PhaseForm(instance=phase)
        self.assertIn(self.dfir, form.fields["service"].queryset)

    @override_config(SERVICE_CATEGORY_RESTRICT_TO_UNITS=True)
    def test_job_form_refuses_reserved_indicative_service(self):
        form = JobForm(user=self.actor, instance=self.job)
        form.cleaned_data = {"unit": self.unit, "indicative_services": [self.dfir]}
        form._errors = {}
        form.clean()
        self.assertIn("indicative_services", form.errors)
        self.assertIn("reserved", str(form.errors["indicative_services"]))

    @override_config(SERVICE_CATEGORY_RESTRICT_TO_UNITS=True)
    def test_job_form_allows_reserved_service_for_offering_unit(self):
        form = JobForm(user=self.actor, instance=self.job)
        form.cleaned_data = {"unit": self.ir_unit, "indicative_services": [self.dfir]}
        form._errors = {}
        form.clean()
        self.assertNotIn("indicative_services", form.errors)

    def test_phase_form_lists_unit_categories_first(self):
        job = self.job
        job.unit = self.ir_unit
        form = PhaseForm(job=job)
        self.assertEqual(form.fields["service"].choices[1][0], "Incident Response")


class AutocompleteTests(ServiceCategoryBase):
    url = "/autocomplete/services"

    def test_grouped_results_and_more_flag(self):
        data = self.http.get(self.url, {"page_size": 2}).json()
        self.assertTrue(data["more"])  # django-select2's JS reads this key
        self.assertTrue(data["pagination"]["more"])
        self.assertEqual(data["results"][0]["text"], "Infrastructure")
        self.assertEqual(data["results"][0]["children"][0]["text"], "External Infra")
        data = self.http.get(self.url, {"page_size": 2, "page": 2}).json()
        self.assertFalse(data["more"])

    def test_unit_first_and_category_filter(self):
        data = self.http.get(self.url, {"unit": self.ir_unit.pk}).json()
        self.assertEqual(data["results"][0]["text"], "Incident Response")
        data = self.http.get(self.url, {"category": self.appsec.pk}).json()
        self.assertEqual(
            [c["text"] for g in data["results"] for c in g["children"]], ["Web App"]
        )

    @override_config(SERVICE_CATEGORY_RESTRICT_TO_UNITS=True)
    def test_unit_restriction_applies(self):
        data = self.http.get(self.url, {"unit": self.unit.pk}).json()
        names = [c["text"] for g in data["results"] for c in g["children"]]
        self.assertNotIn("DFIR", names)


class CategoryPageTests(ServiceCategoryBase):
    def test_service_list_grouped(self):
        resp = self.http.get(reverse("service_list"))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["has_categories"])
        self.assertContains(resp, "Incident Response")
        self.assertContains(resp, "Uncategorised")

    def test_detail_and_delete_uncategorises(self):
        resp = self.http.get(reverse("servicecategory_detail", kwargs={"slug": self.ir.slug}))
        self.assertContains(resp, "DFIR")
        self.assertContains(resp, "IR Unit")
        resp = self.http.post(reverse("servicecategory_delete", kwargs={"slug": self.ir.slug}))
        self.assertEqual(resp.status_code, 302)
        self.dfir.refresh_from_db()
        self.assertIsNone(self.dfir.category)
        # Recorded in the service's history (not a silent bulk update).
        self.assertIsNone(self.dfir.history.first().category_id)
        self.assertEqual(self.dfir.history.all()[1].category_id, self.ir.pk)

    def test_create_moves_services_and_sets_units(self):
        resp = self.http.post(
            reverse("servicecategory_create"),
            {
                "name": "Forensics",
                "description": "",
                "colour": "#000000",  # posted by the picker, but has_colour is unticked
                "icon": "",
                "order": 5,
                "services": [self.dfir.pk],
                "units": [self.ir_unit.pk],
            },
        )
        self.assertEqual(resp.status_code, 302, getattr(resp, "context", None) and resp.context["form"].errors)
        cat = ServiceCategory.objects.get(name="Forensics")
        self.assertEqual(cat.colour, "")  # custom colour not ticked = none
        self.dfir.refresh_from_db()
        self.assertEqual(self.dfir.category, cat)
        self.assertIn(cat, self.ir_unit.service_categories.all())

    def test_form_removing_a_service_uncategorises_it(self):
        form = ServiceCategoryForm(
            data={"name": "Incident Response", "order": 50, "services": [], "units": []},
            instance=self.ir,
            user=self.actor,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.dfir.refresh_from_db()
        self.assertIsNone(self.dfir.category)

    def test_form_only_moves_services_the_user_can_change(self):
        from chaotica_utils.models import User

        User.objects.create_user(email="lead@test.com", password="pw12345")
        lead = User.objects.get(email="lead@test.com")
        self.assertFalse(lead.is_superuser)
        from guardian.shortcuts import assign_perm

        assign_perm("change_service", lead, self.web)
        form = ServiceCategoryForm(
            data={"name": "Incident Response", "order": 50,
                  "services": [self.web.pk, self.ext.pk], "units": []},
            instance=self.ir, user=lead,
        )
        self.assertFalse(form.is_valid())  # ext isn't offered to them
        self.assertIn("services", form.errors)
        form = ServiceCategoryForm(
            data={"name": "Incident Response", "order": 50,
                  "services": [self.web.pk], "units": []},
            instance=self.ir, user=lead,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.web.refresh_from_db()
        self.dfir.refresh_from_db()
        self.assertEqual(self.web.category, self.ir)
        self.assertEqual(self.dfir.category, self.ir)  # untouched: not theirs to move

    def test_category_named_create_gets_a_reachable_slug(self):
        cat = ServiceCategory.objects.create(name="Create")
        self.assertNotEqual(cat.slug, "create")
        resp = self.http.get(cat.get_absolute_url())
        self.assertEqual(resp.context["object"], cat)

    def test_bad_colour_rejected(self):
        form = ServiceCategoryForm(data={"name": "X", "order": 0, "colour": "red", "has_colour": "on"})
        self.assertFalse(form.is_valid())
        self.assertIn("colour", form.errors)

    def test_black_is_a_real_colour(self):
        form = ServiceCategoryForm(
            data={"name": "X", "order": 0, "colour": "#000000", "has_colour": "on"},
            user=self.actor,
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().colour, "#000000")


class SchedulerFocusTests(ServiceCategoryBase):
    def test_category_focus(self):
        focus = SchedulerFocus({"service_categories": [self.ir]})
        self.assertTrue(focus.active)
        ir_slot = self._slot(self._phase(service=self.dfir))
        web_slot = self._slot(self._phase(service=self.web), days_ahead=2)
        self.assertFalse(focus.is_unfocused(ir_slot))
        self.assertTrue(focus.is_unfocused(web_slot))


class SchedulerCategoryFilterTests(ServiceCategoryBase):
    def test_filter_people_by_category_in_constant_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from django.test import RequestFactory
        from chaotica_utils.models import User
        from jobtracker.enums import UserSkillRatings
        from jobtracker.models import Skill, SkillCategory, UserSkill
        from jobtracker.utils import _filter_users_on_query

        cat = SkillCategory.objects.create(name="IR skills")
        skills = [Skill.objects.create(category=cat, name="Skill %d" % i) for i in range(4)]
        ir_services = [self.dfir] + [
            Service.objects.create(name="IR %d" % i, category=self.ir) for i in range(3)
        ]
        for svc, skill in zip(ir_services, skills):
            svc.skillsRequired.add(skill)
        from jobtracker.models import OrganisationalUnitMember

        able = User.objects.create_user(email="able@test.com", password="pw12345")
        unable = User.objects.create_user(email="unable@test.com", password="pw12345")
        for u in (able, unable):  # the scheduler only lists visible units' members
            OrganisationalUnitMember.objects.create(unit=self.unit, member=u)
        UserSkill.objects.create(user=able, skill=skills[2], rating=UserSkillRatings.CAN_DO_ALONE)

        request = RequestFactory().get("/")
        request.user = self.actor

        def run():
            with CaptureQueriesContext(connection) as ctx:
                users = list(_filter_users_on_query(request, {"service_categories": [self.ir]}))
            return users, len(ctx.captured_queries)

        run()  # warm Django's content-type cache
        users, n_four = run()
        self.assertIn(able, users)
        self.assertNotIn(unable, users)
        for i in range(4):
            svc = Service.objects.create(name="More IR %d" % i, category=self.ir)
            svc.skillsRequired.add(skills[i])
        _users, n_eight = run()
        self.assertEqual(n_four, n_eight)  # doesn't grow with the category's size


class ApiTests(ServiceCategoryBase):
    def test_service_carries_category_and_filters(self):
        data = self.http.get("/api/v1/services/", {"category": self.ir.pk}).json()
        self.assertEqual([r["name"] for r in data["results"]], ["DFIR"])
        self.assertEqual(data["results"][0]["category"]["id"], self.ir.pk)
        data = self.http.get("/api/v1/services/", {"uncategorised": "true"}).json()
        self.assertEqual([r["name"] for r in data["results"]], ["Bespoke"])

    def test_categories_endpoint(self):
        data = self.http.get("/api/v1/service-categories/").json()
        self.assertEqual(
            [r["name"] for r in data["results"]],
            ["Infrastructure", "Application Security", "Incident Response"],
        )

    def test_phase_filter_by_service_category(self):
        self._phase(service=self.dfir)
        self._phase(service=self.web)
        data = self.http.get("/api/v1/phases/", {"service_category": self.ir.pk}).json()
        self.assertEqual(len(data["results"]), 1)


class SeedFixtureTests(TestCase):
    def test_taxonomy_loader_categorises_every_service(self):
        call_command("load_skills_taxonomy", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(ServiceCategory.objects.count(), 5)
        self.assertFalse(Service.objects.filter(category__isnull=True).exists())
        self.assertTrue(ServiceCategory.objects.filter(name="Incident Response").exists())
        # Re-run is idempotent.
        call_command("load_skills_taxonomy", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(ServiceCategory.objects.count(), 5)
