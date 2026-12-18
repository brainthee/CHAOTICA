"""Service Activity tab: every change to the service, its skill lists and
groups, and its scoping template, readable."""

from django.test import Client as HttpClient, TestCase
from django.urls import reverse

from chaotica_utils.models import AuditEvent, User
from jobtracker.models import (
    ScopingField,
    ScopingTemplate,
    Service,
    ServiceCategory,
    ServiceSkillRequirementGroup,
    Skill,
    SkillCategory,
)


class ServiceActivityTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(email="admin-sa@test.com", password="pw")
        self.cat_a = ServiceCategory.objects.create(name="Cat A")
        self.cat_b = ServiceCategory.objects.create(name="Cat B")
        self.service = Service.objects.create(name="Web App Test", category=self.cat_a)
        skill_cat = SkillCategory.objects.create(name="SC")
        self.ios = Skill.objects.create(name="iOS", category=skill_cat)
        self.android = Skill.objects.create(name="Android", category=skill_cat)
        self.http = HttpClient(HTTP_HOST="localhost")
        self.http.force_login(self.admin)

    def _events(self):
        resp = self.http.get(reverse("service_detail", kwargs={"slug": self.service.slug}))
        self.assertEqual(resp.status_code, 200)
        return list(resp.context["audit_events"]), resp

    def test_fk_change_is_readable(self):
        self.service.category = self.cat_b
        self.service.save()
        events, resp = self._events()
        update = next(e for e in events if e.verb == "update")
        self.assertEqual(update.changes["Category"], ["Cat A", "Cat B"])

    def test_skill_lists_recorded_by_name(self):
        self.service.skillsRequired.add(self.ios)
        events, resp = self._events()
        added = next(e for e in events if e.verb == "assign")
        self.assertEqual(added.changes, {"Skills required": {"added": [str(self.ios)]}})
        self.assertContains(resp, "Skills required")

    def test_requirement_group_changes_show_on_service(self):
        group = ServiceSkillRequirementGroup.objects.create(service=self.service, name="Mobile")
        group.skills.add(self.ios, self.android)
        group.name = "Mobile platform"
        group.save()
        group.delete()
        events, resp = self._events()
        messages = [e.message for e in events]
        self.assertTrue(any("'Mobile' added" in m for m in messages), messages)
        self.assertTrue(any("added on" in m and "Mobile" in m for m in messages), messages)
        self.assertTrue(any("'Mobile platform' updated" in m for m in messages), messages)
        self.assertTrue(any("'Mobile platform' removed" in m for m in messages), messages)

    def test_scoping_template_and_fields_show_on_service(self):
        template = ScopingTemplate.objects.create(name="Web scoping")
        self.service.scoping_template = template
        self.service.save()
        field = ScopingField.objects.create(template=template, label="Pages")
        field.label = "Page count"
        field.save()
        template.name = "Web scoping v2"
        template.save()
        events, resp = self._events()
        messages = [e.message for e in events]
        self.assertTrue(any("'Pages' added" in m for m in messages), messages)
        self.assertTrue(any("'Page count' updated" in m for m in messages), messages)
        self.assertTrue(any("Web scoping v2" in m for m in messages), messages)
        attach = next(e for e in events if "Scoping template" in (e.changes or {}))
        self.assertEqual(attach.changes["Scoping template"][1], "Web scoping")

    def test_other_services_template_not_shown(self):
        other = ScopingTemplate.objects.create(name="Unrelated")
        other.name = "Unrelated 2"
        other.save()
        events, _ = self._events()
        self.assertFalse(any("Unrelated" in e.message for e in events))
        self.assertTrue(AuditEvent.objects.filter(message__contains="Unrelated").exists())
