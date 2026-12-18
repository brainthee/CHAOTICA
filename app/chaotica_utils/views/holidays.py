from chaotica_utils.mixins import (
    SecurePermissionRequiredMixin as PermissionRequiredMixin,
)
from chaotica_utils.decorators import permission_required_or_403
from django.views.generic.list import ListView
from django.template import loader
from django.views.generic.detail import DetailView
from django.views.generic.edit import CreateView, UpdateView, DeleteView
from django.urls import reverse_lazy
from chaotica_utils.views import log_system_activity, ChaoticaBaseView, ProtectedDeleteMixin
from ..models import Holiday
from ..forms.common import HolidayForm, HolidayImportLibForm
import logging
from django.contrib.auth.decorators import login_required
from django.contrib.admin.views.decorators import staff_member_required
from django.views.decorators.http import (
    require_safe,
)
from django.http import (
    HttpResponse,
    JsonResponse,
)
import holidays
from django_countries import countries
from django.utils import timezone
from django.contrib import messages

logger = logging.getLogger(__name__)
from django.shortcuts import get_object_or_404


class HolidayBaseView(PermissionRequiredMixin, ChaoticaBaseView):
    model = Holiday
    fields = "__all__"
    permission_required = "chaotica_utils.view_holiday"
    accept_global_perms = True
    return_403 = True

    def get_context_data(self, **kwargs):
        context = super(HolidayBaseView, self).get_context_data(**kwargs)
        return context

    def get_success_url(self):
        if "pk" in self.kwargs:
            pk = self.kwargs["pk"]
            return reverse_lazy("holiday_detail", kwargs={"pk": pk})
        else:
            return reverse_lazy("holiday_list")


class HolidayListView(HolidayBaseView, ListView):
    """View to list all jobs.
    Use the 'job_list' variable in the template
    to access all job objects"""


class HolidayDetailView(HolidayBaseView, PermissionRequiredMixin, DetailView):
    """View to list the details from one job.
    Use the 'job' variable in the template to access
    the specific job here and in the Views below"""

    permission_required = "chaotica_utils.view_holiday"
    accept_global_perms = True
    return_403 = True


@permission_required_or_403("chaotica_utils.add_holiday")
def holiday_create(request):
    data = dict()
    if request.method == "POST":
        form = HolidayForm(request.POST)
        if form.is_valid():
            holiday = form.save()
            log_system_activity(
                holiday,
                "{user} added {holiday}.".format(
                    user=request.user,
                    holiday=holiday,
                ),
                author=request.user,
            )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        # Send the modal
        form = HolidayForm()

    context = {"holiday_form": form}
    data["html_form"] = loader.render_to_string(
        "modals/holiday_form.html", context, request=request
    )
    return JsonResponse(data)


@permission_required_or_403("chaotica_utils.change_holiday")
def holiday_edit(request, pk):
    holiday = get_object_or_404(Holiday, pk=pk)
    data = dict()
    if request.method == "POST":
        form = HolidayForm(request.POST, instance=holiday)
        if form.is_valid():
            holiday = form.save()
            log_system_activity(
                holiday,
                "{user} changed {holiday}.".format(
                    user=request.user,
                    holiday=holiday,
                ),
                author=request.user,
            )
            data["form_is_valid"] = True
        else:
            data["form_is_valid"] = False
            data["form_errors"] = form.errors
    else:
        # Send the modal
        form = HolidayForm(instance=holiday)

    context = {"holiday_form": form, "holiday": holiday}
    data["html_form"] = loader.render_to_string(
        "modals/holiday_form.html", context, request=request
    )
    return JsonResponse(data)


@permission_required_or_403("chaotica_utils.delete_holiday")
def holiday_delete(request, pk):
    holiday = get_object_or_404(Holiday, pk=pk)
    data = dict()
    if request.method == "POST":
        holiday.delete()
        data["form_is_valid"] = True

    context = {"holiday": holiday}
    data["html_form"] = loader.render_to_string(
        "modals/holiday_delete.html", context, request=request
    )
    return JsonResponse(data)


