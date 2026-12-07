import re

from django.http import JsonResponse
from django.db.models import Q
from ..policy import PolicyContext
from django.db.models.functions import Lower
from django_select2.views import AutoResponseView
from django.contrib.auth.mixins import LoginRequiredMixin
from guardian.shortcuts import get_objects_for_user

from ..models import Skill, Team, Service, OrganisationalUnit, OrganisationalUnitRole, Client, Project, Job, BillingCode, Phase


SEARCH_REGEX = r'.*{}.*'
        

################################################
## Job Autocompletes
################################################


class JobBillingCodeAutocomplete(AutoResponseView):
    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        job_slug = request.GET.get('slug', None)
        self.page_size = int(request.GET.get('page_size', 20))
        self.page = int(request.GET.get('page', 1))

        if not job_slug:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        try:
            job = Job.objects.get(slug=job_slug)
        except Job.DoesNotExist:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Only expose codes if the user can actually view this job (its unit).
        if not request.user.is_superuser:
            units = get_objects_for_user(
                request.user, "jobtracker.can_view_jobs", klass=OrganisationalUnit
            )
            if job.unit_id not in set(units.values_list("id", flat=True)):
                return JsonResponse({'results': [], 'pagination': {'more': False}})

        qs = BillingCode.objects.filter(
            Q(client=job.client) | Q(client__isnull=True)
        ).filter(is_closed=False)

        if self.term:
            qs = qs.filter(code__istartswith=self.term)

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size

        results = []
        for bc in qs[start:end]:
            results.append({
                'id': bc.pk,
                'text': bc.get_html_label() if hasattr(bc, 'get_html_label') else str(bc),
            })

        has_more = qs.count() > end

        return JsonResponse({
            'results': results,
            'pagination': {'more': has_more}
        })


class BillingCodeAutocomplete(LoginRequiredMixin, AutoResponseView):
    """AJAX source for the billing-code select2 in the assign modals.

    Permission-faithful: results come from :meth:`BillingCodeManager.for_user`
    (superuser sees all; others see client-less codes plus codes whose client
    has a job in a unit they can view). An optional ``client`` GET param merely
    *narrows* the list to that client (plus client-less) for relevance — it is
    not a security boundary, so a forged pk can never widen what ``for_user``
    already allows.
    """

    def get(self, request, *args, **kwargs):
        term = request.GET.get("term", "")
        page = int(request.GET.get("page", 1))
        page_size = int(request.GET.get("page_size", 20))

        qs = BillingCode.objects.for_user(request.user).filter(is_closed=False)

        client_id = request.GET.get("client")
        if client_id:
            qs = qs.filter(Q(client_id=client_id) | Q(client__isnull=True))

        if term:
            qs = qs.filter(code__iregex=SEARCH_REGEX.format(re.escape(term)))

        start = (page - 1) * page_size
        end = start + page_size

        results = []
        for bc in qs.select_related("client")[start:end]:
            text = bc.code if not bc.client else f"{bc.code} — {bc.client}"
            results.append({"id": bc.pk, "text": text})

        return JsonResponse(
            {"results": results, "pagination": {"more": qs.count() > end}}
        )


class JobAutocomplete(AutoResponseView):
    def get(self, request, *args, **kwargs):
        # Don't forget to filter out results depending on the visitor !
        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        self.page_size = int(request.GET.get('page_size', 20))
        self.page = int(request.GET.get('page', 1))

        units_with_job_perms = get_objects_for_user(
            request.user, "jobtracker.can_view_jobs", OrganisationalUnit
        )

        qs = Job.objects.filter(
            unit__in=units_with_job_perms,
        )
        if self.term:
            qs = qs.filter(
                Q(title__iregex=SEARCH_REGEX.format(re.escape(self.term)))
                | Q(slug__iregex=SEARCH_REGEX.format(re.escape(self.term)))
                | Q(id__iregex=SEARCH_REGEX.format(re.escape(self.term))),
            )

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size

        results = []
        for job in qs[start:end]:
            results.append({
                'id': job.pk,
                'text': str(job),
            })

        has_more = qs.count() > end

        return JsonResponse({
            'results': results,
            'pagination': {'more': has_more}
        })


