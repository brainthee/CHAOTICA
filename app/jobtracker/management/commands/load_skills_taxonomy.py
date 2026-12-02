"""Load the v4 skills/services/qualifications taxonomy into a dev instance.

Reads ``jobtracker/fixtures/skills_taxonomy_v4.json`` (generated from the v4
HTML by ``chaotica_scripts/generate_skills_seed.py``) and upserts the whole
taxonomy. Safe to re-run — everything is keyed on natural names, so a second
run updates in place rather than duplicating.

What it loads:
  * Skill categories and skills (incl. the 3 per-level rating descriptors).
  * Services, with required/desired skills (M2M) and the "one-of" requirement
    groups (iOS-or-Android, ≥1 code-review language).
  * Service categories and each service's category, from
    ``service_categories_v4.json`` (kept separate because the taxonomy JSON is
    regenerated from the HTML). A category already set on a service by hand is
    only overwritten if the fixture names that service.
  * Awarding bodies and qualifications, with QualificationSkill links at the
    suggested rating.
  * DERIVED: each service's ``qualificationsDesired`` — every qualification
    that evidences at least one of the service's required OR desired skills
    (including one-of group skills). ``qualificationsRequired`` is left empty:
    services are never gated on qualifications.

Run ``clear_skills_taxonomy`` first for a true clean slate; this command on its
own is additive/idempotent and never deletes.
"""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from jobtracker.models import (
    AwardingBody,
    Qualification,
    QualificationSkill,
    Service,
    ServiceCategory,
    Skill,
    SkillCategory,
)

DEFAULT_FIXTURE = (
    Path(__file__).resolve().parents[2] / "fixtures" / "skills_taxonomy_v4.json"
)
DEFAULT_CATEGORY_FIXTURE = (
    Path(__file__).resolve().parents[2] / "fixtures" / "service_categories_v4.json"
)


