"""UI-refresh coverage for the skills/services/qualifications taxonomy:
the new editable fields on the forms (rating descriptors, one-of groups,
qualification→skill suggested ratings), the AwardingBody detail page, and the
matching /api/v1/ serializer fields.
"""

from django.test import TestCase, Client as TestClient
from django.test import RequestFactory
from django.urls import reverse

from chaotica_utils.models import User
from jobtracker.enums import UserSkillRatings
from jobtracker.models import (
    AwardingBody,
    Qualification,
    QualificationSkill,
    Service,
    Skill,
    SkillCategory,
)


class SkillsUIBase(TestCase):
    def setUp(self):
        super().setUp()
        self.client = TestClient(HTTP_HOST="testserver")
        # First created user is auto-promoted to superuser — enough to reach the
        # permission-gated create/update views in these tests.
        self.admin = User.objects.create_user(
            email="admin@test.com", password="pw12345"
        )
        self.client.login(email="admin@test.com", password="pw12345")
        self.cat = SkillCategory.objects.create(name="Web & API Security")
        self.s1 = Skill.objects.create(category=self.cat, name="Core Web Vulnerabilities")
        self.s2 = Skill.objects.create(category=self.cat, name="API Security Testing")
        self.body = AwardingBody.objects.create(name="Offensive Security")


class SkillFormTests(SkillsUIBase):
    def test_edit_saves_rating_descriptors_and_category(self):
        resp = self.client.post(
            reverse("skill_update", kwargs={"slug": self.s1.slug}),
            {
                "category": self.cat.pk,
                "name": "Core Web Vulnerabilities",
                "description": "Injection, XSS, SSRF…",
                "rating_desc_support": "Tests common web vulns with support.",
                "rating_desc_independent": "Independently finds and exploits core web vulns.",
                "rating_desc_specialist": "Finds novel flaws; sets the method.",
                "prerequisites": [],
                "related_skills": [],
            },
        )
        self.assertIn(resp.status_code, (302, 200))
        self.s1.refresh_from_db()
        self.assertEqual(
            self.s1.rating_desc_independent,
            "Independently finds and exploits core web vulns.",
        )
        self.assertTrue(self.s1.has_rating_descriptors)


class ServiceGroupFormsetTests(SkillsUIBase):
    def test_create_with_one_of_group(self):
        resp = self.client.post(
            reverse("service_create"),
            {
                "name": "Mobile Application Assessment",
                "description": "",
                "link": "",
                "owners": [],
                "skillsRequired": [],
                "skillsDesired": [],
                "qualificationsRequired": [],
                "qualificationsDesired": [],
                "groups-TOTAL_FORMS": "1",
                "groups-INITIAL_FORMS": "0",
                "groups-MIN_NUM_FORMS": "0",
                "groups-MAX_NUM_FORMS": "1000",
                "groups-0-name": "Mobile platform",
                "groups-0-skills": [self.s1.pk, self.s2.pk],
            },
        )
        self.assertIn(resp.status_code, (302, 200))
        svc = Service.objects.get(name="Mobile Application Assessment")
        self.assertEqual(svc.skill_requirement_groups.count(), 1)
        grp = svc.skill_requirement_groups.first()
        self.assertEqual(grp.name, "Mobile platform")
        self.assertEqual(
            set(grp.skills.values_list("pk", flat=True)), {self.s1.pk, self.s2.pk}
        )


class QualificationSkillFormsetTests(SkillsUIBase):
    def test_create_with_skill_links_and_ratings(self):
        resp = self.client.post(
            reverse("qualification_create", kwargs={"bodySlug": self.body.slug}),
            {
                "awarding_body": self.body.pk,
                "name": "Offensive Security Certified Professional",
                "short_name": "OSCP",
                "tags": [],
                "description": "",
                "validity_period": "",
                "url": "",
                "guidance_url": "",
                "skills-TOTAL_FORMS": "2",
                "skills-INITIAL_FORMS": "0",
                "skills-MIN_NUM_FORMS": "0",
                "skills-MAX_NUM_FORMS": "1000",
                "skills-0-skill": self.s1.pk,
                "skills-0-suggested_rating": UserSkillRatings.CAN_DO_ALONE,
                "skills-1-skill": self.s2.pk,
                "skills-1-suggested_rating": UserSkillRatings.SPECIALIST,
            },
        )
        self.assertIn(resp.status_code, (302, 200))
        qual = Qualification.objects.get(short_name="OSCP")
        links = {l.skill_id: l.suggested_rating for l in qual.skill_links.all()}
        self.assertEqual(links.get(self.s1.pk), UserSkillRatings.CAN_DO_ALONE)
        self.assertEqual(links.get(self.s2.pk), UserSkillRatings.SPECIALIST)