class PhaseAutocomplete(AutoResponseView):
    def get(self, request, *args, **kwargs):
        # Don't forget to filter out results depending on the visitor !
        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        self.page_size = int(request.GET.get('page_size', 20))
        self.page = int(request.GET.get('page', 1))

        qs = Phase.objects.phases_with_unit_permission(
            request.user, "jobtracker.can_view_jobs"
        )
        if self.term:
            qs = qs.filter(
                Q(title__iregex=SEARCH_REGEX.format(re.escape(self.term)))
                | Q(phase_id__iregex=SEARCH_REGEX.format(re.escape(self.term)))
                | Q(job__id__iregex=SEARCH_REGEX.format(re.escape(self.term)))
            )

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size

        results = []
        for phase in qs[start:end]:
            results.append({
                'id': phase.pk,
                'text': str(phase),
            })

        has_more = qs.count() > end

        return JsonResponse({
            'results': results,
            'pagination': {'more': has_more}
        })


class ProjectAutocomplete(AutoResponseView):
    def get(self, request, *args, **kwargs):
        # Don't forget to filter out results depending on the visitor !
        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        self.page_size = int(request.GET.get('page_size', 20))
        self.page = int(request.GET.get('page', 1))

        # The projects the visitor may see (the project list / API rule).
        qs = PolicyContext(request.user).scope("project.view", Project.objects.all()).order_by('-id')
        if self.term:
            qs = qs.filter(
                Q(title__iregex=SEARCH_REGEX.format(re.escape(self.term))) |
                Q(id__iregex=SEARCH_REGEX.format(re.escape(self.term)))
            )

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size

        results = []
        for project in qs[start:end]:
            results.append({
                'id': project.pk,
                'text': str(project),
            })

        has_more = qs.count() > end

        return JsonResponse({
            'results': results,
            'pagination': {'more': has_more}
        })
        

class SkillAutocomplete(LoginRequiredMixin, AutoResponseView):
    """
    Autocomplete view for Skills with case-insensitive search.
    Searches both skill name and category name.
    """

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        self.page_size = int(request.GET.get('page_size', 20))
        self.page = int(request.GET.get('page', 1))

        # Get base queryset with prefetch
        qs = Skill.objects.all().prefetch_related("category")

        # Apply case-insensitive search using iregex for MySQL compatibility
        if self.term:
            qs = qs.filter(
                Q(name__iregex=SEARCH_REGEX.format(re.escape(self.term))) |
                Q(category__name__iregex=SEARCH_REGEX.format(re.escape(self.term)))
            )

        # Order by category name then skill name, alphabetically (case-insensitive
        # so it holds under prod's binary collation too).
        qs = qs.order_by(Lower("category__name"), Lower("name"))

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size

        results = []
        for skill in qs[start:end]:
            results.append({
                'id': skill.pk,
                'text': f"{skill.category.name} - {skill.name}",
            })

        has_more = qs.count() > end

        return JsonResponse({
            'results': results,
            'pagination': {'more': has_more}
        })


class TeamAutocomplete(LoginRequiredMixin, AutoResponseView):
    """
    Autocomplete view for Teams with case-insensitive search.
    """

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        self.page_size = int(request.GET.get('page_size', 20))
        self.page = int(request.GET.get('page', 1))

        # Get base queryset
        qs = Team.objects.all().order_by("name")

        # Apply case-insensitive search
        if self.term:
            qs = qs.filter(name__iregex=SEARCH_REGEX.format(re.escape(self.term)))

        # Order by name
        qs = qs.order_by('name')

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size

        results = []
        for team in qs[start:end]:
            results.append({
                'id': team.pk,
                'text': team.name,
            })

        has_more = qs.count() > end

        return JsonResponse({
            'results': results,
            'pagination': {'more': has_more}
        })