class Command(BaseCommand):
    help = "Load the v4 skills/services/qualifications taxonomy from JSON."

    def add_arguments(self, parser):
        parser.add_argument(
            "--file",
            default=str(DEFAULT_FIXTURE),
            help="Path to the taxonomy JSON (default: bundled v4 fixture).",
        )
        parser.add_argument(
            "--categories-file",
            default=str(DEFAULT_CATEGORY_FIXTURE),
            help="Path to the service-categories JSON (default: bundled v4 "
            "fixture). Pass an empty string to skip categories.",
        )

    @transaction.atomic
    def handle(self, *args, **opts):
        path = Path(opts["file"])
        if not path.exists():
            raise CommandError(f"Fixture not found: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))

        skills_by_name = self._load_skills(data["categories"])
        self._load_services(data["services"], skills_by_name)
        n_categories = 0
        if opts.get("categories_file"):
            cat_path = Path(opts["categories_file"])
            if not cat_path.exists():
                raise CommandError(f"Category fixture not found: {cat_path}")
            cat_data = json.loads(cat_path.read_text(encoding="utf-8"))
            n_categories = self._load_service_categories(cat_data["service_categories"])
        quals_by_code = self._load_qualifications(
            data["awarding_bodies"], data["qualifications"], skills_by_name
        )
        self._derive_service_qualifications()

        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded {len(skills_by_name)} skills, "
                f"{Service.objects.count()} services "
                f"({n_categories} categories), "
                f"{len(quals_by_code)} qualifications."
            )
        )

    # -- skills ---------------------------------------------------------------
    def _load_skills(self, categories):
        skills_by_name = {}
        for cat in categories:
            category, _ = SkillCategory.objects.get_or_create(name=cat["name"])
            for s in cat["skills"]:
                skill, _ = Skill.objects.update_or_create(
                    category=category,
                    name=s["name"],
                    defaults={
                        "description": s.get("description", ""),
                        "rating_desc_support": s.get("rating_desc_support", ""),
                        "rating_desc_independent": s.get("rating_desc_independent", ""),
                        "rating_desc_specialist": s.get("rating_desc_specialist", ""),
                    },
                )
                skills_by_name[s["name"]] = skill
        return skills_by_name

    def _skills(self, names, skills_by_name):
        out = []
        for n in names:
            skill = skills_by_name.get(n)
            if skill is None:
                self.stderr.write(f"  ! unknown skill referenced: {n!r}")
            else:
                out.append(skill)
        return out

    # -- services -------------------------------------------------------------
    def _load_services(self, services, skills_by_name):
        for svc in services:
            service, _ = Service.objects.update_or_create(
                name=svc["name"], defaults={"is_core": svc.get("is_core", False)}
            )
            service.skillsRequired.set(self._skills(svc["required"], skills_by_name))
            service.skillsDesired.set(self._skills(svc["desired"], skills_by_name))
            # Replace one-of groups wholesale so a re-run stays idempotent.
            service.skill_requirement_groups.all().delete()
            for grp in svc.get("one_of_groups", []):
                group = service.skill_requirement_groups.create(name=grp["name"])
                group.skills.set(self._skills(grp["skills"], skills_by_name))

    # -- service categories ---------------------------------------------------
    def _load_service_categories(self, categories):
        for c in categories:
            cat, _ = ServiceCategory.objects.update_or_create(
                name=c["name"],
                defaults={
                    "description": c.get("description", ""),
                    "icon": c.get("icon", ""),
                    "colour": c.get("colour", ""),
                    "order": c.get("order", 0),
                },
            )
            for name in c.get("services", []):
                svc = Service.objects.filter(name=name).first()
                if svc is None:
                    self.stderr.write(f"  ! unknown service in categories: {name!r}")
                elif svc.category_id != cat.pk:
                    svc.category = cat
                    svc.save()
        return len(categories)

    # -- qualifications -------------------------------------------------------
    def _load_qualifications(self, bodies, qualifications, skills_by_name):
        for b in bodies:
            AwardingBody.objects.get_or_create(name=b["name"])
        quals_by_code = {}
        for q in qualifications:
            body = AwardingBody.objects.get(name=q["awarding_body"])
            qual, _ = Qualification.objects.update_or_create(
                short_name=q["short_name"],
                awarding_body=body,
                defaults={"name": q.get("name") or q["short_name"]},
            )
            qual.skill_links.all().delete()
            for link in q["skill_links"]:
                skill = skills_by_name.get(link["skill"])
                if skill is None:
                    self.stderr.write(f"  ! {q['short_name']}: unknown skill {link['skill']!r}")
                    continue
                QualificationSkill.objects.create(
                    qualification=qual,
                    skill=skill,
                    suggested_rating=link["suggested_rating"],
                )
            quals_by_code[q["short_name"]] = qual
        return quals_by_code

    # -- derived service <- desired qualifications ----------------------------
    def _derive_service_qualifications(self):
        """A qual is 'desired' on a service when it evidences >=1 of the
        service's required OR desired skills (incl. one-of group skills).
        Services are never gated on quals, so qualificationsRequired is cleared.
        """
        # skill pk -> set of qual pks that evidence it
        quals_for_skill = {}
        for qs in QualificationSkill.objects.values_list("skill_id", "qualification_id"):
            quals_for_skill.setdefault(qs[0], set()).add(qs[1])

        for service in Service.objects.all().prefetch_related(
            "skillsRequired", "skillsDesired", "skill_requirement_groups__skills"
        ):
            skill_pks = set()
            skill_pks.update(service.skillsRequired.values_list("pk", flat=True))
            skill_pks.update(service.skillsDesired.values_list("pk", flat=True))
            for grp in service.skill_requirement_groups.all():
                skill_pks.update(grp.skills.values_list("pk", flat=True))

            desired_qual_pks = set()
            for pk in skill_pks:
                desired_qual_pks.update(quals_for_skill.get(pk, ()))

            service.qualificationsRequired.clear()
            service.qualificationsDesired.set(desired_qual_pks)
