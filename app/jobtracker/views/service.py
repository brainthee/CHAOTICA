from chaotica_utils.mixins import SecurePermissionRequiredMixin as PermissionRequiredMixin, ObjectActivityMixin
from django.views.generic.list import ListView
from django.views.generic.detail import DetailView
from django.views.generic.edit import CreateView, UpdateView, DeleteView
from django.urls import reverse_lazy
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.template import loader
from chaotica_utils.decorators import permission_required_or_403
from chaotica_utils.views import ChaoticaBaseView, ProtectedDeleteMixin
from ..models import Service, ServiceCategory
from ..enums import PhaseStatuses
from ..forms import ServiceCategoryForm, ServiceForm, ServiceSkillRequirementGroupFormSet
from ..mixins import PrefetchRelatedMixin
from ..selectors.catalogue import group_services, service_list_with_risk
from ..utils import phases_visible_to
import logging


logger = logging.getLogger(__name__)


class ServiceBaseView(PermissionRequiredMixin, ChaoticaBaseView):
    model = Service
    fields = "__all__"
    permission_required = "jobtracker.view_service"
    accept_global_perms = True
    return_403 = True

    def get_success_url(self):
        if "slug" in self.kwargs:
            slug = self.kwargs["slug"]
            return reverse_lazy("service_detail", kwargs={"slug": slug})
        else:
            return reverse_lazy("service_list")


class ServiceListView(ServiceBaseView, ListView):
    """Enhanced view to list services with core service focus and risk assessment"""

    def get_queryset(self):
        return service_list_with_risk()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Separate core and non-core services for better presentation
        services = list(context['service_list'].order_by("name"))
        context['core_services'] = [s for s in services if s.is_core]
        context['other_services'] = [s for s in services if not s.is_core]
        # One card per category (Uncategorised last). Empty categories are
        # listed too, so a new one is visible before services are moved in.
        groups = group_services(services)
        present = {cat.pk for cat, _ in groups if cat is not None}
        for cat in ServiceCategory.objects.exclude(pk__in=present):
            groups.append((cat, []))
        groups.sort(key=lambda g: (g[0] is None, g[0].order if g[0] else 0,
                                   g[0].name.lower() if g[0] else ""))
        context['service_groups'] = groups
        context['has_categories'] = any(cat is not None for cat, _ in groups)

        # Risk statistics
        core_at_risk = sum(1 for s in context['core_services'] if s.risk_score <= 1)
        context['risk_stats'] = {
            'total_core_services': len(context['core_services']),
            'core_at_risk': core_at_risk,
            'risk_percentage': round((core_at_risk / len(context['core_services']) * 100), 1) if context['core_services'] else 0
        }

        return context


class ServiceDetailView(
    ObjectActivityMixin, PrefetchRelatedMixin, ServiceBaseView, PermissionRequiredMixin, DetailView
):
    prefetch_related = [
        "owners",
        "skillsRequired",
        "skillsDesired",
        "qualificationsRequired",
        "qualificationsDesired",
    ]
    """View to list the details from one job.
    Use the 'job' variable in the template to access
    the specific job here and in the Views below"""

    permission_required = "jobtracker.view_service"
    accept_global_perms = True
    return_403 = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Users holding ALL qualifications required to deliver this service.
        context["users_with_required_quals"] = list(
            self.object.get_users_with_required_quals()
        )
        # Phases tab: summary, badges and lists all cover only the phases on
        # jobs the viewer can see (the lists load per bucket on demand).
        visible_phases = phases_visible_to(self.request.user, self.object.phases.all())
        cache_scope = "user{}".format(self.request.user.pk)
        # Same scoping for the performance figures (they listed every phase's
        # clients and hours to anyone who could view the service).
        context["performance_metrics"] = self.object.get_performance_metrics(
            phases=visible_phases, cache_scope=cache_scope
        )
        context["analytics"] = self.object.get_service_usage_analytics(
            phases=visible_phases,
            cache_scope=cache_scope,
        )
        # Day length for showing the summary hours as days (per-phase figures
        # use each client's own day length).
        from django.conf import settings
        context["hours_in_day"] = settings.DEFAULT_HOURS_IN_DAY
        # Scoping: templates available to attach, and whether the user can manage.
        from ..models import ScopingTemplate
        context["scoping_templates"] = ScopingTemplate.objects.filter(is_active=True)
        context["can_manage_scoping"] = self.request.user.has_perm(
            "jobtracker.manage_scoping"
        )
        # Activity: the service's own changes (incl. its skill groups, which
        # are recorded against it) plus its scoping template's.
        from chaotica_utils.audit import audit_events_for_many

        context["audit_events"] = audit_events_for_many(
            [self.object, self.object.scoping_template], self.request.user
        )
        return context


