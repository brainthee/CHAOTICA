"""End-to-end coverage for the v4 taxonomy seed commands:
``load_skills_taxonomy`` (idempotent upsert + derived desired-qual links) and
``clear_skills_taxonomy`` (PROTECT-safe clean slate)."""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from jobtracker.enums import UserSkillRatings
from jobtracker.models import (
    AwardingBody,
    Qualification,
    Service,
    Skill,
    SkillCategory,
)


class LoadTaxonomyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("load_skills_taxonomy", stdout=StringIO(), stderr=StringIO())

    def test_counts_match_the_v4_tables(self):
        self.assertEqual(SkillCategory.objects.count(), 12)
        self.assertEqual(Skill.objects.count(), 86)
        self.assertEqual(Service.objects.count(), 31)
        self.assertEqual(AwardingBody.objects.count(), 16)
        self.assertEqual(Qualification.objects.count(), 74)

    def test_skill_has_rating_descriptors(self):
        skill = Skill.objects.get(name="Core Web Vulnerabilities")
        self.assertTrue(skill.rating_desc_support)
        self.assertTrue(skill.rating_desc_independent)
        self.assertTrue(skill.rating_desc_specialist)
        self.assertIn("SSRF", skill.description)

    def test_service_required_desired_and_one_of_group(self):
        web = Service.objects.get(name="Web Application Assessment")
        self.assertTrue(web.is_core)
        req = set(web.skillsRequired.values_list("name", flat=True))
        self.assertEqual(
            req, {"Core Web Vulnerabilities", "Authentication & Authorisation Testing"}
        )
        # The "≥1 code-review language" one-of group on the Code Review service.
        code = Service.objects.get(name="Code Review")
        groups = list(code.skill_requirement_groups.all())
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].skills.count(), 6)

    def test_qualification_skill_links_with_ratings(self):
        oscp = Qualification.objects.get(short_name="OSCP / OSCP+")
        links = {l.skill.name: l.suggested_rating for l in oscp.skill_links.all()}
        self.assertEqual(
            links["Vulnerability Scanning & Triage"], UserSkillRatings.CAN_DO_ALONE
        )
        # CCIM keeps the highest rating when a skill spans rating segments.
        ccim = Qualification.objects.get(short_name="CCIM")
        ccim_links = {l.skill.name: l.suggested_rating for l in ccim.skill_links.all()}
        self.assertEqual(
            ccim_links["Incident Response Management"], UserSkillRatings.SPECIALIST
        )

    def test_desired_quals_derived_required_is_empty(self):
        web = Service.objects.get(name="Web Application Assessment")
        # Never gated on quals.
        self.assertEqual(web.qualificationsRequired.count(), 0)
        # A web cert evidencing Core Web Vulns should land as desired.
        desired = set(web.qualificationsDesired.values_list("short_name", flat=True))
        self.assertIn("OSWE", desired)
        self.assertIn("BSCP", desired)

    def test_load_is_idempotent(self):
        call_command("load_skills_taxonomy", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(Skill.objects.count(), 86)
        self.assertEqual(Qualification.objects.count(), 74)
        # one-of groups replaced wholesale, not duplicated
        code = Service.objects.get(name="Code Review")
        self.assertEqual(code.skill_requirement_groups.count(), 1)


class ClearTaxonomyTests(TestCase):
    def test_clear_wipes_everything(self):
        call_command("load_skills_taxonomy", stdout=StringIO(), stderr=StringIO())
        self.assertGreater(Skill.objects.count(), 0)
        call_command(
            "clear_skills_taxonomy", noinput=True, stdout=StringIO(), stderr=StringIO()
        )
        self.assertEqual(Skill.objects.count(), 0)
        self.assertEqual(SkillCategory.objects.count(), 0)
        self.assertEqual(Qualification.objects.count(), 0)
        self.assertEqual(AwardingBody.objects.count(), 0)
        # No phases in this test, so all services are deletable.
        self.assertEqual(Service.objects.count(), 0)
