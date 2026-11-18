"""Wipe the skills/services/qualifications taxonomy for a clean-slate reseed.

Deletes, in a PROTECT-safe order:
  * SkillRatingSuggestion   (per-user rating suggestions)
  * QualificationRecord     (per-user awarded quals — PROTECTs Qualification)
  * UserSkill               (per-user skill ratings)
  * QualificationSkill      (qual -> skill links)
  * Qualification           (now unreferenced)
  * AwardingBody            (now unreferenced)
  * ServiceSkillRequirementGroup + every Service taxonomy M2M link
  * Skill, SkillCategory

Services are the one piece of operational data here: ``Phase.service`` is a
PROTECT FK, so a service a phase depends on cannot be deleted without breaking
job history. This command therefore UNLINKS every service's taxonomy M2M
(skills/quals/groups) and deletes only the service rows no phase references.
``load_skills_taxonomy`` re-links services by name afterwards, so in-use
services are repopulated on the next load without losing their phase links.

Destructive and irreversible. Requires an explicit confirmation (type the
phrase, or pass --noinput). Intended for dev/seed instances only.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from jobtracker.models import (
    AwardingBody,
    Qualification,
    QualificationRecord,
    QualificationSkill,
    Service,
    Skill,
    SkillCategory,
    UserSkill,
)
from jobtracker.models.service import ServiceSkillRequirementGroup
from jobtracker.models.skill import SkillRatingSuggestion

CONFIRM = "wipe taxonomy"


class Command(BaseCommand):
    help = "Delete the skills/services/qualifications taxonomy + ratings/suggestions."

    def add_arguments(self, parser):
        parser.add_argument(
            "--noinput",
            action="store_true",
            help="Skip the interactive confirmation prompt.",
        )

    @transaction.atomic
    def handle(self, *args, **opts):
        counts = {
            "suggestions": SkillRatingSuggestion.objects.count(),
            "qualification records": QualificationRecord.objects.count(),
            "user skill ratings": UserSkill.objects.count(),
            "qualifications": Qualification.objects.count(),
            "awarding bodies": AwardingBody.objects.count(),
            "services": Service.objects.count(),
            "skills": Skill.objects.count(),
            "skill categories": SkillCategory.objects.count(),
        }
        self.stdout.write(self.style.WARNING("This will delete / unlink:"))
        for label, n in counts.items():
            self.stdout.write(f"  - {n} {label}")

        if not opts["noinput"]:
            answer = input(f'\nType "{CONFIRM}" to confirm: ').strip()
            if answer != CONFIRM:
                raise CommandError("Aborted — confirmation phrase did not match.")

        # PROTECT-safe teardown order.
        SkillRatingSuggestion.objects.all().delete()
        QualificationRecord.objects.all().delete()
        UserSkill.objects.all().delete()
        QualificationSkill.objects.all().delete()
        Qualification.objects.all().delete()
        AwardingBody.objects.all().delete()

        # Services: unlink taxonomy M2M everywhere, delete rows no phase uses.
        ServiceSkillRequirementGroup.objects.all().delete()
        kept_in_use = 0
        for service in Service.objects.all():
            service.skillsRequired.clear()
            service.skillsDesired.clear()
            service.qualificationsRequired.clear()
            service.qualificationsDesired.clear()
            if service.phases.exists():
                kept_in_use += 1
            else:
                service.delete()

        Skill.objects.all().delete()
        SkillCategory.objects.all().delete()

        msg = "Taxonomy cleared."
        if kept_in_use:
            msg += (
                f" {kept_in_use} service(s) kept (referenced by phases) — their "
                "taxonomy links were unlinked and will be restored on reload."
            )
        self.stdout.write(self.style.SUCCESS(msg))