class ServiceGroupFormsetMixin:
    """Manages the 'one-of' skill requirement group inline formset alongside the
    main ServiceForm, for both create and update."""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if "group_formset" not in context:
            context["group_formset"] = ServiceSkillRequirementGroupFormSet(
                self.request.POST or None,
                instance=getattr(self, "object", None),
                prefix="groups",
            )
        return context

    def form_valid(self, form):
        from django.db import transaction
        from django.http import HttpResponseRedirect

        formset = self.get_context_data()["group_formset"]
        # Validate the rows before creating/updating the service, so an invalid
        # group can't leave an orphaned or half-saved record.
        if not formset.is_valid():
            return self.render_to_response(
                self.get_context_data(group_formset=formset)
            )
        with transaction.atomic():
            self.object = form.save()
            formset.instance = self.object
            formset.save()
        return HttpResponseRedirect(self.get_success_url())


class ServiceCreateView(
    ServiceGroupFormsetMixin, ServiceBaseView, PermissionRequiredMixin, CreateView
):
    form_class = ServiceForm
    fields = None

    permission_required = "jobtracker.add_service"
    accept_global_perms = True
    permission_object = Service
    return_403 = True


class ServiceUpdateView(
    ServiceGroupFormsetMixin, ServiceBaseView, PermissionRequiredMixin, UpdateView
):
    form_class = ServiceForm
    fields = None

    permission_required = "jobtracker.change_service"
    accept_global_perms = True
    return_403 = True


class ServiceDeleteView(ProtectedDeleteMixin, ServiceBaseView, PermissionRequiredMixin, DeleteView):
    """View to delete a service."""

    permission_required = "jobtracker.delete_service"
    accept_global_perms = True
    return_403 = True
    success_url = reverse_lazy("service_list")


SERVICE_PHASE_BUCKETS = {
    "active": PhaseStatuses.SERVICE_ACTIVE,
    "upcoming": PhaseStatuses.SERVICE_UPCOMING,
    "completed": PhaseStatuses.SERVICE_COMPLETED,
    "all": None,
}


@login_required
@permission_required_or_403(
    "jobtracker.view_service", (Service, "slug", "slug"), accept_global_perms=True
)
def service_phases_partial(request, slug, bucket):
    """One of the service page's Active / Upcoming / Completed / All phase
    lists, limited to phases on jobs the viewer can see."""
    if bucket not in SERVICE_PHASE_BUCKETS:
        raise Http404
    service = get_object_or_404(Service, slug=slug)
    phases = phases_visible_to(request.user, service.phases.all())
    statuses = SERVICE_PHASE_BUCKETS[bucket]
    if statuses is not None:
        phases = phases.filter(status__in=statuses)
    phases = phases.select_related(
        "job__client", "project_lead", "report_author"
    )
    html = loader.render_to_string(
        "partials/phase/phase_list_table.html",
        {"phases": phases, "no_schedule_bar": 1, "service_view": 1},
        request=request,
    )
    return JsonResponse({"html": html})


class ServiceCategoryBaseView(PermissionRequiredMixin, ChaoticaBaseView):
    model = ServiceCategory
    permission_required = "jobtracker.view_servicecategory"
    accept_global_perms = True
    return_403 = True

    def get_success_url(self):
        return reverse_lazy("servicecategory_detail", kwargs={"slug": self.object.slug})


class ServiceCategoryDetailView(ServiceCategoryBaseView, DetailView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        cat = self.object
        context["services"] = list(
            service_list_with_risk().filter(category=cat).order_by("name")
        )
        context["units"] = list(cat.units.all())
        context["owners"] = list(cat.owners.all())
        return context


class ServiceCategoryFormMixin:
    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs


class ServiceCategoryCreateView(ServiceCategoryFormMixin, ServiceCategoryBaseView, CreateView):
    form_class = ServiceCategoryForm
    permission_required = "jobtracker.add_servicecategory"
    permission_object = ServiceCategory


class ServiceCategoryUpdateView(ServiceCategoryFormMixin, ServiceCategoryBaseView, UpdateView):
    form_class = ServiceCategoryForm
    permission_required = "jobtracker.change_servicecategory"


class ServiceCategoryDeleteView(ServiceCategoryBaseView, DeleteView):
    """Delete a category; its services become Uncategorised (SET_NULL)."""

    permission_required = "jobtracker.delete_servicecategory"
    success_url = reverse_lazy("service_list")

    def get_success_url(self):
        return self.success_url

    def form_valid(self, form):
        from django.db import transaction

        # SET_NULL would be one bulk UPDATE, skipping Service.save (history +
        # cache clearing); uncategorise each service properly first.
        with transaction.atomic():
            for svc in self.object.services.all():
                svc.category = None
                svc.save()
            return super().form_valid(form)
