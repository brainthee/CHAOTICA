"""The Visibility page for a job or phase (D10, Phase 8 of
docs/planning/unit_silos.md): exactly who can see it, and why."""

from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render

from ..job_visibility import can_view_job
from ..models import Job, Phase
from ..policy import PolicyContext
from ..silo import silos_enabled, unit_silo_key

__all__ = ["job_visibility_page", "phase_visibility_page", "can_audit_visibility"]


def can_audit_visibility(user, job):
    """Superusers, and people who manage the job's unit's members (who
    hand out the roles behind most of the answers)."""
    if not user.is_authenticated:
        return False
    if user.is_superuser and user.is_active:
        return True
    return bool(job.unit_id) and can_view_job(user, job) and user.has_perm(
        "jobtracker.manage_members", job.unit
    )


def _render(request, job, phase=None):
    from ..job_visibility import hidden_by_restricted_client

    if hidden_by_restricted_client(request.user, job):
        from django.http import Http404

        raise Http404  # a restricted client's job, as if it didn't exist
    if not can_audit_visibility(request.user, job):
        raise PermissionDenied
    rows = PolicyContext(request.user).explain(phase or job)
    context = {
        "job": job,
        "phase": phase,
        "openers": [r for r in rows if r["job_access"]],
        "viewers": [r for r in rows if not r["job_access"] and r["booking_details"]],
        "silos_enabled": silos_enabled(),
        "siloed": job.unit is not None and unit_silo_key(job.unit) != "open",
        "restricted_client": bool(job.client_id and job.client.is_restricted),
    }
    return render(request, "jobtracker/visibility.html", context)


def job_visibility_page(request, slug):
    job = get_object_or_404(Job.objects.select_related("unit__category", "client"), slug=slug)
    return _render(request, job)


def phase_visibility_page(request, job_slug, slug):
    phase = get_object_or_404(
        Phase.objects.select_related("job__unit__category", "job__client"),
        slug=slug,
        job__slug=job_slug,
    )
    return _render(request, phase.job, phase)