class ServiceAutocomplete(LoginRequiredMixin, AutoResponseView):
    """Autocomplete for Services (case-insensitive), grouped by category.

    Optional ``unit`` (forwarded from the job form's unit field) lists that
    unit's categories first and applies the category restriction setting;
    optional ``category`` narrows to one category.
    """

    def get(self, request, *args, **kwargs):
        from django.db.models import Case, IntegerField, Value, When
        from ..selectors.catalogue import UNCATEGORISED_LABEL, services_for_unit

        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'more': False, 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        try:
            self.page_size = max(1, min(int(request.GET.get('page_size', 20)), 100))
            self.page = max(1, int(request.GET.get('page', 1)))
        except ValueError:
            self.page_size, self.page = 20, 1

        # Check user permissions for services
        qs = get_objects_for_user(request.user, "jobtracker.view_service", Service)

        unit = None
        unit_id = request.GET.get('unit')
        if unit_id and unit_id.isdigit():
            unit = OrganisationalUnit.objects.filter(pk=unit_id).first()
        qs = services_for_unit(qs, unit)

        category = request.GET.get('category')
        if category and category.isdigit():
            qs = qs.filter(category_id=category)

        # Apply case-insensitive search
        if self.term:
            qs = qs.filter(name__iregex=SEARCH_REGEX.format(re.escape(self.term)))

        # Same order as the grouped pickers: the unit's categories first, then
        # by category order/name, Uncategorised last.
        unit_cats = list(unit.service_categories.values_list('pk', flat=True)) if unit else []
        qs = qs.select_related('category').annotate(
            _grp=Case(
                When(category__isnull=True, then=Value(2)),
                When(category__in=unit_cats, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        ).order_by('_grp', 'category__order', Lower('category__name'), Lower('name'))

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size
        page = list(qs[start:end])
        has_more = qs.count() > end

        # select2 optgroups: {text, children}. A group split across pages is
        # simply repeated on the next page. Flat when nothing is categorised.
        if all(s.category_id is None for s in page) and not qs.filter(category__isnull=False).exists():
            results = [{'id': s.pk, 'text': s.name} for s in page]
        else:
            results = []
            for s in page:
                label = s.category.name if s.category_id else UNCATEGORISED_LABEL
                if not results or results[-1]['text'] != label:
                    results.append({'text': label, 'children': []})
                results[-1]['children'].append({'id': s.pk, 'text': s.name})

        # ``more`` is what django-select2's JS reads; ``pagination.more`` is
        # select2's own default shape. Send both.
        return JsonResponse({
            'results': results,
            'more': has_more,
            'pagination': {'more': has_more}
        })


class OrganisationalUnitAutocomplete(LoginRequiredMixin, AutoResponseView):
    """
    Autocomplete view for Organisational Units with case-insensitive search.
    """

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        self.page_size = int(request.GET.get('page_size', 20))
        self.page = int(request.GET.get('page', 1))

        # Get base queryset
        qs = OrganisationalUnit.objects.all()

        # Apply case-insensitive search
        if self.term:
            qs = qs.filter(name__iregex=SEARCH_REGEX.format(re.escape(self.term)))

        # Order by name
        qs = qs.order_by('name')

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size

        results = []
        for unit in qs[start:end]:
            results.append({
                'id': unit.pk,
                'text': unit.name,
            })

        has_more = qs.count() > end

        return JsonResponse({
            'results': results,
            'pagination': {'more': has_more}
        })


class OrganisationalUnitRoleAutocomplete(LoginRequiredMixin, AutoResponseView):
    """
    Autocomplete view for Organisational Unit Roles with case-insensitive search.
    """

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        self.page_size = int(request.GET.get('page_size', 20))
        self.page = int(request.GET.get('page', 1))

        # Get base queryset
        qs = OrganisationalUnitRole.objects.all()

        # Apply case-insensitive search
        if self.term:
            qs = qs.filter(name__iregex=SEARCH_REGEX.format(re.escape(self.term)))

        # Order by name
        qs = qs.order_by('name')

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size

        results = []
        for role in qs[start:end]:
            results.append({
                'id': role.pk,
                'text': role.name,
            })

        has_more = qs.count() > end

        return JsonResponse({
            'results': results,
            'pagination': {'more': has_more}
        })


class ClientAutocomplete(LoginRequiredMixin, AutoResponseView):
    """
    Autocomplete view for Clients with case-insensitive search.
    Searches both name and short_name fields.
    """

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'results': [], 'pagination': {'more': False}})

        # Get parameters
        self.term = request.GET.get('term', '')
        self.page_size = int(request.GET.get('page_size', 20))
        self.page = int(request.GET.get('page', 1))

        # Check user permissions for clients and filter for onboarded users
        qs = get_objects_for_user(request.user, "jobtracker.view_client", Client)
        # qs = qs.filter(onboarded_users__isnull=False).distinct()

        # Apply case-insensitive search
        if self.term:
            qs = qs.filter(
                Q(name__iregex=SEARCH_REGEX.format(re.escape(self.term))) |
                Q(short_name__iregex=SEARCH_REGEX.format(re.escape(self.term)))
            )

        # Order by name
        qs = qs.order_by('name')

        # Pagination
        start = (self.page - 1) * self.page_size
        end = start + self.page_size

        results = []
        for client in qs[start:end]:
            display_name = client.name
            if client.short_name and client.short_name != client.name:
                display_name = f"{client.name} ({client.short_name})"

            results.append({
                'id': client.pk,
                'text': display_name,
            })

        has_more = qs.count() > end

        return JsonResponse({
            'results': results,
            'pagination': {'more': has_more}
        })