class AwardingBodyDetailTests(SkillsUIBase):
    def test_detail_page_renders_with_quals(self):
        Qualification.objects.create(
            awarding_body=self.body, name="OSCP", short_name="OSCP"
        )
        resp = self.client.get(
            reverse("awardingbody_detail", kwargs={"slug": self.body.slug})
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "OSCP")
        self.assertContains(resp, "Offensive Security")


class FormRenderTests(SkillsUIBase):
    """The add/edit pages (incl. the inline formsets' empty_form + select2) must
    render without error."""

    def test_skill_edit_renders(self):
        resp = self.client.get(reverse("skill_update", kwargs={"slug": self.s1.slug}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Rating descriptors")

    def test_service_create_renders_with_group_formset(self):
        resp = self.client.get(reverse("service_create"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "One-of")
        self.assertContains(resp, "id_groups-TOTAL_FORMS")

    def test_qualification_create_renders_with_skill_formset(self):
        resp = self.client.get(
            reverse("qualification_create", kwargs={"bodySlug": self.body.slug})
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "id_skills-TOTAL_FORMS")
        self.assertContains(resp, "Skills demonstrated")
        # Each row carries a remove control, and the skill picker's select2 media
        # loads even though QualificationForm itself has no select2 fields.
        self.assertContains(resp, "qskill-remove")
        self.assertContains(resp, "django_select2")
        # Template comments must not leak into the page (multi-line {# #} don't work).
        self.assertNotContains(resp, "one-line-per-skill")

    def test_skill_detail_renders(self):
        resp = self.client.get(reverse("skill_detail", kwargs={"slug": self.s1.slug}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Skill Details")

    def test_service_detail_renders_with_group(self):
        svc = Service.objects.create(name="Mobile Application Assessment", is_core=True)
        grp = svc.skill_requirement_groups.create(name="Mobile platform")
        grp.skills.add(self.s1, self.s2)
        resp = self.client.get(reverse("service_detail", kwargs={"slug": svc.slug}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Mobile platform")
        self.assertContains(resp, "one-of")

    def test_qualification_detail_shows_rating(self):
        qual = Qualification.objects.create(
            awarding_body=self.body, name="OSWE", short_name="OSWE"
        )
        QualificationSkill.objects.create(
            qualification=qual, skill=self.s1,
            suggested_rating=UserSkillRatings.CAN_DO_ALONE,
        )
        resp = self.client.get(
            reverse(
                "qualification_detail",
                kwargs={"bodySlug": self.body.slug, "slug": qual.slug},
            )
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Independent")


class OperationsMenuTests(SkillsUIBase):
    """The Operations menu is now grouped into second-layer sub-menus."""

    def test_grouped_ops_menu_renders(self):
        # Any full page carries the top bar; the skill detail reliably 200s.
        resp = self.client.get(reverse("skill_detail", kwargs={"slug": self.s1.slug}))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        for group in [
            "People &amp; Teams",
            "Capability &amp; Catalogue",
            "Delivery",
            "Billing &amp; Rates",
        ]:
            self.assertIn(group, content)
        # child items still present, and the nested hover-flyout markup is used
        # (Phoenix nested .dropdown with a right-pointing indicator icon)
        self.assertIn("Skills", content)
        self.assertIn("dropdown-indicator-icon", content)

    def test_group_menu_item_visibility(self):
        from django.test import RequestFactory
        from chaotica_utils.utils import GroupMenuItem

        req = RequestFactory().get("/")

        # A plain (non-privileged) authenticated user.
        plain = User.objects.create_user(email="plain@test.com", password="pw12345")
        req.user = plain
        billing = GroupMenuItem(
            "Billing & Rates", "#", perms=["jobtracker.view_billingcode"]
        )
        billing.check(req)
        self.assertFalse(billing.visible)

        always = GroupMenuItem("People & Teams", "#", always=True)
        always.check(req)
        self.assertTrue(always.visible)

        # The superuser sees a perm-gated group.
        req.user = self.admin
        billing2 = GroupMenuItem(
            "Billing & Rates", "#", perms=["jobtracker.view_billingcode"]
        )
        billing2.check(req)
        self.assertTrue(billing2.visible)


class SkillAutocompleteOrderingTests(SkillsUIBase):
    def test_results_ordered_by_category_then_skill_name(self):
        # Two categories out of alphabetical order vs their skills.
        cat_z = SkillCategory.objects.create(name="Zeta Domain")
        cat_a = SkillCategory.objects.create(name="Alpha Domain")
        Skill.objects.create(category=cat_z, name="aaa first-by-name")
        Skill.objects.create(category=cat_a, name="bravo")
        Skill.objects.create(category=cat_a, name="alpha")
        resp = self.client.get(reverse("skill-autocomplete"), {"page_size": 50})
        texts = [r["text"] for r in resp.json()["results"]]
        # Category name wins over skill name: Alpha Domain skills precede Zeta's,
        # and within a category skills are alphabetical.
        self.assertLess(
            texts.index("Alpha Domain - alpha"), texts.index("Alpha Domain - bravo")
        )
        self.assertLess(
            texts.index("Alpha Domain - bravo"), texts.index("Zeta Domain - aaa first-by-name")
        )


class CatalogueSerializerTests(SkillsUIBase):
    def _ctx(self):
        return {"request": RequestFactory().get("/")}

    def test_skill_detail_exposes_evidenced_by_and_descriptors(self):
        from jobtracker.api.v1.serializers.catalogue import SkillDetailSerializer

        self.s1.rating_desc_independent = "Independent descriptor"
        self.s1.save()
        qual = Qualification.objects.create(
            awarding_body=self.body, name="OSWE", short_name="OSWE"
        )
        QualificationSkill.objects.create(
            qualification=qual, skill=self.s1,
            suggested_rating=UserSkillRatings.CAN_DO_ALONE,
        )
        data = SkillDetailSerializer(self.s1, context=self._ctx()).data
        self.assertEqual(data["rating_desc_independent"], "Independent descriptor")
        self.assertEqual(len(data["evidenced_by"]), 1)
        self.assertEqual(
            data["evidenced_by"][0]["suggested_rating"], UserSkillRatings.CAN_DO_ALONE
        )

    def test_qualification_detail_exposes_skill_links(self):
        from jobtracker.api.v1.serializers.catalogue import (
            QualificationDetailSerializer,
        )

        qual = Qualification.objects.create(
            awarding_body=self.body, name="OSCP", short_name="OSCP"
        )
        QualificationSkill.objects.create(
            qualification=qual, skill=self.s1,
            suggested_rating=UserSkillRatings.SPECIALIST,
        )
        data = QualificationDetailSerializer(qual, context=self._ctx()).data
        self.assertEqual(len(data["skill_links"]), 1)
        self.assertEqual(
            data["skill_links"][0]["suggested_rating"], UserSkillRatings.SPECIALIST
        )

    def test_service_exposes_one_of_groups(self):
        from jobtracker.api.v1.serializers.catalogue import ServiceSerializer

        svc = Service.objects.create(name="Mobile Application Assessment")
        grp = svc.skill_requirement_groups.create(name="Mobile platform")
        grp.skills.add(self.s1, self.s2)
        data = ServiceSerializer(svc, context=self._ctx()).data
        self.assertEqual(len(data["skill_requirement_groups"]), 1)
        self.assertEqual(data["skill_requirement_groups"][0]["name"], "Mobile platform")
        self.assertEqual(len(data["skill_requirement_groups"][0]["skills"]), 2)