def _holiday_candidates(country, years):
    """Public holidays the ``holidays`` library knows for ``country``.

    Returns a list of dicts sorted by date: ``date``, ``reason``, ``subdivs``
    (empty for a national holiday, else the regions it applies to),
    ``national`` and ``exists`` (already stored for this country), plus a
    stable ``key`` used by the preview checkboxes.
    """
    found = {}

    def _add(dates, subdiv):
        for day, reason in dates.items():
            entry = found.setdefault(
                (day, reason), {"date": day, "reason": reason, "subdivs": [], "national": False}
            )
            if subdiv is None:
                entry["national"] = True
            elif subdiv not in entry["subdivs"]:
                entry["subdivs"].append(subdiv)

    _add(holidays.country_holidays(country, years=years), None)
    for subdiv in holidays.country_holidays(country).subdivisions:
        _add(holidays.country_holidays(country, subdiv=subdiv, years=years), subdiv)

    existing = set(
        Holiday.objects.filter(country=country, date__year__in=years).values_list(
            "date", "reason"
        )
    )
    out = []
    for entry in found.values():
        if entry["national"]:
            # A national holiday also shows under every region: not regional.
            entry["subdivs"] = []
        entry["subdivs"].sort()
        entry["exists"] = (entry["date"], entry["reason"]) in existing
        entry["key"] = "{}::{}".format(entry["date"].isoformat(), entry["reason"])
        out.append(entry)
    out.sort(key=lambda e: (e["date"], e["reason"]))
    return out


@permission_required_or_403("chaotica_utils.add_holiday")
def holiday_import_lib(request):
    """Auto-add a country's public holidays in two steps.

    1. Pick a country -> a preview lists every holiday for this year and next,
       with national ones ticked and regional ones (which would apply to the
       whole country) unticked.
    2. Confirm -> only the ticked holidays are created.
    """
    data = {"form_is_valid": False}
    today = timezone.localdate()
    years = [today.year, today.year + 1]
    form = HolidayImportLibForm(request.POST or None)
    template = "modals/holiday_import_lib.html"
    context = {"form": form}

    if request.method == "POST" and form.is_valid():
        country = form.cleaned_data["country"]
        try:
            candidates = _holiday_candidates(country, years)
        except (NotImplementedError, KeyError) as ex:
            form.add_error("country", "No holiday data is available for this country.")
            logger.info("Holiday import: no data for %s (%s)", country, ex)
        else:
            if request.POST.get("step") == "confirm":
                picked = set(request.POST.getlist("pick"))
                created = 0
                for entry in candidates:
                    if entry["key"] not in picked or entry["exists"]:
                        continue
                    Holiday.objects.create(
                        date=entry["date"],
                        country=country,
                        reason=entry["reason"],
                        subdivs=entry["subdivs"],
                    )
                    created += 1
                if created:
                    messages.success(
                        request,
                        "Added {} holiday(s) for {}.".format(created, countries.name(country)),
                    )
                else:
                    messages.info(request, "No holidays were ticked, so none were added.")
                data["form_is_valid"] = True
                return JsonResponse(data)
            template = "modals/holiday_import_preview.html"
            context = {
                "country": country,
                "country_name": countries.name(country),
                "candidates": candidates,
                "years": years,
                "new_count": sum(1 for c in candidates if not c["exists"]),
            }

    data["html_form"] = loader.render_to_string(template, context, request=request)
    return JsonResponse(data)


class HolidayCreateView(HolidayBaseView, PermissionRequiredMixin, CreateView):
    form_class = HolidayForm
    fields = None
    permission_required = "chaotica_utils.add_holiday"
    accept_global_perms = True
    permission_object = Holiday
    return_403 = True

    def get_context_data(self, **kwargs):
        context = super(HolidayCreateView, self).get_context_data(**kwargs)
        return context

    def form_valid(self, form):
        return super(HolidayCreateView, self).form_valid(form)


class HolidayUpdateView(HolidayBaseView, PermissionRequiredMixin, UpdateView):
    form_class = HolidayForm
    fields = None

    permission_required = "chaotica_utils.change_holiday"
    accept_global_perms = True
    return_403 = True


class HolidayDeleteView(ProtectedDeleteMixin, HolidayBaseView, PermissionRequiredMixin, DeleteView):
    """View to delete a holiday."""

    permission_required = "chaotica_utils.delete_holiday"
    accept_global_perms = True
    return_403 = True
    success_url = reverse_lazy("holiday_list")
