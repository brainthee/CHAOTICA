import re
from decimal import Decimal
from django import forms
from django.utils import timezone
from django.urls import reverse
from django.template.defaultfilters import floatformat
from .models import (
    UnitCategory,
    Contact,
    ServiceCategory,
    FrameworkAgreement,
    Job,
    Link,
    JobSupportTeamRole,
    SupportBudgetDraw,
    Qualification,
    QualificationRecord,
    QualificationSkill,
    AwardingBody,
    Feedback,
    Team,
    TeamMember,
    TimeSlot,
    TimeSlotType,
    TimeSlotComment,
    Client,
    ClientOnboarding,
    Phase,
    Project,
    OrganisationalUnit,
    OrganisationalUnitMember,
    OrganisationalUnitSupportTemplateMember,
    SupportProfile,
    Skill,
    Service,
    ServiceSkillRequirementGroup,
    WorkflowTask,
    SkillCategory,
    BillingCode,
    BillingCodeAssignment,
    OrganisationalUnitRole,
)
from chaotica_utils.models import Note, User, JobLevel, Group, UserCost
from chaotica_utils.enums import GlobalRoles
from .enums import (
    DefaultTimeSlotTypes,
    JobStatuses,
    PhaseStatuses,
    QualificationStatus,
    TimeSlotDeliveryRole,
)
from crispy_forms.helper import FormHelper
from crispy_forms.bootstrap import (
    StrictButton,
    FieldWithButtons,
    Accordion,
    AccordionGroup,
)
from crispy_forms.layout import Layout, Row, Column, Field, Div, HTML, Submit
from crispy_bootstrap5.bootstrap5 import FloatingField
from django_select2 import forms as s2forms
from django.db.models import Q, Max
from django.db.models.functions import Lower
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from chaotica_utils.enums import UnitRoles
from bootstrap_datepicker_plus.widgets import (
    TimePickerInput,
    DatePickerInput,
    DateTimePickerInput,
)
from tinymce.widgets import TinyMCE
from django_clamav.validators import validate_file_infection
from guardian.shortcuts import assign_perm, remove_perm, get_objects_for_user
from django.conf import settings
from cities_light.models import City


class LenientModelMultipleChoiceField(forms.ModelMultipleChoiceField):
    """Like ``ModelMultipleChoiceField`` but silently drops submitted PKs that no
    longer resolve — deleted rows, or rows now excluded by the queryset (e.g. a
    user who has since been deactivated) — instead of failing validation.

    The scheduler persists a user's saved "default view" as raw PKs. With the
    stock field, a single stale PK (a teammate who left, a deleted job/phase)
    made the whole ``SchedulerFilter`` invalid, so ``cleaned_data`` was never
    populated and *every* filter was silently discarded — the user fell back to
    the full unfiltered schedule while the "Default view" pill still showed.
    Here only the stale entries are dropped; the rest of the saved view applies.
    """

    def _check_values(self, value):
        key = self.to_field_name or "pk"
        try:
            value = frozenset(value)
        except TypeError:
            raise forms.ValidationError(
                self.error_messages["invalid_list"], code="invalid_list"
            )
        # Keep only the values that actually resolve; drop deleted/excluded rows
        # and malformed PKs (bad type for the key) rather than raising.
        resolved = []
        for pk in value:
            try:
                if self.queryset.filter(**{key: pk}).exists():
                    resolved.append(pk)
            except (ValueError, TypeError):
                continue
        return self.queryset.filter(**{"%s__in" % key: resolved})


class LenientModelChoiceField(forms.ModelChoiceField):
    """Single-value counterpart to :class:`LenientModelMultipleChoiceField`: an
    unresolvable PK becomes ``None`` (no selection) instead of a validation
    error, so a stale saved default doesn't invalidate the whole filter form."""

    def to_python(self, value):
        try:
            return super().to_python(value)
        except forms.ValidationError:
            return None


class SchedulerFilter(forms.Form):
    ordering = forms.ChoiceField(
        required=False,
        label="Ordering",
        choices=(
            ("title", "Name"),
            ("last_name, first_name", "Last Name"),
            ("availability", "Availability"),
            ("util", "Utilisation"),
            ("seniority", "Seniority"),
            ("distance", "Distance"),
        ),
        initial="name",
    )
    ordering_direction = forms.BooleanField(
        required=False,
        label="Reverse Direction",
        initial=False,
    )
    compressed_view = forms.BooleanField(
        required=False,
        initial=False,
        label="Compressed View",
    )
    filter_by_city = LenientModelChoiceField(
        required=False,
        label="Filter by Distance from City",
        queryset=City.objects.all(),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-placeholder": "Select a city to filter by distance...",
                "data-minimum-input-length": 2,
            },
            search_fields=["name__icontains", "search_names__icontains"],
            data_url="/autocomplete/cities",
            data_ajax__cache="true",
            data_ajax__type="GET",
        ),
        help_text="Select a city to order users by straight-line distance from here",
    )
    skills_specialist = LenientModelMultipleChoiceField(
        required=False,
        label="Specialist",
        queryset=Skill.objects.all().prefetch_related("category"),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-ajax--url": "/autocomplete/skills",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )
    skills_can_do_alone = LenientModelMultipleChoiceField(
        required=False,
        label="Independent",
        queryset=Skill.objects.all().prefetch_related("category"),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-ajax--url": "/autocomplete/skills",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )
    skills_can_do_support = LenientModelMultipleChoiceField(
        required=False,
        label="Require Support",
        queryset=Skill.objects.all().prefetch_related("category"),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/skills",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    teams = LenientModelMultipleChoiceField(
        required=False,
        queryset=Team.objects.all(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-ajax--url": "/autocomplete/teams",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    services = LenientModelMultipleChoiceField(
        required=False,
        queryset=Service.objects.all(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-ajax--url": "/autocomplete/services",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    service_categories = LenientModelMultipleChoiceField(
        required=False,
        label="Service categories",
        help_text="People who can deliver a service in the category; work in "
        "it is highlighted and other work faded.",
        queryset=ServiceCategory.objects.all(),
        widget=s2forms.Select2MultipleWidget(
            attrs={"class": "select2-widget", "data-width": "100%"},
        ),
    )

    org_units = LenientModelMultipleChoiceField(
        required=False,
        queryset=OrganisationalUnit.objects.all(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-ajax--url": "/autocomplete/org-units",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    org_unit_roles = LenientModelMultipleChoiceField(
        required=False,
        queryset=OrganisationalUnitRole.objects.all(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-ajax--url": "/autocomplete/org-unit-roles",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    job_levels = LenientModelMultipleChoiceField(
        required=False,
        label="Job Levels",
        queryset=JobLevel.objects.filter(is_active=True).order_by("order"),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
            },
            search_fields=["short_label__icontains", "long_label__icontains"],
        ),
    )

    from_date = forms.DateField(
        required=False,
        widget=DatePickerInput(),
    )
    to_date = forms.DateField(
        required=False,
        widget=DatePickerInput(
            range_from="from_date",
            options={"format": "YYYY-MM-DD", "allowInputToggle": True},
        ),
    )

    users = LenientModelMultipleChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    include_user = LenientModelMultipleChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    clients = LenientModelMultipleChoiceField(
        label="Clients",
        required=False,
        queryset=Client.objects.all(),
        help_text="People booked on the client's jobs; their other work is faded.",
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/clients",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=["name__icontains", "short_name__icontains"],
        ),
    )

    jobs = LenientModelMultipleChoiceField(
        required=False,
        queryset=Job.objects.filter(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/jobs",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=["title__icontains", "job_id__icontains"],
        ),
    )

    phases = LenientModelMultipleChoiceField(
        required=False,
        queryset=Phase.objects.filter(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/phases",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=["title__icontains", "phase_id__icontains"],
        ),
    )

    projects = LenientModelMultipleChoiceField(
        required=False,
        queryset=Project.objects.filter(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/projects",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=["title__icontains"],
        ),
    )

    onboarded_to = LenientModelMultipleChoiceField(
        label="Onboarded to Client",
        required=False,
        queryset=Client.objects.filter(onboarded_users__isnull=False).distinct(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/clients",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    show_inactive_users = forms.BooleanField(
        required=False,
    )

    # Filter fields naming work, and the policy rule that decides which of a
    # submitted selection the viewer may use.
    _SCOPED_CHOICES = (
        ("jobs", "job.view", "Job"),
        ("phases", "phase.view", "Phase"),
        ("projects", "project.view", "Project"),
    )

    @staticmethod
    def _schedule_viewable(user, model, ids):
        from guardian.shortcuts import get_objects_for_user

        from .models import OrganisationalUnit
        from .utils import can_view_job_schedule

        units = get_objects_for_user(
            user, "jobtracker.view_job_schedule", klass=OrganisationalUnit,
            accept_global_perms=False,
        )
        if model.__name__ == "Job":
            rows = [(o.pk, o, None) for o in model.objects.filter(pk__in=ids, unit__in=units)]
        else:
            rows = [
                (o.pk, o.job, o)
                for o in model.objects.filter(pk__in=ids, job__unit__in=units).select_related("job")
            ]
        return [pk for pk, job, phase in rows if can_view_job_schedule(user, job, phase)]

    def _drop_unviewable_choices(self, user):
        """Only jobs / phases / projects the viewer may see survive, so a
        crafted ?jobs=<pk> can't echo (or filter by) someone else's work.

        Done on the submitted values rather than the field querysets: the
        policy querysets can't be pickled, and django-select2 caches fields."""
        from .policy import PolicyContext

        policy = PolicyContext(user)
        data = self.data.copy()
        changed = False
        for field, action, model_name in self._SCOPED_CHOICES:
            raw = data.getlist(field) if hasattr(data, "getlist") else data.get(field) or []
            if not isinstance(raw, (list, tuple)):
                raw = [raw]
            ids = [v for v in raw if str(v).strip().isdigit()]
            if not raw:
                continue
            model = self.fields[field].queryset.model
            allowed = {
                str(pk)
                for pk in policy.scope(action, model.objects.filter(pk__in=ids)).values_list("pk", flat=True)
            }
            if field in ("jobs", "phases"):
                # Also the work whose schedule they may see (view_job_schedule
                # on its unit): the same gate as its Schedule tab.
                allowed |= {str(pk) for pk in self._schedule_viewable(user, model, ids)}
            keep = [v for v in raw if str(v) in allowed]
            if len(keep) != len(raw):
                changed = True
                if hasattr(data, "setlist"):
                    data.setlist(field, keep)
                else:
                    data[field] = keep
        if changed:
            self.data = data

    def __init__(self, *args, user=None, offer_clients=False, **kwargs):
        super(SchedulerFilter, self).__init__(*args, **kwargs)
        if user is not None and self.is_bound:
            self._drop_unviewable_choices(user)
        # Restricted clients they aren't involved with are never a choice.
        if user is not None:
            from .silo import visible_clients

            if offer_clients:
                # The scheduler page's dropdown: clients they may view.
                clients = get_objects_for_user(
                    user, "jobtracker.view_client", Client, accept_global_perms=True
                )
            else:
                # A feed: the client only narrows people (by the jobs whose
                # schedule they may see), so any client they can know of.
                clients = Client.objects.all()
            self.fields["clients"].queryset = visible_clients(user, clients)
            self.fields["onboarded_to"].queryset = visible_clients(
                user, self.fields["onboarded_to"].queryset
            )
        self.helper = FormHelper(self)
        self.helper.form_method = "get"
        self.helper.form_class = "form-inline form-control-sm"
        for field in self.fields:
            self.fields[field].css_class = "form-control-sm"
        # Combined, compact action bar: Clear filters + Apply in a single segmented
        # button group that sticks to the top of the panel body while it scrolls.
        action_bar = Div(
            HTML(
                '<a class="btn btn-phoenix-secondary" href="'
                + reverse("view_scheduler")
                + '?nofilter=1"><span class="fas fa-filter-circle-xmark me-2 fs-10"></span>Clear filters</a>'
            ),
            Submit("apply", "Apply", css_class="btn btn-phoenix-primary"),
            css_class="btn-group btn-group-sm w-100 sched-filter-actions",
        )
        # Collapsible sections keep the (long) panel scannable. Independent open/close
        # (always_open) so several sections can be expanded at once.
        accordion = Accordion(
            AccordionGroup(
                mark_safe(
                    '<span class="fas fa-sliders me-2 text-body-tertiary"></span>General'
                ),
                Row(
                    Column(Field("from_date"), css_class="me-3"),
                    Column(Field("to_date")),
                ),
                Row(
                    Column(Field("ordering")),
                    Column(
                        Row(Field("ordering_direction")),
                        Row(Field("compressed_view")),
                    ),
                ),
                Row(Column(Field("filter_by_city", style="width: 100%;"))),
                active=True,
                css_id="filterGeneral",
            ),
            AccordionGroup(
                mark_safe(
                    '<span class="fas fa-users me-2 text-body-tertiary"></span>Users'
                ),
                Row(
                    Field("show_inactive_users"),
                    Field("users", style="width: 100%;"),
                ),
                Row(
                    Column(Field("org_units", style="width: 100%;")),
                    Column(Field("org_unit_roles", style="width: 100%;")),
                ),
                Row(
                    Column(Field("job_levels", style="width: 100%;")),
                    Column(Field("onboarded_to", style="width: 100%;")),
                ),
                Row(Column(Field("teams", style="width: 100%;"))),
                css_id="filterUsers",
            ),
            AccordionGroup(
                mark_safe(
                    '<span class="fas fa-briefcase me-2 text-body-tertiary"></span>Job'
                ),
                Row(
                    Field("clients", style="width: 100%;"),
                    Field("jobs", style="width: 100%;"),
                    Field("phases", style="width: 100%;"),
                    Field("projects", style="width: 100%;"),
                ),
                css_id="filterJob",
            ),
            AccordionGroup(
                mark_safe(
                    '<span class="fas fa-screwdriver-wrench me-2 text-body-tertiary"></span>Skills'
                ),
                Row(
                    Field("skills_specialist", css_class="extra", style="width: 100%;"),
                    Field(
                        "skills_can_do_alone", css_class="extra", style="width: 100%;"
                    ),
                    Field(
                        "skills_can_do_support", css_class="extra", style="width: 100%;"
                    ),
                ),
                css_id="filterSkills",
            ),
            AccordionGroup(
                mark_safe(
                    '<span class="fas fa-list-check me-2 text-body-tertiary"></span>Service'
                ),
                Row(Field("service_categories", style="width: 100%;")),
                Row(Field("services", style="width: 100%;")),
                css_id="filterService",
            ),
            css_id="filterAccordion",
            css_class="sched-filter-accordion",
        )
        # always_open isn't a constructor kwarg — set it so each section toggles
        # independently (no single-open accordion behaviour).
        for grp in accordion.fields:
            grp.always_open = True
        self.helper.layout = Layout(action_bar, accordion)

    class Meta:
        fields = (
            "ordering",
            "ordering_direction",
            "compressed_view",
            "filter_by_city",
            "skills_specialist",
            "skills_can_do_alone",
            "skills_can_do_support",
            "show_inactive_users",
            "users",
            "teams",
            "onboarded_users",
            "include_user",
            "service_categories",
            "services",
            "clients",
            "jobs",
            "phases",
            "projects",
            "org_units",
            "org_unit_roles",
            "from_date",
            "to_date",
        )


class AssignJobFramework(forms.ModelForm):
    associated_framework = forms.ModelChoiceField(
        required=False,
        queryset=FrameworkAgreement.objects.all(),
    )

    def __init__(self, *args, **kwargs):
        super(AssignJobFramework, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        # The modal template supplies the <form>; crispy must not nest another.
        self.helper.form_tag = False
        # Only open frameworks, but keep the job's current one selectable so
        # saving an unrelated change doesn't silently drop it.
        open_fw = FrameworkAgreement.open_q()
        if self.instance.associated_framework_id:
            open_fw |= Q(pk=self.instance.associated_framework_id)
        self.fields["associated_framework"].queryset = FrameworkAgreement.objects.filter(
            open_fw, client=self.instance.client
        )
        self.helper.layout = Layout(
            Div(
                Row(
                    Div(
                        Field("associated_framework"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )

    class Meta:
        model = Job
        fields = ("associated_framework",)


class BillingCodeAssignmentForm(forms.ModelForm):
    """A single dated billing-code assignment row (used inside a formset).

    The ``code`` queryset is scoped to the target's client plus client-less
    (internal) codes — passed in by the parent formset — which closes the
    unfiltered-queryset gap the prior review flagged.
    """

    class Meta:
        model = BillingCodeAssignment
        fields = ("code", "start_date", "end_date")
        widgets = {
            "start_date": forms.DateInput(
                attrs={"type": "date", "class": "form-control form-control-sm"},
                format="%Y-%m-%d",
            ),
            "end_date": forms.DateInput(
                attrs={"type": "date", "class": "form-control form-control-sm"},
                format="%Y-%m-%d",
            ),
        }

    def __init__(self, *args, client=None, autocomplete_url=None, **kwargs):
        super().__init__(*args, **kwargs)
        # AJAX select2 so the (potentially large) code list is searched on the
        # server rather than rendered inline. The queryset below still scopes
        # what a submitted pk may be — the autocomplete only feeds the UI.
        qs = BillingCode.objects.filter(is_closed=False)
        if client is not None:
            qs = qs.filter(Q(client=client) | Q(client__isnull=True))
        else:
            qs = qs.filter(client__isnull=True)
        qs = qs.select_related("client")

        # Pass queryset + search_fields to the widget so it can resolve the
        # *currently-selected* code into an <option> when editing an existing
        # assignment (a bare heavy widget renders no options and shows blank).
        # The client still talks to our own data-ajax--url, not the built-in one.
        ac_url = str(autocomplete_url or reverse("billingcode-autocomplete"))
        self.fields["code"].widget = s2forms.ModelSelect2Widget(
            queryset=qs,
            search_fields=["code__icontains"],
            attrs={
                "class": "select2-widget form-select form-select-sm",
                "data-minimum-input-length": 0,
                "data-ajax--url": ac_url,
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
                "data-placeholder": "Search billing codes…",
                "data-width": "100%",
            },
        )
        self.fields["code"].queryset = qs
        self.fields["start_date"].required = False
        self.fields["end_date"].required = False
        for f in ("start_date", "end_date"):
            self.fields[f].input_formats = ["%Y-%m-%d"]

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get("start_date")
        end = cleaned.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", "End date must not be before the start date.")
        return cleaned


class BaseBillingAssignmentFormSet(forms.BaseInlineFormSet):
    """Injects the client scope into each row form and blocks duplicate
    *undated* assignments of the same code (the DB unique constraint can't,
    because SQL treats NULL date bounds as distinct)."""

    def __init__(self, *args, client=None, autocomplete_url=None, **kwargs):
        self.client = client
        self.autocomplete_url = autocomplete_url
        super().__init__(*args, **kwargs)

    def _construct_form(self, i, **kwargs):
        kwargs["client"] = self.client
        kwargs["autocomplete_url"] = self.autocomplete_url
        return super()._construct_form(i, **kwargs)

    @property
    def empty_form(self):
        # Keep add-row templates client-scoped too.
        form = self.form(
            auto_id=self.auto_id,
            prefix=self.add_prefix("__prefix__"),
            empty_permitted=True,
            use_required_attribute=False,
            client=self.client,
            autocomplete_url=self.autocomplete_url,
            renderer=self.renderer,
        )
        self.add_fields(form, None)
        return form

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        seen_undated = set()
        for form in self.forms:
            if not hasattr(form, "cleaned_data"):
                continue
            cd = form.cleaned_data
            if cd.get("DELETE") or not cd.get("code"):
                continue
            if cd.get("start_date") is None and cd.get("end_date") is None:
                if cd["code"].id in seen_undated:
                    raise forms.ValidationError(
                        "You can only assign a billing code once without a date "
                        "range. Add a date range to use it more than once."
                    )
                seen_undated.add(cd["code"].id)


def _billing_assignment_formset(target_model, fk_name):
    from django.forms import inlineformset_factory

    return inlineformset_factory(
        target_model,
        BillingCodeAssignment,
        form=BillingCodeAssignmentForm,
        formset=BaseBillingAssignmentFormSet,
        fk_name=fk_name,
        extra=2,
        can_delete=True,
    )


def job_billingcode_formset():
    return _billing_assignment_formset(Job, "job")


def phase_billingcode_formset():
    return _billing_assignment_formset(Phase, "phase")


def project_billingcode_formset():
    return _billing_assignment_formset(Project, "project")


class InlineBillingCodeForm(forms.ModelForm):
    """Lightweight create form for adding a brand-new billing code from inside
    the assign modal (see :func:`billingcode_create_inline`).

    Client defaults (via ``initial``, set by the caller) to the target's client
    but can be changed to any client the user may view, or cleared for an
    internal/WBS (client-less) code. Kept separate from :class:`BillingCodeForm`
    (a full-page crispy form with a *multiple* client widget) so the modal panel
    stays compact and single-select.
    """

    client = forms.ModelChoiceField(
        required=False,
        queryset=Client.objects.all(),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/clients",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
                "data-placeholder": "Internal / no client (WBS)",
                "data-width": "100%",
            },
        ),
    )

    class Meta:
        model = BillingCode
        fields = [
            "code",
            "client",
            "is_chargeable",
            "is_recoverable",
            "is_internal",
            "region",
        ]

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        # The panel lives inside the assign modal's <form>; without this its
        # required fields would block the outer form's HTML5 validation on Save.
        # Server-side validation (this form) still enforces required fields.
        self.use_required_attribute = False
        self.fields["is_chargeable"].initial = True
        self.fields["code"].widget.attrs.update(
            {"class": "form-control form-control-sm", "placeholder": "e.g. ACME-1234"}
        )
        self.fields["region"].widget.attrs.update(
            {"class": "form-select form-select-sm"}
        )
        for name in ("is_chargeable", "is_recoverable", "is_internal"):
            self.fields[name].widget.attrs.update({"class": "form-check-input"})

    def clean_client(self):
        client = self.cleaned_data.get("client")
        if client and self.user is not None and not self.user.is_superuser:
            from .silo import visible_clients

            allowed = visible_clients(
                self.user, get_objects_for_user(self.user, "jobtracker.view_client", Client)
            )
            if not allowed.filter(pk=client.pk).exists():
                raise forms.ValidationError(
                    "You can only create a code for a client you have access to."
                )
        return client


class AssignContact(forms.Form):
    contact = forms.ModelChoiceField(
        required=False,
        queryset=Contact.objects.none(),
    )

    def __init__(self, *args, **kwargs):
        contacts = None
        if "contacts" in kwargs:
            contacts = kwargs.pop("contacts")
        super(AssignContact, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        if contacts:
            self.fields["contact"].queryset = contacts
        self.helper.layout = Layout(
            Div(
                Row(Div(Field("contact"), css_class="input-group input-group-dynamic")),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )

    class Meta:
        fields = ("contact",)


class AssignMultipleContacts(forms.Form):
    contacts = forms.ModelMultipleChoiceField(
        required=False,
        queryset=Contact.objects.all(),
    )

    def __init__(self, *args, **kwargs):
        if "contacts" in kwargs:
            contacts = kwargs.pop("contacts")
        super(AssignMultipleContacts, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        if contacts:
            self.fields["contacts"].queryset = contacts
        self.helper.layout = Layout(
            Div(
                Row(
                    Div(Field("contacts"), css_class="input-group input-group-dynamic")
                ),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )


class AssignUserField(forms.Form):
    user = forms.ModelMultipleChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.Select2MultipleWidget(
            attrs={
                "class": "select2-widget",
                # 'data-minimum-input-length': 3,
                # 'data-ajax--url': '/autocomplete/users',
                # 'data-ajax--cache': 'true',
                # 'data-ajax--type': 'GET',
            },
        ),
    )

    def __init__(self, *args, viewer=None, **kwargs):
        super(AssignUserField, self).__init__(*args, **kwargs)
        if viewer is not None:
            # Only people the schedule will actually show (include_user is
            # clamped to the viewer's scheduler visibility).
            from .utils import viewable_schedule_user_pks

            self.fields["user"].queryset = User.objects.filter(
                is_active=True, pk__in=viewable_schedule_user_pks(viewer)
            )
        self.helper = FormHelper(self)
        self.fields["user"].help_text = None
        self.fields["user"].label = False
        self.helper.layout = Layout(
            Field("user", style="width: 100%;"),
            StrictButton(
                "Add",
                id="addUserToResource",
                css_class="btn btn-outline-success",
            ),
        )


class AssignUser(forms.Form):
    user = forms.ModelChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True).get_default_order(),
        widget=s2forms.Select2Widget(
            attrs={
                "class": "select2-widget",
                # 'data-minimum-input-length': 3,
                # 'data-ajax--url': '/autocomplete/users',
                # 'data-ajax--cache': 'true',
                # 'data-ajax--type': 'GET',
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        if "users" in kwargs:
            users = kwargs.pop("users")
        if "help_text" in kwargs:
            help_text = kwargs.pop("help_text")
        super(AssignUser, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        if users:
            self.fields["user"].queryset = users
        self.fields["user"].help_text = None
        self.fields["user"].label = None
        if help_text:
            self.fields["user"].help_text = help_text
        self.helper.form_show_labels = False
        self.helper.layout = Layout(
            Div(
                Row(
                    Field("user", style="width: 100%;"),
                ),
                css_class="modal-body p-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )


class AssignMultipleUser(forms.Form):
    users = forms.ModelMultipleChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True).get_default_order(),
        widget=s2forms.Select2MultipleWidget(
            attrs={
                "class": "select2-widget",
                # 'data-minimum-input-length': 3,
                # 'data-ajax--url': '/autocomplete/users',
                # 'data-ajax--cache': 'true',
                # 'data-ajax--type': 'GET',
            },
            # search_fields=['first_name__icontains', 'last_name__icontains', 'email__icontains'],
        ),
    )

    def __init__(self, *args, **kwargs):
        if "users" in kwargs:
            users = kwargs.pop("users")
        if "help_text" in kwargs:
            help_text = kwargs.pop("help_text")

        super(AssignMultipleUser, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        if users:
            self.fields["users"].queryset = users
        if help_text:
            self.fields["users"].help_text = help_text
        self.helper.layout = Layout(
            Div(
                Row(
                    Field("users", style="width: 100%;"),
                ),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )


##########################
# Add Note form
##########################
class AddNote(forms.ModelForm):
    content = forms.CharField()

    def __init__(self, *args, **kwargs):
        super(AddNote, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["content"].help_text = None
        self.fields["content"].label = None
        self.helper.form_show_labels = False

        self.helper.layout = Layout(
            FieldWithButtons(
                "content",
                StrictButton("Submit", type="submit", css_class="btn-primary"),
            ),
        )

    class Meta:
        model = Note
        fields = ("content",)


class LinkForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False

    class Meta:
        model = Link
        fields = ("title", "url", "linkType")


##########################
# Add Feedback form
##########################
class FeedbackForm(forms.ModelForm):
    body = forms.CharField(
        required=False,
        widget=TinyMCE(
            attrs={
                "class": "tinymce",
                "data-tinymce": '{"height":"15rem","placeholder":"Write feedback here..."}',
                "rows": 5,
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        super(FeedbackForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["body"].help_text = None
        self.fields["body"].label = None
        self.helper.form_tag = False
        self.helper.form_show_labels = False

    class Meta:
        model = Feedback
        fields = ("body",)


class MoveScheduleSlotsForm(forms.Form):
    from_user = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label="Move from",
        widget=s2forms.Select2Widget(
            attrs={"class": "select2-widget"},
        ),
    )
    to_user = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        label="Move to",
        widget=s2forms.Select2Widget(
            attrs={"class": "select2-widget"},
        ),
    )

    def __init__(self, *args, scheduled_users=None, unit=None, client=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.client = client
        if scheduled_users is not None:
            self.fields["from_user"].queryset = scheduled_users
        if unit is not None:
            unit_user_ids = unit.members.values_list("member_id", flat=True)
            self.fields["to_user"].queryset = User.objects.filter(
                is_active=True, pk__in=unit_user_ids
            )
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("from_user", style="width: 100%;"),
            Field("to_user", style="width: 100%;"),
        )

    def clean(self):
        cleaned_data = super().clean()
        to_user = cleaned_data.get("to_user")
        # Don't let a bulk move reassign delivery work to a user who isn't
        # onboarded for the client (BUG-004 — the raw .update() bypassed this).
        if (
            to_user
            and self.client is not None
            and self.client.onboarding_required
            and not self.client.onboarded_users.filter(user=to_user).exists()
        ):
            self.add_error(
                "to_user",
                "This user is not onboarded for the client and cannot be "
                "scheduled on this work.",
            )
        return cleaned_data


class ScheduleShiftForm(forms.Form):
    """Shift every scheduled slot in a job/phase, preserving each slot's
    duration and the spacing between them (FEATURE-002).

    Two modes: by a whole number of calendar days, or to a new start date -
    the latter re-lays the schedule in working days (skipping each person's
    weekends and holidays) from that date (T-08)."""

    MODE_DAYS = "days"
    MODE_TO_DATE = "to_date"

    mode = forms.ChoiceField(
        label="Move",
        choices=(
            (MODE_DAYS, "By a number of days"),
            (MODE_TO_DATE, "To a new start date"),
        ),
        initial=MODE_DAYS,
        required=False,  # absent = "by days" (the original behaviour)
        widget=forms.RadioSelect,
    )
    direction = forms.ChoiceField(
        label="Direction",
        choices=(("forward", "Later (push back)"), ("back", "Earlier (bring forward)")),
        initial="forward",
        required=False,
    )
    days = forms.IntegerField(
        label="Number of days",
        min_value=1,
        initial=7,
        required=False,
        help_text="Weekends and holidays count as days too.",
    )
    new_start = forms.DateField(
        label="New start date",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text=(
            "The earliest slot moves here (or the person's next working day); "
            "the rest keep their spacing and length in working days, skipping "
            "weekends and holidays."
        ),
    )
    only_future = forms.BooleanField(
        label="Only shift slots starting today or later",
        required=False,
        initial=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("mode"),
            Div(
                Row(
                    Column(Field("direction")),
                    Column(Field("days")),
                ),
                css_class="js-shift-mode-days",
            ),
            Div(Field("new_start"), css_class="js-shift-mode-to_date"),
            Field("only_future"),
        )

    def clean(self):
        cleaned = super().clean()
        mode = cleaned["mode"] = cleaned.get("mode") or self.MODE_DAYS
        if mode == self.MODE_TO_DATE:
            if not cleaned.get("new_start"):
                self.add_error("new_start", "Choose the new start date.")
        else:
            if not cleaned.get("days"):
                self.add_error("days", "Enter the number of days.")
            if not cleaned.get("direction"):
                cleaned["direction"] = "forward"
        return cleaned

    def to_date(self):
        return self.cleaned_data.get("mode") == self.MODE_TO_DATE

    def signed_days(self):
        n = self.cleaned_data["days"]
        return n if self.cleaned_data["direction"] == "forward" else -n


class ScheduleSwapForm(forms.Form):
    """Swap all scheduled slots between two people on a job/phase."""

    user_a = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label="Person A",
        widget=s2forms.Select2Widget(attrs={"class": "select2-widget"}),
    )
    user_b = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label="Person B",
        widget=s2forms.Select2Widget(attrs={"class": "select2-widget"}),
    )

    def __init__(self, *args, scheduled_users=None, **kwargs):
        super().__init__(*args, **kwargs)
        if scheduled_users is not None:
            self.fields["user_a"].queryset = scheduled_users
            self.fields["user_b"].queryset = scheduled_users
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("user_a", style="width: 100%;"),
            Field("user_b", style="width: 100%;"),
        )

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("user_a") and cleaned_data.get(
            "user_a"
        ) == cleaned_data.get("user_b"):
            self.add_error("user_b", "Pick two different people to swap.")
        return cleaned_data


class ScheduleOnsiteForm(forms.Form):
    """Bulk-set the onsite/remote flag on a job/phase's delivery slots."""

    location = forms.ChoiceField(
        label="Set all delivery work as",
        choices=(("onsite", "Onsite"), ("remote", "Remote")),
        initial="onsite",
    )
    user = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        label="Limit to person (optional)",
        widget=s2forms.Select2Widget(attrs={"class": "select2-widget"}),
    )

    def __init__(self, *args, scheduled_users=None, **kwargs):
        super().__init__(*args, **kwargs)
        if scheduled_users is not None:
            self.fields["user"].queryset = scheduled_users
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("location"),
            Field("user", style="width: 100%;"),
        )


class CommentTimeSlotModalForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        start = None
        if "start" in kwargs:
            start = kwargs.pop("start")
        end = None
        if "end" in kwargs:
            end = kwargs.pop("end")
        resource = None
        if "resource" in kwargs:
            resource = kwargs.pop("resource")

        super(CommentTimeSlotModalForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        for fieldname in self.fields:
            self.fields[fieldname].help_text = None
        if self.instance.pk:
            delete_button = StrictButton(
                "Delete",
                type="button",
                data_url=reverse(
                    "delete_scheduler_slot_comment", kwargs={"pk": self.instance.pk}
                ),
                css_class="btn js-load-modal-form btn-outline-danger me-auto mb-0",
            )
        else:
            delete_button = None
        self.fields["user"].widget = forms.HiddenInput()
        self.fields["user"].disabled = True
        self.fields["start"].widget = DateTimePickerInput(
            options={"allowInputToggle": True}
        )
        self.fields["end"].widget = DateTimePickerInput(
            range_from="start", options={"allowInputToggle": True}
        )
        if not self.instance.pk:
            self.fields["start"].initial = timezone.localtime(start).replace(
                tzinfo=None
            )
            self.fields["end"].initial = timezone.localtime(end).replace(tzinfo=None)
            self.fields["user"].initial = resource
        self.helper.layout = Layout(
            Field("user", style="width: 100%;"),
            Div(
                Row(
                    Column(
                        Div(
                            FloatingField("comment"),
                        )
                    ),
                ),
                Row(
                    Column(
                        Div(Field("start"), css_class="input-group input-group-dynamic")
                    ),
                    Column(
                        Div(Field("end"), css_class="input-group input-group-dynamic")
                    ),
                ),
                css_class="card-body p-3",
            ),
            Div(
                Div(
                    delete_button,
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="card-footer pt-0 p-3",
            ),
        )

    class Meta:
        model = TimeSlotComment
        widgets = {
            "start": DateTimePickerInput(options={"allowInputToggle": True}),
            "end": DateTimePickerInput(
                range_from="start", options={"allowInputToggle": True}
            ),
        }
        fields = (
            "user",
            "comment",
            "start",
            "end",
        )


class NonDeliveryTimeSlotModalForm(forms.ModelForm):
    users = forms.ModelMultipleChoiceField(
        queryset=User.objects.filter(is_active=True),
        required=False,
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            # search_fields=['first_name__icontains', 'last_name__icontains', 'email__icontains'],
        ),
    )

    def __init__(self, *args, **kwargs):
        start = None
        if "start" in kwargs:
            start = kwargs.pop("start")
        end = None
        if "end" in kwargs:
            end = kwargs.pop("end")
        resource = None
        if "resource" in kwargs:
            resource = kwargs.pop("resource")

        super(NonDeliveryTimeSlotModalForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        for fieldname in self.fields:
            self.fields[fieldname].help_text = None
        # Leave is changed through its leave request, so it has no Delete.
        if self.instance.pk and not self.instance.is_leave():
            delete_button = StrictButton(
                "Delete",
                type="button",
                data_url=reverse(
                    "delete_scheduler_slot", kwargs={"pk": self.instance.pk}
                ),
                css_class="btn js-load-modal-form btn-outline-danger me-auto mb-0",
            )
        else:
            delete_button = None
        self.fields["user"].widget = forms.HiddenInput()
        self.fields["user"].disabled = True
        self.fields["phase"].disabled = True
        self.fields["start"].widget = DateTimePickerInput(
            options={"allowInputToggle": True}
        )
        self.fields["end"].widget = DateTimePickerInput(
            range_from="start", options={"allowInputToggle": True}
        )
        if not self.instance.pk:
            self.fields["start"].initial = timezone.localtime(start).replace(
                tzinfo=None
            )
            self.fields["end"].initial = timezone.localtime(end).replace(tzinfo=None)
            self.fields["user"].initial = resource
            # Add user to the multi field
            self.fields["users"].initial = resource
        self.fields["slot_type"].queryset = TimeSlotType.objects.filter(
            is_assignable=True
        )
        self.helper.layout = Layout(
            # Row(
            #     Field("users", css_class="extra", style="width: 100%;"),
            # ),
            Row(
                Field("user", style="width: 100%;"),
            ),
            Row(
                Field("phase", type="hidden"),
            ),
            Div(
                Row(
                    Column(
                        Div(
                            FloatingField("slot_type"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                ),
                Row(
                    Column(
                        Div(Field("start"), css_class="input-group input-group-dynamic")
                    ),
                    Column(
                        Div(Field("end"), css_class="input-group input-group-dynamic")
                    ),
                ),
                css_class="card-body p-3",
            ),
            Div(
                Div(
                    delete_button,
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="card-footer pt-0 p-3",
            ),
        )

    class Meta:
        model = TimeSlot
        widgets = {
            "start": DateTimePickerInput(options={"allowInputToggle": True}),
            "end": DateTimePickerInput(
                range_from="start", options={"allowInputToggle": True}
            ),
        }
        fields = (
            "user",
            "users",
            "phase",
            "slot_type",
            # 'deliveryRole',
            "is_onsite",
            "start",
            "end",
        )


class DeliveryTimeSlotModalForm(forms.ModelForm):
    phase = forms.ModelChoiceField(
        queryset=Phase.objects.filter(),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/phases",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=["title__icontains", "phase_id__icontains"],
        ),
    )
    users = forms.ModelMultipleChoiceField(
        queryset=User.objects.filter(is_active=True),
        required=False,
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            # search_fields=['first_name__icontains', 'last_name__icontains', 'email__icontains'],
        ),
    )
    # Non-model convenience fields: optionally set the scheduled user as the
    # phase lead / report author from the booking modal (single-user bookings only).
    set_as_lead = forms.BooleanField(required=False, label="Set as Project Lead")
    set_as_author = forms.BooleanField(required=False, label="Set as Report Author")

    def __init__(self, *args, **kwargs):
        single = kwargs.pop("single", True)
        if "phase" in kwargs:
            phase = kwargs.pop("phase")
        else:
            phase = None
        if "job" in kwargs:
            job = kwargs.pop("job")
        else:
            job = None
        if "user" in kwargs:
            user = kwargs.pop("user")
        else:
            user = None
        if "start" in kwargs:
            start = kwargs.pop("start")
        else:
            start = None
        if "end" in kwargs:
            end = kwargs.pop("end")
        else:
            end = None
        if "slug" in kwargs:
            slug = kwargs.pop("slug")
        else:
            slug = None
        super(DeliveryTimeSlotModalForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        for fieldname in self.fields:
            self.fields[fieldname].help_text = None

        self.fields["user"].widget = forms.HiddenInput()

        if user:
            self.fields["user"].initial = user
            self.fields["user"].disabled = user
            # Add user to the multi field
            self.fields["users"].initial = user

        self.fields["slot_type"].widget = forms.HiddenInput()
        self.fields["slot_type"].initial = TimeSlotType.get_builtin_object(
            DefaultTimeSlotTypes.DELIVERY
        )
        self.fields["slot_type"].disabled = True
        self.fields["deliveryRole"].initial = TimeSlotDeliveryRole.DELIVERY

        # Only open phases on open jobs can be booked. An existing slot keeps
        # its current phase as a valid choice so it can still be edited.
        bookable = Phase.bookable_q()
        if self.instance.phase_id:
            bookable |= Q(pk=self.instance.phase_id)
        self.fields["phase"].queryset = Phase.objects.filter(bookable)

        if phase:
            self.fields["phase"].disabled = True
            self.fields["phase"].initial = phase
        else:
            if job:
                phases = Phase.objects.filter(bookable, job=job)
                self.fields["phase"].queryset = phases
                self.fields["phase"].widget = forms.Select(
                    attrs={"class": "form-select"},
                    choices=[("", "---------")] + [(p.pk, str(p)) for p in phases],
                )

        if self.instance.phase:
            delete_button = StrictButton(
                "Delete",
                type="button",
                data_url=reverse(
                    "job_slot_delete",
                    kwargs={
                        "slug": self.instance.phase.job.slug,
                        "pk": self.instance.pk,
                    },
                ),
                css_class="btn js-load-modal-form btn-outline-danger me-auto mb-0",
            )

            goto_button = HTML(
                "<a href='"
                + reverse(
                    "phase_detail",
                    kwargs={
                        "job_slug": self.instance.phase.job.slug,
                        "slug": self.instance.phase.slug,
                    },
                )
                + "' class='btn btn-outline-info'>Goto Phase</a>"
            )
        else:
            goto_button = None
            delete_button = None

        self.fields["start"].widget = DateTimePickerInput(
            options={"allowInputToggle": True}
        )
        if start:
            self.fields["start"].initial = timezone.localtime(start).replace(
                tzinfo=None
            )

        self.fields["end"].widget = DateTimePickerInput(
            range_from="start", options={"allowInputToggle": True}
        )
        if end:
            self.fields["end"].initial = timezone.localtime(end).replace(tzinfo=None)

        # Offer lead/author quick-assign whenever creating a single-user slot. When
        # the phase is already known (phase-scoped booking) default each box on only
        # if that role is currently unassigned; when the phase is picked from the
        # dropdown (job-scoped booking) default off — it applies to the chosen phase
        # on save, respecting any existing assignment.
        resolved_phase = phase
        if resolved_phase is None and getattr(self.instance, "phase_id", None):
            resolved_phase = self.instance.phase
        creating = not (self.instance and self.instance.pk)
        show_role_assign = bool(single and creating)
        if show_role_assign:
            self.fields["set_as_lead"].initial = (
                resolved_phase.project_lead_id is None if resolved_phase else False
            )
            self.fields["set_as_author"].initial = (
                resolved_phase.report_author_id is None if resolved_phase else False
            )

        body_rows = [
            Row(
                Column(
                    Div(
                        FloatingField("phase"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                Field("user", style="width: 100%;"),
            ),
            Row(
                Column(
                    Div(
                        FloatingField("deliveryRole"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                Column(
                    Div(
                        Field("is_onsite"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
            ),
            Row(
                Column(
                    Div(Field("start"), css_class="input-group input-group-dynamic")
                ),
                Column(Div(Field("end"), css_class="input-group input-group-dynamic")),
            ),
        ]
        if show_role_assign:
            body_rows.append(
                Row(
                    Column(
                        Div(
                            Field("set_as_lead"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                    Column(
                        Div(
                            Field("set_as_author"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                )
            )

        self.helper.layout = Layout(
            Div(
                *body_rows,
                css_class="card-body p-3",
            ),
            Div(
                Div(
                    delete_button,
                    goto_button,
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="card-footer pt-0 p-3",
            ),
        )

    class Meta:
        model = TimeSlot
        widgets = {
            "start": DateTimePickerInput(options={"allowInputToggle": True}),
            "end": DateTimePickerInput(
                range_from="start", options={"allowInputToggle": True}
            ),
        }
        fields = (
            "users",
            "user",
            "phase",
            "slot_type",
            "deliveryRole",
            "is_onsite",
            "start",
            "end",
        )

    def clean(self):
        cleaned_data = super().clean()
        start = cleaned_data.get("start")
        end = cleaned_data.get("end")
        # Return a clean field error rather than letting TimeSlot.save() raise
        # an unhandled ValidationError (which 500s the edit) — BUG-008.
        if start and end and start >= end:
            self.add_error("end", "End must be after the start.")
        return cleaned_data


class ProjectTimeSlotModalForm(forms.ModelForm):
    project = forms.ModelChoiceField(
        queryset=Project.objects.filter(),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/projects",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=["title__icontains", "id__icontains"],
        ),
    )

    def __init__(self, *args, **kwargs):
        if "project" in kwargs:
            project = kwargs.pop("project")
        else:
            project = None
        if "user" in kwargs:
            user = kwargs.pop("user")
        else:
            user = None
        if "start" in kwargs:
            start = kwargs.pop("start")
        else:
            start = None
        if "end" in kwargs:
            end = kwargs.pop("end")
        else:
            end = None
        super(ProjectTimeSlotModalForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        for fieldname in self.fields:
            self.fields[fieldname].help_text = None
        self.fields["user"].widget = forms.HiddenInput()
        if user:
            self.fields["user"].initial = user
            self.fields["user"].disabled = user

        self.fields["slot_type"].widget = forms.HiddenInput()
        self.fields["slot_type"].initial = TimeSlotType.get_builtin_object(
            DefaultTimeSlotTypes.INTERNAL_PROJECT
        )
        self.fields["slot_type"].disabled = True

        if project:
            self.fields["project"].disabled = True
            self.fields["project"].initial = project
        else:
            projects = Project.objects.filter()
            # self.fields["project"].widget = s2forms.ModelSelect2Widget()
            self.fields["project"].queryset = projects

        if self.instance.project:
            delete_button = StrictButton(
                "Delete",
                type="button",
                data_url=reverse(
                    "project_slot_delete",
                    kwargs={
                        "slug": self.instance.project.slug,
                        "pk": self.instance.pk,
                    },
                ),
                css_class="btn js-load-modal-form btn-outline-danger me-auto mb-0",
            )

            goto_button = HTML(
                "<a href='"
                + reverse(
                    "project_detail",
                    kwargs={
                        "slug": self.instance.project.slug,
                    },
                )
                + "' class='btn btn-outline-secondary'>Goto Project</a>"
            )
        else:
            goto_button = None
            delete_button = None

        self.fields["start"].widget = DateTimePickerInput(
            options={"allowInputToggle": True}
        )
        if start:
            self.fields["start"].initial = timezone.localtime(start).replace(
                tzinfo=None
            )

        self.fields["end"].widget = DateTimePickerInput(
            range_from="start", options={"allowInputToggle": True}
        )
        if end:
            self.fields["end"].initial = timezone.localtime(end).replace(tzinfo=None)

        self.helper.layout = Layout(
            Div(
                Row(
                    Field("project", style="width: 100%;"),
                    Field("user", style="width: 100%;"),
                ),
                Row(
                    Column(
                        Div(Field("start"), css_class="input-group input-group-dynamic")
                    ),
                    Column(
                        Div(Field("end"), css_class="input-group input-group-dynamic")
                    ),
                ),
                css_class="card-body p-3",
            ),
            Div(
                Div(
                    delete_button,
                    goto_button,
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="card-footer pt-0 p-3",
            ),
        )

    class Meta:
        model = TimeSlot
        widgets = {
            "start": DateTimePickerInput(options={"allowInputToggle": True}),
            "end": DateTimePickerInput(
                range_from="start", options={"allowInputToggle": True}
            ),
        }
        fields = (
            "user",
            "project",
            "slot_type",
            "start",
            "end",
        )


class ChangeTimeSlotCommentDateModalForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(ChangeTimeSlotCommentDateModalForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        for fieldname in self.fields:
            self.fields[fieldname].help_text = None
        self.fields["user"].widget = forms.HiddenInput()
        self.fields["start"].widget = DateTimePickerInput(
            options={"allowInputToggle": True}
        )
        self.fields["end"].widget = DateTimePickerInput(
            range_from="start", options={"allowInputToggle": True}
        )
        self.helper.layout = Layout(
            Field("user", type="hidden"),
            Div(
                Row(
                    Column(
                        Div(Field("start"), css_class="input-group input-group-dynamic")
                    ),
                    Column(
                        Div(Field("end"), css_class="input-group input-group-dynamic")
                    ),
                ),
                css_class="card-body p-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn js-load-modal-form btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="card-footer pt-0 p-3",
            ),
        )

    class Meta:
        model = TimeSlotComment
        widgets = {
            "start": DateTimePickerInput(options={"allowInputToggle": True}),
            "end": DateTimePickerInput(
                range_from="start", options={"allowInputToggle": True}
            ),
        }
        fields = (
            "user",
            "start",
            "end",
        )


class ChangeTimeSlotDateModalForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(ChangeTimeSlotDateModalForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        for fieldname in self.fields:
            self.fields[fieldname].help_text = None
        self.fields["user"].widget = forms.HiddenInput()
        self.fields["start"].widget = DateTimePickerInput(
            options={"allowInputToggle": True}
        )
        self.fields["end"].widget = DateTimePickerInput(
            range_from="start", options={"allowInputToggle": True}
        )
        self.helper.layout = Layout(
            Field("user", type="hidden"),
            Div(
                Row(
                    Column(
                        Div(Field("start"), css_class="input-group input-group-dynamic")
                    ),
                    Column(
                        Div(Field("end"), css_class="input-group input-group-dynamic")
                    ),
                ),
                css_class="card-body p-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="card-footer pt-0 p-3",
            ),
        )

    class Meta:
        model = TimeSlot
        widgets = {
            "start": DateTimePickerInput(options={"allowInputToggle": True}),
            "end": DateTimePickerInput(
                range_from="start", options={"allowInputToggle": True}
            ),
        }
        fields = (
            "user",
            "start",
            "end",
        )

    def clean(self):
        cleaned_data = super().clean()
        start = cleaned_data.get("start")
        end = cleaned_data.get("end")
        # Clean field error instead of an unhandled ValidationError (BUG-008).
        if start and end and start >= end:
            self.add_error("end", "End must be after the start.")
        return cleaned_data


def apply_status_lock(form, changeable_fields):
    """Disable every form field whose name is not in ``changeable_fields``.

    Centralises the status-based read-only behaviour previously duplicated
    inline in :class:`JobForm` and :class:`PhaseForm`. ``changeable_fields`` is
    the list of field names the current status permits editing (typically
    ``<Statuses>.CHANGEABLE_FIELDS[status][1]``, or any explicit allow-list such
    as the deliverable-editable set).
    """
    for name in form.fields:
        if name not in changeable_fields:
            form.fields[name].disabled = True


def limit_client_choices(form, user=None, field="client"):
    """Only clients ``user`` (default: the current request's user) may see
    are valid choices - a restricted client's pk is refused, not accepted
    as if it were any other (D7)."""
    from chaotica_utils.middleware.common import get_current_user
    from .silo import visible_clients

    user = user or get_current_user()
    if field in form.fields and user is not None:
        qs = form.fields[field].queryset
        allowed = visible_clients(user, qs)
        current = getattr(getattr(form, "instance", None), field + "_id", None)
        if current:
            # The record's own client stays valid: someone who may open it
            # (e.g. a direct grant on the job) can save it unchanged.
            from django.db.models import Q

            allowed = qs.filter(Q(pk__in=allowed.values("pk")) | Q(pk=current))
        form.fields[field].queryset = allowed


def units_user_can_add_jobs_to(user):
    """Units where ``user`` is a current member (not a leaver) with a role
    granting ``can_add_job`` (P1: leavers keep no say over their old unit)."""
    return OrganisationalUnit.objects.filter(
        pk__in=user.unit_memberships.filter(
            left_date__isnull=True, roles__permissions__codename="can_add_job"
        )
        .values_list("unit")
        .distinct()
    )


class JobForm(forms.ModelForm):
    account_manager = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-width": "100%",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    dep_account_manager = forms.ModelChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-width": "100%",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    client = forms.ModelChoiceField(
        queryset=Client.objects.all(),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-width": "100%",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/clients",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    indicative_services = forms.ModelMultipleChoiceField(
        required=False,
        queryset=Service.objects.all(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-width": "100%",
                "data-minimum-input-length": 2,
                # Forward the chosen unit: its service categories list first
                # (and the category restriction setting applies).
                "data-select2-dependent-fields": "unit",
                "data-ajax--url": "/autocomplete/services",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    unit = forms.ModelChoiceField(
        queryset=OrganisationalUnit.objects.all(),
        widget=s2forms.Select2Widget(
            attrs={
                "class": "select2-widget",
                "data-width": "100%",
            },
        ),
    )

    overview = forms.CharField(
        required=False,
        widget=TinyMCE(
            attrs={
                "class": "tinymce",
                "data-tinymce": '{"height":"15rem","placeholder":"Write a description here..."}',
                "rows": 5,
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop(
            "user"
        )  # To get request.user. Do not use kwargs.pop('user', None) due to potential security hole
        super(JobForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)

        # Set fields not in CHANGEABLE_FIELDS to readonly
        apply_status_lock(self, JobStatuses.CHANGEABLE_FIELDS[self.instance.status][1])

        self.fields["unit"].queryset = units_user_can_add_jobs_to(self.user)
        if "client" in self.fields:
            from .silo import visible_clients

            self.fields["client"].queryset = visible_clients(
                self.user, self.fields["client"].queryset
            )

    def clean(self):
        cleaned = super().clean()
        services = cleaned.get("indicative_services")
        unit = cleaned.get("unit")
        if services and unit is not None:
            from .selectors.catalogue import services_for_unit

            existing = set()
            if self.instance.pk:
                existing = set(self.instance.indicative_services.values_list("pk", flat=True))
            allowed = set(
                services_for_unit(Service.objects.all(), unit).values_list("pk", flat=True)
            )
            refused = [s for s in services if s.pk not in allowed and s.pk not in existing]
            if refused:
                self.add_error(
                    "indicative_services",
                    "{} can't be used by {}: {} reserved to the units that offer "
                    "{} category.".format(
                        ", ".join(str(s) for s in refused),
                        unit,
                        "it's" if len(refused) == 1 else "they're",
                        "its" if len(refused) == 1 else "their",
                    ),
                )
        return cleaned

    class Meta:
        model = Job
        widgets = {
            "desired_start_date": DatePickerInput(),
            "desired_delivery_date": DatePickerInput(
                range_from="desired_start_date",
                options={"format": "YYYY-MM-DD", "allowInputToggle": True},
            ),
        }
        exclude = ["created_by"]


def _service_select2():
    """Searchable, full-width select2 for the Phase.service picker."""
    return s2forms.Select2Widget(
        attrs={
            "class": "select2-widget",
            "data-width": "100%",
            "data-placeholder": "Choose a service…",
        }
    )


def _setup_service_field(form, job=None):
    """Group the phase's service picker by category, listing the job's unit's
    categories first and (if the restrict setting is on) narrowing it to the
    services that unit may use. The phase's current service always stays."""
    from .selectors.catalogue import grouped_service_choices, services_for_unit

    field = form.fields.get("service")
    if field is None:
        return
    if job is None and form.instance.job_id:
        job = form.instance.job
    unit = getattr(job, "unit", None)
    keep = form.instance.service_id if form.instance.pk else None
    qs = services_for_unit(Service.objects.all(), unit, keep=keep)
    field.queryset = qs
    field.choices = grouped_service_choices(qs, unit=unit)


class PhaseForm(forms.ModelForm):

    service = forms.ModelChoiceField(
        queryset=Service.objects.all(), widget=_service_select2()
    )

    def __init__(self, *args, **kwargs):
        job = None
        if "job" in kwargs:
            job = kwargs.pop("job")
        super(PhaseForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["service"].required = True
        _setup_service_field(self, job)
        # Hide labels for the *hours fields as we render them nicer in a table
        for field in self.fields:
            if field.endswith("hours"):
                self.fields[field].label = ""
        # Set fields not in CHANGEABLE_FIELDS to readonly
        apply_status_lock(
            self, PhaseStatuses.CHANGEABLE_FIELDS[self.instance.status][1]
        )
        if job:
            # max + 1 (not count + 1) so a gap in the numbering doesn't default
            # to an already-used value — see Phase.next_phase_number().
            current_max = Phase.objects.filter(job=job).aggregate(
                m=Max("phase_number")
            )["m"]
            self.fields["phase_number"].initial = (current_max or 0) + 1

        # Loop and set CSS
        for scope_field in [
            "delivery_hours",
            "reporting_hours",
            "mgmt_hours",
            "qa_hours",
            "oversight_hours",
            "debrief_hours",
            "contingency_hours",
            "other_hours",
        ]:
            self.fields[scope_field].widget.attrs["class"] = "time-input"
            self.fields[scope_field].widget.attrs["oninput"] = "updateTotals()"

        self.fields["contingency_hours"].css_class = "mb-0"

        self.fields["desired_start_date"].widget = DatePickerInput(
            options={"format": "YYYY-MM-DD", "allowInputToggle": True}
        )
        self.fields["due_to_techqa_set"].widget = DatePickerInput(
            options={"format": "YYYY-MM-DD", "allowInputToggle": True}
        )
        self.fields["due_to_presqa_set"].widget = DatePickerInput(
            options={"format": "YYYY-MM-DD", "allowInputToggle": True}
        )
        self.fields["desired_delivery_date"].widget = DatePickerInput(
            options={"format": "YYYY-MM-DD", "allowInputToggle": True}
        )

        # Set some verification bits. E.g. no dodgy phase IDs, make sure service and title is required

    class Meta:
        model = Phase
        widgets = {
            "desired_start_date": DatePickerInput(),
            "due_to_techqa_set": DatePickerInput(),
            "due_to_presqa_set": DatePickerInput(),
            "desired_delivery_date": DatePickerInput(),
            "description": forms.Textarea(attrs={"class": "tinymce"}),
            "location": forms.Textarea(attrs={"class": "tinymce"}),
            "restrictions": forms.Textarea(attrs={"class": "tinymce"}),
            "scheduling_requirements": forms.Textarea(attrs={"class": "tinymce"}),
            "prerequisites": forms.Textarea(attrs={"class": "tinymce"}),
            "comm_reqs": forms.Textarea(attrs={"class": "tinymce"}),
            "test_target": forms.Textarea(attrs={"class": "tinymce"}),
        }
        exclude = ["slug", "phase_id", "job"]


class ScopeInlineForm(forms.ModelForm):

    overview = forms.CharField(
        required=False,
        label="",
        widget=TinyMCE(
            attrs={
                "class": "tinymce",
                "data-tinymce": '{"height":"15rem","placeholder":"Write a description here..."}',
                "rows": 5,
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        super(ScopeInlineForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        # Rendered via {% crispy %} inside the focused edit page's own <form>.
        self.helper.form_tag = False
        self.helper.layout = Layout(
            HTML('<h5 class="mb-2">Overview</h5>'),
            Row(Div(Field("overview"), css_class="col-12"), css_class="g-3"),
            HTML('<h5 class="mt-4 mb-2">Kit</h5>'),
            Row(
                Div(Field("additional_kit_required"), css_class="col-12 col-md-6"),
                Div(Field("kit_sourced_by_client"), css_class="col-12 col-md-6"),
                css_class="g-3",
            ),
            Row(Div(Field("additional_kit_info"), css_class="col-12"), css_class="g-3"),
            HTML('<h5 class="mt-4 mb-2">Flags</h5>'),
            Row(
                Div(Field("bespoke_project"), css_class="col-6 col-md-3"),
                Div(Field("report_to_third_party"), css_class="col-6 col-md-3"),
                Div(Field("is_time_limited"), css_class="col-6 col-md-3"),
                Div(Field("retest_included"), css_class="col-6 col-md-3"),
                css_class="g-3",
            ),
            Row(
                Div(Field("technically_complex_test"), css_class="col-6 col-md-3"),
                Div(Field("high_risk"), css_class="col-6 col-md-3"),
                css_class="g-3",
            ),
            Row(Div(Field("reasons_for_high_risk"), css_class="col-12"), css_class="g-3"),
            HTML('<h5 class="mt-4 mb-2">Restrictions</h5>'),
            Row(
                Div(Field("is_restricted"), css_class="col-12 col-md-6"),
                Div(Field("restricted_detail"), css_class="col-12 col-md-6"),
                css_class="g-3",
            ),
        )

    class Meta:
        model = Job
        fields = [
            "overview",
            "additional_kit_required",
            "kit_sourced_by_client",
            "additional_kit_info",
            "is_restricted",
            "restricted_detail",
            "bespoke_project",
            "report_to_third_party",
            "is_time_limited",
            "retest_included",
            "technically_complex_test",
            "high_risk",
            "reasons_for_high_risk",
        ]


class PhaseDeliverInlineForm(forms.ModelForm):
    """The three deliverable links.

    Unlike the scheduling/service fields (locked at In Progress via
    ``CHANGEABLE_FIELDS``), the deliverable links stay editable from In Progress
    all the way through to Delivered — testers keep deliverable locations current
    right up until the report is delivered. Governed by
    :attr:`PhaseStatuses.DELIVERABLE_EDITABLE_STATUSES`. Report counts and QA/
    delivery target dates live on the Scheduling section, not here.
    """

    def __init__(self, *args, **kwargs):
        from constance import config

        super(PhaseDeliverInlineForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.fields["linkDeliverable"].label = config.PHASE_LABEL_DELIVERABLE
        self.fields["linkTechData"].label = config.PHASE_LABEL_TECH_DATA
        self.fields["linkReportData"].label = config.PHASE_LABEL_REPORT_DATA

        # Lock once the phase is no longer in a deliverable-editable status
        # (before In Progress, or cancelled/postponed/deleted/archived).
        if self.instance.status not in PhaseStatuses.DELIVERABLE_EDITABLE_STATUSES:
            apply_status_lock(self, [])

        self.helper.layout = Layout(
            Row(Div(Field("linkDeliverable"), css_class="col-12"), css_class="g-3"),
            Row(Div(Field("linkReportData"), css_class="col-12"), css_class="g-3"),
            Row(Div(Field("linkTechData"), css_class="col-12"), css_class="g-3"),
        )

    class Meta:
        model = Phase
        fields = [
            "linkDeliverable",
            "linkTechData",
            "linkReportData",
        ]


class PhaseScopeFeedbackInlineForm(forms.ModelForm):

    def __init__(self, *args, **kwargs):
        super(PhaseScopeFeedbackInlineForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["feedback_scope_correct"].label = False

    class Meta:
        model = Phase
        fields = [
            # "feedback_scope",
            "feedback_scope_correct",
        ]


class PhaseTechQAInlineForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(PhaseTechQAInlineForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["techqa_report_rating"].label = False
        self.fields["techqa_report_rating"].required = False

    class Meta:
        model = Phase
        fields = [
            "techqa_report_rating",
        ]


class PhasePresQAInlineForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(PhasePresQAInlineForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["presqa_report_rating"].label = False

    class Meta:
        model = Phase
        fields = [
            "presqa_report_rating",
        ]


class ScopeForm(forms.ModelForm):

    def __init__(self, *args, **kwargs):
        super(ScopeForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.layout = Layout(
            Div(
                Div(HTML("<h5>General Details</h5>"), css_class="card-header"),
                Div(
                    Row(
                        Div(
                            FloatingField("overview"),
                            css_class="input-group input-group-dynamic",
                        ),
                        css_class="mx-3",
                    ),
                    css_class="card-body pt-3 px-0 pb-0",
                ),
                css_class="card mb-3",
            ),
            Div(
                Div(HTML("<h5>Kit Requirements</h5>"), css_class="card-header"),
                Div(
                    Row(
                        Column(
                            Div(
                                Field("additional_kit_required"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                        Column(
                            Div(
                                Field("kit_sourced_by_client"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                    ),
                    Row(
                        Div(
                            FloatingField("additional_kit_info"),
                            css_class="input-group input-group-dynamic",
                        ),
                        css_class="mx-3",
                    ),
                    css_class="card-body pt-3 px-0 pb-0",
                ),
                css_class="card mb-3",
            ),
            Div(
                Div(HTML("<h5>Restrictions</h5>"), css_class="card-header"),
                Div(
                    Row(
                        Column(
                            Div(
                                Field("is_restricted"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                        Column(
                            Div(
                                Field("restricted_detail"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                    ),
                    css_class="card-body pt-3 px-0 pb-0",
                ),
                css_class="card mb-3",
            ),
            Div(
                Div(HTML("<h5>Special Flags</h5>"), css_class="card-header"),
                Div(
                    Row(
                        Column(
                            Div(
                                Field("bespoke_project"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                        Column(
                            Div(
                                Field("report_to_third_party"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                        Column(
                            Div(
                                Field("is_time_limited"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                        Column(
                            Div(
                                Field("retest_included"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                    ),
                    Row(
                        Column(
                            Div(
                                Field("technically_complex_test"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                        Column(
                            Div(
                                Field("high_risk"),
                                css_class="input-group input-group-dynamic",
                            )
                        ),
                    ),
                    Row(
                        Div(
                            FloatingField("reasons_for_high_risk"),
                            css_class="input-group input-group-dynamic",
                        ),
                        css_class="mx-3",
                    ),
                    css_class="card-body pt-3 px-0 pb-0",
                ),
                css_class="card mb-3",
            ),
            Div(
                StrictButton(
                    "Save",
                    type="submit",
                    css_class="btn btn-outline-success ms-auto mb-0",
                ),
                css_class="button-row d-flex",
            ),
        )

    class Meta:
        model = Job
        fields = [
            "overview",
            "additional_kit_required",
            "kit_sourced_by_client",
            "additional_kit_info",
            "is_restricted",
            "restricted_detail",
            "bespoke_project",
            "report_to_third_party",
            "is_time_limited",
            "retest_included",
            "technically_complex_test",
            "high_risk",
            "reasons_for_high_risk",
        ]


# ---------------------------------------------------------------------------
# Section forms for the unified, inline section-based detail editors.
#
# JobForm / PhaseForm above remain for the full-page *create* views. On the
# detail pages each editable card is driven by one of these small per-section
# ModelForms, loaded into the shared #mainModal via js-load-modal-form. They
# reuse apply_status_lock() so every section respects the same status-based
# field locking as the monolithic forms.
# ---------------------------------------------------------------------------


def _user_select2():
    return s2forms.ModelSelect2Widget(
        attrs={
            "class": "select2-widget",
            "data-width": "100%",
            "data-minimum-input-length": 3,
            "data-ajax--url": "/autocomplete/users",
            "data-ajax--cache": "true",
            "data-ajax--type": "GET",
        },
        search_fields=[
            "first_name__icontains",
            "last_name__icontains",
            "email__icontains",
        ],
    )


class JobDetailsSectionForm(forms.ModelForm):
    """Job 'Details' card: identity, unit, dates and overview."""

    unit = forms.ModelChoiceField(
        queryset=OrganisationalUnit.objects.all(),
        widget=s2forms.Select2Widget(
            attrs={"class": "select2-widget", "data-width": "100%"}
        ),
    )
    overview = forms.CharField(
        required=False,
        label="Overview",
        widget=TinyMCE(
            attrs={
                "class": "tinymce",
                "data-tinymce": '{"height":"15rem","placeholder":"Write a description here..."}',
                "rows": 5,
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.fields["unit"].queryset = units_user_can_add_jobs_to(self.user)
        if "client" in self.fields:
            from .silo import visible_clients

            self.fields["client"].queryset = visible_clients(
                self.user, self.fields["client"].queryset
            )
        apply_status_lock(self, JobStatuses.CHANGEABLE_FIELDS[self.instance.status][1])
        self.helper.layout = Layout(
            Row(Div(Field("title"), css_class="col-12"), css_class="g-3"),
            Row(
                Div(Field("external_id"), css_class="col-12 col-md-4"),
                Div(Field("revenue"), css_class="col-12 col-md-4"),
                Div(Field("unit"), css_class="col-12 col-md-4"),
                css_class="g-3",
            ),
            Row(
                Div(Field("desired_start_date"), css_class="col-12 col-md-6"),
                Div(Field("desired_delivery_date"), css_class="col-12 col-md-6"),
                css_class="g-3",
            ),
            Row(Div(Field("overview"), css_class="col-12"), css_class="g-3"),
        )

    class Meta:
        model = Job
        fields = [
            "title",
            "external_id",
            "revenue",
            "unit",
            "desired_start_date",
            "desired_delivery_date",
            "overview",
        ]
        widgets = {
            "desired_start_date": DatePickerInput(),
            "desired_delivery_date": DatePickerInput(
                range_from="desired_start_date",
                options={"format": "YYYY-MM-DD", "allowInputToggle": True},
            ),
        }


class JobContactsSectionForm(forms.ModelForm):
    """Job 'Client & Contacts' card: client, POCs and account managers."""

    client = forms.ModelChoiceField(
        queryset=Client.objects.all(),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-width": "100%",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/clients",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )
    account_manager = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True), widget=_user_select2()
    )
    dep_account_manager = forms.ModelChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=_user_select2(),
    )
    # Searchable single-select POC + tag-style multi-select for additional
    # contacts, so contacts can be added/removed inline.
    primary_client_poc = forms.ModelChoiceField(
        required=False,
        queryset=Contact.objects.all(),
        widget=s2forms.Select2Widget(
            attrs={"class": "select2-widget", "data-width": "100%"}
        ),
    )
    additional_contacts = forms.ModelMultipleChoiceField(
        required=False,
        queryset=Contact.objects.all(),
        widget=s2forms.Select2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-width": "100%",
                "data-placeholder": "Add contacts…",
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        limit_client_choices(self, self.user)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        # POCs belong to the job's client.
        if self.instance and self.instance.client_id:
            poc_qs = Contact.objects.filter(company=self.instance.client)
        else:
            poc_qs = Contact.objects.all()
        self.fields["primary_client_poc"].queryset = poc_qs
        self.fields["additional_contacts"].queryset = poc_qs

        # POC fields aren't in CHANGEABLE_FIELDS; allow them whenever the client
        # itself is editable for this status.
        changeable = list(JobStatuses.CHANGEABLE_FIELDS[self.instance.status][1])
        if "client" in changeable:
            changeable += ["primary_client_poc", "additional_contacts"]
        apply_status_lock(self, changeable)
        self.helper.layout = Layout(
            Row(
                Div(Field("client"), css_class="col-12 col-md-6"),
                Div(Field("primary_client_poc"), css_class="col-12 col-md-6"),
                css_class="g-3",
            ),
            Row(Div(Field("additional_contacts"), css_class="col-12"), css_class="g-3"),
            Row(
                Div(Field("account_manager"), css_class="col-12 col-md-6"),
                Div(Field("dep_account_manager"), css_class="col-12 col-md-6"),
                css_class="g-3",
            ),
        )

    class Meta:
        model = Job
        fields = [
            "client",
            "primary_client_poc",
            "additional_contacts",
            "account_manager",
            "dep_account_manager",
        ]


class PhaseDetailsSectionForm(forms.ModelForm):
    """Phase 'Details' card: identity, service and scope-text fields."""

    service = forms.ModelChoiceField(
        queryset=Service.objects.all(), widget=_service_select2()
    )

    def __init__(self, *args, **kwargs):
        job = kwargs.pop("job", None)
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.fields["service"].required = True
        _setup_service_field(self, job)
        apply_status_lock(
            self, PhaseStatuses.CHANGEABLE_FIELDS[self.instance.status][1]
        )
        self.helper.layout = Layout(
            Row(
                Div(Field("phase_number"), css_class="col-6 col-md-3"),
                Div(Field("title"), css_class="col-6 col-md-9"),
                css_class="g-3",
            ),
            Row(Div(Field("service"), css_class="col-12"), css_class="g-3"),
            Row(Div(Field("description"), css_class="col-12"), css_class="g-3"),
            Row(
                Div(Field("test_target"), css_class="col-12 col-md-6"),
                Div(Field("comm_reqs"), css_class="col-12 col-md-6"),
                css_class="g-3",
            ),
        )

    class Meta:
        model = Phase
        fields = [
            "phase_number",
            "title",
            "service",
            "description",
            "test_target",
            "comm_reqs",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"class": "tinymce"}),
            "comm_reqs": forms.Textarea(attrs={"class": "tinymce"}),
            "test_target": forms.Textarea(attrs={"class": "tinymce"}),
        }


class PhaseSchedulingSectionForm(forms.ModelForm):
    """Phase 'Scheduling' card: dates, onsite flags, location, restrictions."""

    def __init__(self, *args, **kwargs):
        kwargs.pop("job", None)
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        for date_field in (
            "desired_start_date",
            "desired_delivery_date",
            "due_to_techqa_set",
            "due_to_presqa_set",
        ):
            self.fields[date_field].widget = DatePickerInput(
                options={"format": "YYYY-MM-DD", "allowInputToggle": True}
            )
            self.fields[date_field].required = False
        apply_status_lock(
            self, PhaseStatuses.CHANGEABLE_FIELDS[self.instance.status][1]
        )
        self.helper.layout = Layout(
            Row(
                Div(Field("desired_start_date"), css_class="col-12 col-md-6"),
                Div(Field("desired_delivery_date"), css_class="col-12 col-md-6"),
                css_class="g-3",
            ),
            Row(
                Div(Field("due_to_techqa_set"), css_class="col-12 col-md-6"),
                Div(Field("due_to_presqa_set"), css_class="col-12 col-md-6"),
                css_class="g-3",
            ),
            Row(
                Div(Field("is_testing_onsite"), css_class="col-12 col-md-4"),
                Div(Field("is_reporting_onsite"), css_class="col-12 col-md-4"),
                Div(Field("report_to_be_left_on_client_site"), css_class="col-12 col-md-4"),
                css_class="g-3",
            ),
            Row(
                Div(Field("number_of_reports"), css_class="col-12 col-md-4"),
                css_class="g-3",
            ),
            Row(Div(Field("location"), css_class="col-12"), css_class="g-3"),
            Row(
                Div(Field("scheduling_requirements"), css_class="col-12 col-md-6"),
                Div(Field("prerequisites"), css_class="col-12 col-md-6"),
                css_class="g-3",
            ),
            Row(Div(Field("restrictions"), css_class="col-12"), css_class="g-3"),
        )

    class Meta:
        model = Phase
        fields = [
            "desired_start_date",
            "desired_delivery_date",
            "due_to_techqa_set",
            "due_to_presqa_set",
            "number_of_reports",
            "report_to_be_left_on_client_site",
            "is_testing_onsite",
            "is_reporting_onsite",
            "location",
            "restrictions",
            "scheduling_requirements",
            "prerequisites",
        ]
        widgets = {
            "location": forms.Textarea(attrs={"class": "tinymce"}),
            "restrictions": forms.Textarea(attrs={"class": "tinymce"}),
            "scheduling_requirements": forms.Textarea(attrs={"class": "tinymce"}),
            "prerequisites": forms.Textarea(attrs={"class": "tinymce"}),
        }


class PhaseHoursSectionForm(forms.ModelForm):
    """Phase 'Hours' card: the eight scoped-hours fields."""

    HOURS_FIELDS = [
        "delivery_hours",
        "reporting_hours",
        "mgmt_hours",
        "qa_hours",
        "oversight_hours",
        "debrief_hours",
        "contingency_hours",
        "other_hours",
    ]

    def __init__(self, *args, **kwargs):
        kwargs.pop("job", None)
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        for field in self.HOURS_FIELDS:
            self.fields[field].label = ""
            self.fields[field].widget.attrs["class"] = "time-input"
            self.fields[field].widget.attrs["oninput"] = "updateTotals()"
        apply_status_lock(
            self, PhaseStatuses.CHANGEABLE_FIELDS[self.instance.status][1]
        )

    class Meta:
        model = Phase
        fields = [
            "delivery_hours",
            "reporting_hours",
            "mgmt_hours",
            "qa_hours",
            "oversight_hours",
            "debrief_hours",
            "contingency_hours",
            "other_hours",
        ]


class MergeClientForm(forms.Form):
    client_to_merge = forms.ModelChoiceField(
        queryset=Client.objects.all(),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/clients",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
        required=True,
    )

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        super(MergeClientForm, self).__init__(*args, **kwargs)
        if user is not None and not user.is_superuser:
            # Restrict validatable choices to clients the user can see (matching
            # the autocomplete's view_client scope). The view still re-checks
            # change/delete perms on the target and reports a friendly error.
            from .silo import visible_clients

            self.fields["client_to_merge"].queryset = visible_clients(
                user, get_objects_for_user(user, "jobtracker.view_client", Client)
            )
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("client_to_merge", style="width: 100%;"),
        )

    class Meta:
        fields = ("client_to_merge",)


class ClientForm(forms.ModelForm):
    account_managers = forms.ModelMultipleChoiceField(
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    tech_account_managers = forms.ModelMultipleChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    #: Lifting a restriction exposes the client to everyone: only people who
    #: can assign its account managers (or superusers) may. Anyone editing a
    #: client may restrict it.
    UNRESTRICT_PERM = "jobtracker.assign_account_managers_client"

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user", None)
        super(ClientForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.can_unrestrict = bool(self.user and self.user.has_perm(self.UNRESTRICT_PERM))
        if self.instance.pk and self.instance.is_restricted and not self.can_unrestrict:
            self.fields["is_restricted"].disabled = True
            self.fields["is_restricted"].help_text = (
                "Only people who can assign this client's account managers can lift "
                "the restriction."
            )
        self.fields["name"].label = False
        self.fields["short_name"].label = False
        self.fields["specific_requirements"].label = False
        self.fields["specific_reporting_requirements"].label = False
        self.fields["account_managers"].label = False
        self.fields["tech_account_managers"].label = False
        # Not "Restricted": that's a job's protective marking.
        self.fields["is_restricted"].label = "Restricted client"

    def clean(self):
        cleaned = super().clean()
        if (
            cleaned.get("is_restricted")
            and not (self.instance.pk and self.instance.is_restricted)
            and self.user is not None
        ):
            from .silo import involved_client_ids, restricted_clients_apply

            if not restricted_clients_apply(self.user):
                return cleaned  # silos off (nothing is hidden) or a superuser

            managers = set(cleaned.get("account_managers") or ()) | set(
                cleaned.get("tech_account_managers") or ()
            )
            involved = self.instance.pk and self.instance.pk in involved_client_ids(self.user)
            if self.user not in managers and not involved:
                # Restricting hides the client from everyone not involved with
                # it: the person doing it would lose it straight away.
                self.add_error(
                    "is_restricted",
                    "Add yourself as an account manager (or tech account manager) to "
                    "restrict this client, or you won't be able to see it afterwards.",
                )
        return cleaned

    class Meta:
        model = Client
        fields = [
            "name",
            "short_name",
            "specific_reporting_requirements",
            "specific_requirements",
            "account_managers",
            "tech_account_managers",
            "is_restricted",
        ]


class ClientOnboardingConfigForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(ClientOnboardingConfigForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["onboarding_requirements"].label = "Requirements"
        self.helper.layout = Layout(
            Div(
                Row(
                    Column(
                        Div(
                            Field("onboarding_required"),
                            css_class="input-group input-group-dynamic",
                        ),
                        Div(
                            Field("onboarding_reoccurring_renewal"),
                            css_class="input-group input-group-dynamic",
                        ),
                    ),
                    Column(
                        Div(
                            FloatingField("onboarding_reqs_renewal"),
                            css_class="input-group input-group-dynamic",
                        ),
                        Div(
                            FloatingField("onboarding_reqs_reminder_days"),
                            css_class="input-group input-group-dynamic",
                        ),
                    ),
                ),
                Row(
                    Field("onboarding_requirements"),
                ),
                css_class="card-body p-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="card-footer pt-0 p-3",
            ),
        )

    class Meta:
        model = Client
        fields = [
            "onboarding_required",
            "onboarding_reoccurring_renewal",
            "onboarding_requirements",
            "onboarding_reqs_renewal",
            "onboarding_reqs_reminder_days",
        ]


class ClientOnboardingUserForm(forms.ModelForm):

    user = forms.ModelChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    def clean(self):
        cleaned_data = super().clean()
        onboarded = cleaned_data.get("onboarded")
        offboarded = cleaned_data.get("offboarded")

        if onboarded and offboarded and offboarded < onboarded:
            self.add_error(
                "offboarded", "This can not be set before the onboarding date"
            )

        # Prevent duplicate active/pending/stale records for the same user+client
        user = cleaned_data.get("user")
        if user and self.client:
            from django.db.models import Q

            existing = ClientOnboarding.objects.filter(
                client=self.client,
                user=user,
            ).exclude(pk=self.instance.pk)
            non_offboarded = existing.filter(
                Q(offboarded__isnull=True) | Q(offboarded__gte=timezone.now())
            )
            if non_offboarded.exists():
                self.add_error(
                    "user",
                    "This user already has an active, pending, or stale onboarding "
                    "record for this client. Offboard them first before re-onboarding.",
                )

    def __init__(self, *args, **kwargs):
        self.client = kwargs.pop("client", None)
        super(ClientOnboardingUserForm, self).__init__(*args, **kwargs)
        if self.client:
            self.instance.client = self.client
        self.helper = FormHelper(self)
        self.fields["reqs_completed"].required = False
        self.fields["offboarded"].required = False
        self.helper.layout = Layout(
            Div(
                Row(
                    Field("user", style="width: 100%;"),
                ),
                Row(
                    Column(Div(Field("onboarded"))),
                    Column(Div(Field("reqs_completed"))),
                    Column(Div(Field("offboarded"))),
                ),
                css_class="card-body p-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="card-footer pt-0 p-3",
            ),
        )

    class Meta:
        model = ClientOnboarding
        fields = [
            "user",
            "onboarded",
            "reqs_completed",
            "offboarded",
        ]
        widgets = {
            "onboarded": DatePickerInput(),
            "reqs_completed": DatePickerInput(),
            "offboarded": DatePickerInput(),
        }


class ClientContactForm(forms.ModelForm):

    def __init__(self, *args, **kwargs):
        client = None
        if "client" in kwargs:
            client = kwargs.pop("client")
        super(ClientContactForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["salutation"].label = False
        self.fields["first_name"].label = False
        self.fields["last_name"].label = False

        self.fields["jobtitle"].label = False
        self.fields["department"].label = False

        self.fields["phone"].label = False
        self.fields["mobile"].label = False
        self.fields["email"].label = False

    class Meta:
        model = Contact
        fields = [
            "salutation",
            "first_name",
            "last_name",
            "jobtitle",
            "department",
            "phone",
            "mobile",
            "email",
        ]


class ClientFrameworkForm(forms.ModelForm):
    start_date = forms.DateField(
        widget=DatePickerInput(),
    )
    end_date = forms.DateField(
        required=False,
        widget=DatePickerInput(
            range_from="start_date",
            options={"format": "YYYY-MM-DD", "allowInputToggle": True},
        ),
    )

    previous_code = forms.ChoiceField(
        choices=FrameworkAgreement.PREVIOUS_CODE_CHOICES,
        initial=FrameworkAgreement.PREVIOUS_CODE_CLOSE,
        required=False,
        widget=forms.RadioSelect,
        label="If you change the WBS, the current one on this framework's jobs:",
    )

    def __init__(self, *args, **kwargs):
        client = kwargs.pop("client", None)
        user = kwargs.pop("user", None)
        super(ClientFrameworkForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        if client is None and self.instance.pk:
            client = self.instance.client
        if not self.instance.billing_code_id:
            # Nothing to replace yet.
            del self.fields["previous_code"]
        # Open codes for this client or client-less (internal WBS) codes that
        # the user can reach; the current code stays valid even if it has
        # since been closed.
        base = BillingCode.objects.for_user(user) if user is not None else BillingCode.objects.none()
        codes = Q(is_closed=False) & (Q(client=client) | Q(client__isnull=True))
        allowed = Q(pk__in=base.filter(codes).values("pk"))
        if self.instance.billing_code_id:
            allowed |= Q(pk=self.instance.billing_code_id)
        code_qs = BillingCode.objects.filter(allowed).select_related("client")
        ac_url = reverse("billingcode-autocomplete")
        if client is not None:
            ac_url += "?client={}".format(client.pk)
        self.fields["billing_code"].queryset = code_qs
        self.fields["billing_code"].widget = s2forms.ModelSelect2Widget(
            queryset=code_qs,
            search_fields=["code__icontains"],
            attrs={
                "class": "select2-widget form-select",
                "data-minimum-input-length": 0,
                "data-ajax--url": ac_url,
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
                "data-placeholder": "No WBS / billing code",
                "data-allow-clear": "true",
                "data-width": "100%",
            },
        )
        self.fields["billing_code"].label = False
        self.fields["name"].required = True
        self.fields["start_date"].required = True
        self.fields["total_days"].required = True
        self.fields["name"].label = False
        self.fields["start_date"].label = False
        self.fields["end_date"].label = False

        self.fields["total_days"].label = False

        # self.fields['allow_over_allocation'].label = True
        # self.fields['closed'].label = False

    class Meta:
        model = FrameworkAgreement
        fields = [
            "name",
            "start_date",
            "end_date",
            "total_days",
            "allow_over_allocation",
            "closed",
            "billing_code",
        ]


class OrganisationalUnitMemberForm(forms.ModelForm):
    member = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    def __init__(self, *args, **kwargs):
        org_unit = kwargs.pop("org_unit", None)
        super(OrganisationalUnitMemberForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("member", style="width: 100%;"),
        )
        # self.fields['name'].label = False
        # self.fields['description'].label = False
        # self.fields['special_requirements'].label = False
        self.fields["member"].label = False

    class Meta:
        model = OrganisationalUnitMember
        fields = [
            "member",
        ]


class OrganisationalUnitFinanceSettingsForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(OrganisationalUnitFinanceSettingsForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.layout = Layout(
            Div(
                Row(
                    Div(
                        Field("support_premium_default"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )

    class Meta:
        model = OrganisationalUnit
        fields = ("support_premium_default",)


def _modal_layout(*fields, submit="Save"):
    """Standard modal body + footer layout for the small finance forms."""
    return Layout(
        Div(
            *[
                Row(Div(Field(f), css_class="input-group input-group-dynamic"))
                for f in fields
            ],
            css_class="modal-body pt-3",
        ),
        Div(
            Div(
                StrictButton(
                    submit,
                    type="submit",
                    css_class="btn btn-outline-success ms-auto mb-0",
                ),
                css_class="button-row d-flex",
            ),
            css_class="modal-footer",
        ),
    )


class SupportProfileForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        self.unit = kwargs.pop("unit", None)
        super(SupportProfileForm, self).__init__(*args, **kwargs)
        self.fields["description"].widget = forms.Textarea(attrs={"rows": 2})
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = _modal_layout(
            "name", "description", "premium_percent", "is_default"
        )

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        unit = self.unit or getattr(self.instance, "unit", None)
        if name and unit is not None:
            clash = SupportProfile.objects.filter(unit=unit, name__iexact=name)
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise forms.ValidationError(
                    "This unit already has a profile called {}.".format(name)
                )
        return name

    class Meta:
        model = SupportProfile
        fields = ("name", "description", "premium_percent", "is_default")


class JobSupportProfileForm(forms.Form):
    """Choose (or switch) a job's support profile, and — for finance users —
    the job-level premium override."""

    profile = forms.ModelChoiceField(
        queryset=SupportProfile.objects.none(),
        label="Support profile",
    )
    replace = forms.BooleanField(
        required=False,
        initial=True,
        label="Remove people who aren't in this profile",
        help_text="People who have already cashed out hours are always kept.",
    )
    overwrite = forms.BooleanField(
        required=False,
        label="Also overwrite manually-edited rows",
    )
    support_premium_override = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=5,
        decimal_places=2,
        label="Premium override (%)",
        help_text="Blank = use the profile's premium (or the unit default).",
    )

    def __init__(self, *args, **kwargs):
        job = kwargs.pop("job")
        can_set_premium = kwargs.pop("can_set_premium", False)
        super(JobSupportProfileForm, self).__init__(*args, **kwargs)
        self.fields["profile"].queryset = SupportProfile.objects.filter(unit=job.unit)
        self.fields["profile"].initial = (
            job.support_profile_id or getattr(job.unit.get_default_support_profile(), "pk", None)
        )
        fields = ["profile", "replace", "overwrite"]
        if can_set_premium:
            self.fields["support_premium_override"].initial = job.support_premium_override
            fields.append("support_premium_override")
        else:
            del self.fields["support_premium_override"]
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = _modal_layout(*fields, submit="Apply")


class JobSupportPremiumForm(forms.ModelForm):
    """Finance-only: override (or clear) a job's support-pool premium %.

    Surfaced on the job Sales tab so jobs with a different support rate can be
    set without going through the apply-profile flow. Blank clears the override
    and falls back to the profile / unit / global default.
    """

    class Meta:
        model = Job
        fields = ("support_premium_override",)
        widgets = {
            "support_premium_override": forms.NumberInput(
                attrs={"step": "0.01", "min": "0", "class": "form-control"}
            ),
        }


class SupportTemplateMemberForm(forms.ModelForm):
    user = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    def __init__(self, *args, **kwargs):
        self.profile = kwargs.pop("profile", None)
        super(SupportTemplateMemberForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.layout = Layout(
            Div(
                Row(Div(Field("user", style="width: 100%;"))),
                Row(Div(Field("role"), css_class="input-group input-group-dynamic")),
                Row(
                    Div(
                        Field("profile_percent"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )

    def clean_user(self):
        # ``profile`` isn't a form field, so ModelForm.validate_unique can't see
        # the (profile, user) clash — check it here rather than 500 on save.
        user = self.cleaned_data.get("user")
        profile = self.profile or getattr(self.instance, "profile", None)
        if user and profile is not None:
            clash = OrganisationalUnitSupportTemplateMember.objects.filter(
                profile=profile, user=user
            )
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise forms.ValidationError(
                    "{} is already in the {} profile.".format(user, profile.name)
                )
        return user

    class Meta:
        model = OrganisationalUnitSupportTemplateMember
        fields = ("user", "role", "profile_percent")


class UserCostForm(forms.ModelForm):
    """Add a new date-effective loaded cost rate for a user.

    ``user`` is fixed by the view (the person whose rate is being set), so the
    form only captures the effective date and rate — a new row per change keeps
    the history.
    """

    def __init__(self, *args, user=None, **kwargs):
        super(UserCostForm, self).__init__(*args, **kwargs)
        self.target_user = user
        if user is not None:
            self.instance.user = user
        self.fields["effective_from"].required = True
        self.fields["cost_per_hour"].required = True
        self.helper = FormHelper(self)
        self.helper.layout = Layout(
            Div(
                Row(
                    Column(
                        Div(
                            Field("effective_from"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                    Column(
                        Div(
                            Field("cost_per_hour"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                ),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save rate",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )

    def clean_cost_per_hour(self):
        cost = self.cleaned_data.get("cost_per_hour")
        if cost is not None and cost <= 0:
            raise forms.ValidationError("Rate must be greater than zero.")
        return cost

    def clean_effective_from(self):
        effective_from = self.cleaned_data.get("effective_from")
        if (
            effective_from
            and self.target_user is not None
            and UserCost.objects.filter(
                user=self.target_user, effective_from=effective_from
            ).exists()
        ):
            raise forms.ValidationError(
                "A rate already starts on this date. Pick another date."
            )
        return effective_from

    class Meta:
        model = UserCost
        fields = ("effective_from", "cost_per_hour")
        widgets = {
            "effective_from": forms.DateInput(attrs={"type": "date"}),
        }


_ROLE_CEILING_ERROR = (
    "You can only assign roles whose permissions you hold in this unit."
)


class OrganisationalUnitMemberRolesForm(forms.ModelForm):
    roles = forms.ModelMultipleChoiceField(
        queryset=OrganisationalUnitRole.objects.all(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-ajax--url": "/autocomplete/org-unit-roles",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        org_unit = kwargs.pop("org_unit", None)
        requesting_user = kwargs.pop("requesting_user", None)
        super(OrganisationalUnitMemberRolesForm, self).__init__(*args, **kwargs)
        if org_unit is not None and requesting_user is not None:
            self.fields["roles"].queryset = org_unit.assignable_roles(requesting_user)
            self.fields["roles"].error_messages["invalid_choice"] = _ROLE_CEILING_ERROR
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("roles", style="width: 100%;"),
        )

    class Meta:
        model = OrganisationalUnitMember
        fields = [
            "roles",
        ]


class PreloadUnitMemberForm(forms.Form):
    """Pre-load (or add an existing) user into a unit with site + unit roles.

    A real ``User`` row is created up-front keyed on email so that first login
    (SSO or local) adopts the pre-assigned roles. Unit managers without the
    global ``chaotica_utils.manage_user`` permission may only grant the default
    site role, so the site-role field is hidden for them.
    """

    email = forms.EmailField(required=True, label="Email Address")
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    site_role = forms.ModelChoiceField(
        queryset=Group.objects.filter(name__startswith=settings.GLOBAL_GROUP_PREFIX),
        required=False,
        label="Site Role",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    unit_roles = forms.ModelMultipleChoiceField(
        queryset=OrganisationalUnitRole.objects.all(),
        required=False,
        label="Unit Roles",
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-ajax--url": "/autocomplete/org-unit-roles",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )
    send_email = forms.BooleanField(
        required=False,
        initial=False,
        label="Email the user to let them know they have access",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args, **kwargs):
        self.requesting_user = kwargs.pop("requesting_user", None)
        self.org_unit = kwargs.pop("org_unit", None)
        super().__init__(*args, **kwargs)

        self.can_assign_site_roles = bool(
            self.requesting_user
            and self.requesting_user.has_perm("chaotica_utils.manage_user")
        )
        if self.org_unit is not None and self.requesting_user is not None:
            self.fields["unit_roles"].queryset = self.org_unit.assignable_roles(
                self.requesting_user
            )
            self.fields["unit_roles"].error_messages["invalid_choice"] = (
                _ROLE_CEILING_ERROR
            )

        # Default unit role = the flagged default_role (Consultant)
        default_unit_role = OrganisationalUnitRole.objects.filter(
            default_role=True
        ).first()
        if default_unit_role:
            self.fields["unit_roles"].initial = [default_unit_role.pk]

        if self.can_assign_site_roles:
            self.fields["site_role"].initial = self.get_default_site_group()
        else:
            # Unit managers can only grant the default "User" site role.
            self.fields.pop("site_role", None)

        self.helper = FormHelper(self)
        self.helper.form_tag = False
        layout_fields = [
            Row(
                Column(FloatingField("first_name")),
                Column(FloatingField("last_name")),
            ),
            Row(Column(FloatingField("email"))),
        ]
        if self.can_assign_site_roles:
            layout_fields.append(Field("site_role"))
        layout_fields.append(Field("unit_roles", style="width: 100%;"))
        layout_fields.append(Field("send_email"))
        self.helper.layout = Layout(*layout_fields)

    @staticmethod
    def get_default_site_group():
        """Return the Group for the default ("User") global role, if it exists."""
        name = settings.GLOBAL_GROUP_PREFIX + dict(GlobalRoles.CHOICES).get(
            GlobalRoles.DEFAULT_ROLE, "User"
        )
        return Group.objects.filter(name=name).first()

    def clean_email(self):
        from chaotica_utils.utils import validate_email_domain

        email = validate_email_domain(self.cleaned_data.get("email"))
        if (
            self.requesting_user is not None
            and not self.requesting_user.is_superuser
            and (email or "").strip().lower() == (self.requesting_user.email or "").lower()
        ):
            raise forms.ValidationError("You can't pre-load yourself.")
        return email


class ImportUnitMembersForm(forms.Form):
    """Bulk pre-load unit members from a CSV file."""

    csv_file = forms.FileField(
        label="CSV File",
        help_text="Columns: email (required), first_name, last_name, site_role, unit_roles",
        widget=forms.FileInput(attrs={"class": "form-control", "accept": ".csv"}),
    )
    send_email = forms.BooleanField(
        required=False,
        initial=False,
        label="Email each user to let them know they have access",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def clean_csv_file(self):
        csv_file = self.cleaned_data.get("csv_file")

        if not csv_file:
            raise forms.ValidationError("Please select a CSV file")

        if not csv_file.name.endswith(".csv"):
            raise forms.ValidationError("File must be a CSV file")

        # Limit to 5MB
        if csv_file.size > 5 * 1024 * 1024:
            raise forms.ValidationError("File size must be less than 5MB")

        return csv_file


class UnitCategoryForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False

    class Meta:
        model = UnitCategory
        fields = ["name", "description", "order", "is_siloed", "share_schedules"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class OrganisationalUnitForm(forms.ModelForm):
    description = forms.CharField(
        required=False,
        widget=TinyMCE(
            attrs={
                "class": "tinymce",
                "data-tinymce": '{"height":"15rem","placeholder":"Write a description here..."}',
                "rows": 5,
            },
        ),
    )
    special_requirements = forms.CharField(
        required=False,
        widget=TinyMCE(
            attrs={
                "class": "tinymce",
                "data-tinymce": '{"height":"15rem","placeholder":"Write an special requirements of this team here..."}',
                "rows": 5,
            },
        ),
    )
    leads = forms.ModelMultipleChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )
    image = forms.FileField(
        label="Image",
        required=False,
    )
    service_categories = forms.ModelMultipleChoiceField(
        required=False,
        queryset=ServiceCategory.objects.all(),
        label="Service categories offered",
        help_text="Optional. Listed first in this unit's service pickers (and, "
        "with the 'restrict service categories' setting on, reserved to the "
        "units that offer them).",
        widget=s2forms.Select2MultipleWidget(
            attrs={"class": "select2-widget", "data-width": "100%"}
        ),
    )

    #: Who sees the unit's work (silos) is a site decision, not the unit's:
    #: these need change_unitcategory (a unit Manager can't un-silo their unit).
    VISIBILITY_FIELDS = ("category", "silo_mode", "share_schedules_mode")

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        super(OrganisationalUnitForm, self).__init__(*args, **kwargs)
        self.can_edit_visibility = bool(
            user and user.has_perm("jobtracker.change_unitcategory")
        )
        if not self.can_edit_visibility:
            for name in self.VISIBILITY_FIELDS:
                self.fields[name].disabled = True
                self.fields[name].help_text = (
                    "Only people who manage unit categories can change this."
                )

        if getattr(settings, "CLAMAV_ENABLED", True):
            self.fields["image"].validators.append(validate_file_infection)

        self.helper = FormHelper(self)
        self.fields["name"].label = False
        self.fields["description"].label = False
        self.fields["special_requirements"].label = False
        self.fields["leads"].label = False

    class Meta:
        model = OrganisationalUnit
        fields = [
            "name",
            "description",
            "leads",
            "image",
            "special_requirements",
            "service_categories",
            "category",
            "silo_mode",
            "share_schedules_mode",
            "targetProfit",
            "businessHours_startTime",
            "businessHours_endTime",
            "businessHours_lunch_startTime",
            "businessHours_lunch_endTime",
            "businessHours_days",
            "businessHours_timezone",
        ]
        widgets = {
            "businessHours_days": forms.TextInput(),
            "businessHours_startTime": TimePickerInput(
                options={"allowInputToggle": True}
            ),
            "businessHours_endTime": TimePickerInput(
                range_from="businessHours_startTime", options={"allowInputToggle": True}
            ),
            "businessHours_lunch_startTime": TimePickerInput(
                options={"allowInputToggle": True}
            ),
            "businessHours_lunch_endTime": TimePickerInput(
                range_from="businessHours_lunch_startTime",
                options={"allowInputToggle": True},
            ),
        }


class QualificationForm(forms.ModelForm):
    # ``demonstrated_skills`` is edited through the QualificationSkill inline
    # formset (skill + suggested rating), not a flat multiselect — see
    # QualificationSkillFormSet below and the qualification_form template.

    def __init__(self, *args, **kwargs):
        super(QualificationForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["name"].label = False
        self.fields["short_name"].label = False
        self.fields["url"].label = False
        self.fields["guidance_url"].label = False
        self.fields["validity_period"].label = False
        self.fields["tags"].label = False
        self.fields["description"].label = False
        self.fields["awarding_body"].label = False
        self.fields["awarding_body"].widget.attrs["class"] = "form-select"

    class Meta:
        model = Qualification
        fields = [
            "awarding_body",
            "name",
            "short_name",
            "tags",
            "description",
            "validity_period",
            "verification_required",
            "url",
            "guidance_url",
        ]


class QualificationSkillForm(forms.ModelForm):
    """One skill this qualification evidences, with the rating it suggests —
    the row form for the inline formset on the qualification editor."""

    skill = forms.ModelChoiceField(
        queryset=Skill.objects.all().select_related("category"),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-width": "100%",
                "data-ajax--url": "/autocomplete/skills",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=["name__icontains", "category__name__icontains"],
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["skill"].label = False
        self.fields["suggested_rating"].label = False
        self.fields["suggested_rating"].widget.attrs["class"] = "form-select form-select-sm"

    class Meta:
        model = QualificationSkill
        fields = ["skill", "suggested_rating"]


QualificationSkillFormSet = forms.inlineformset_factory(
    Qualification,
    QualificationSkill,
    form=QualificationSkillForm,
    extra=1,
    can_delete=True,
)


class QualificationSelect2Widget(s2forms.ModelSelect2Widget):
    search_fields = ["name__icontains"]  # fallback, not actually used

    def filter_queryset(self, request, term, queryset=None, **kwargs):
        if queryset is None:
            queryset = self.get_queryset()
        q = term.lower()
        return queryset.annotate(
            lower_name=Lower("name"),
            lower_short_name=Lower("short_name"),
        ).filter(Q(lower_name__contains=q) | Q(lower_short_name__contains=q))


class QualificationSelect2MultipleWidget(s2forms.ModelSelect2MultipleWidget):
    search_fields = ["name__icontains"]  # fallback, not actually used

    def filter_queryset(self, request, term, queryset=None, **kwargs):
        if queryset is None:
            queryset = self.get_queryset()
        q = term.lower()
        return queryset.annotate(
            lower_name=Lower("name"),
            lower_short_name=Lower("short_name"),
        ).filter(Q(lower_name__contains=q) | Q(lower_short_name__contains=q))


class OwnQualificationRecordForm(forms.ModelForm):

    qualification = forms.ModelChoiceField(
        required=True,
        queryset=Qualification.objects.all(),
        widget=QualificationSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
            },
        ),
    )

    attempt_date = forms.DateField(
        required=False,
        widget=DatePickerInput(),
    )
    awarded_date = forms.DateField(
        required=False,
        widget=DatePickerInput(),
    )
    lapse_date = forms.DateField(
        required=False,
        widget=DatePickerInput(),
    )

    def __init__(self, *args, **kwargs):
        super(OwnQualificationRecordForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)

        # Restrict status choices based on current status
        current_status = self.instance.status if self.instance.pk else None
        allowed = QualificationStatus.ALLOWED_TRANSITIONS.get(current_status, [])
        valid_statuses = set(allowed)
        if current_status is not None:
            valid_statuses.add(current_status)
        self.fields["status"].choices = [
            (val, label)
            for val, label in QualificationStatus.CHOICES
            if val in valid_statuses
        ]

        # Build layout rows based on current status
        # For early statuses, hide awarded-specific fields
        awarded_fields = [
            QualificationStatus.AWARDED,
            QualificationStatus.LAPSED,
        ]
        show_awarded_fields = current_status in awarded_fields or (
            allowed and QualificationStatus.AWARDED in allowed
        )

        layout_rows = [
            Row(
                Column(Field("qualification", style="width: 100%;")),
            ),
            Row(
                Column(
                    Div(
                        FloatingField("status"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
            ),
            Row(
                Column(
                    Div(
                        Field("attempt_date"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
            ),
        ]

        if show_awarded_fields:
            layout_rows.append(
                Row(
                    Column(
                        Div(
                            Field("awarded_date"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                    Column(
                        Div(
                            Field("lapse_date"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                ),
            )
            layout_rows.append(
                Row(
                    Column(
                        Div(
                            Field("certificate_number"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                ),
            )
            layout_rows.append(
                Row(
                    Column(
                        Div(
                            Field("certificate_file"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                ),
            )

        layout_rows.append(
            Row(
                Column(
                    Div(
                        Field("notes", rows=2),
                        css_class="input-group input-group-dynamic",
                    )
                ),
            ),
        )

        self.helper.layout = Layout(
            Div(
                *layout_rows,
                css_class="card-body p-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="card-footer pt-0 p-3",
            ),
        )

    class Meta:
        model = QualificationRecord
        fields = [
            "qualification",
            "status",
            "attempt_date",
            "awarded_date",
            "lapse_date",
            "certificate_number",
            "notes",
            "certificate_file",
        ]


class AwardingBodyForm(forms.ModelForm):

    def __init__(self, *args, **kwargs):
        super(AwardingBodyForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["name"].label = False
        self.fields["description"].label = False
        self.fields["url"].label = False

    class Meta:
        model = AwardingBody
        fields = ["name", "description", "url", "logo"]


class BillingCodeForm(forms.ModelForm):
    client = forms.ModelChoiceField(
        required=False,
        queryset=Client.objects.all(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/clients",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        super(BillingCodeForm, self).__init__(*args, **kwargs)
        limit_client_choices(self)
        self.helper = FormHelper(self)
        self.fields["code"].label = False
        self.fields["client"].label = False

        # self.fields['is_chargeable'].label = False
        # self.fields['is_recoverable'].label = False
        # self.fields['is_closed'].label = False
        self.fields["region"].label = False

    class Meta:
        model = BillingCode
        fields = [
            "code",
            "client",
            "is_chargeable",
            "is_recoverable",
            "is_internal",
            "is_closed",
            "region",
        ]


class ProjectForm(forms.ModelForm):
    primary_poc = forms.ModelChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )
    unit = forms.ModelChoiceField(
        required=False,
        queryset=OrganisationalUnit.objects.all(),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/org-units",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )
    client = forms.ModelChoiceField(
        required=False,
        queryset=Client.objects.all(),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/clients",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    overview = forms.CharField(
        required=False,
        widget=TinyMCE(
            attrs={
                "class": "tinymce",
                "data-tinymce": '{"height":"15rem","placeholder":"Write a description here..."}',
                "rows": 5,
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        super(ProjectForm, self).__init__(*args, **kwargs)
        limit_client_choices(self)
        self.helper = FormHelper(self)
        self.fields["title"].label = False
        self.fields["overview"].label = False

        self.fields["primary_poc"].label = False
        self.fields["status"].label = False
        self.fields["unit"].label = False

    class Meta:
        model = Project
        fields = [
            "title",
            "overview",
            "primary_poc",
            "status",
            "state",
            "deliverable",
            "unit",
            "client",
            "desired_start_date",
            "desired_delivery_date",
        ]
        widgets = {
            "desired_start_date": DatePickerInput(),
            "desired_delivery_date": DatePickerInput(range_from="desired_start_date"),
        }


class TeamForm(forms.ModelForm):
    owners = forms.ModelMultipleChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    profile_image = forms.FileField(
        label="Profile Image",
        required=False,
    )
    cover_image = forms.FileField(
        label="Cover Image",
        required=False,
    )

    description = forms.CharField(
        required=False,
        widget=TinyMCE(
            attrs={
                "class": "tinymce",
                "data-tinymce": '{"height":"15rem","placeholder":"Write a description here..."}',
                "rows": 5,
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        super(TeamForm, self).__init__(*args, **kwargs)

        if getattr(settings, "CLAMAV_ENABLED", True):
            self.fields["profile_image"].validators.append(validate_file_infection)

        if getattr(settings, "CLAMAV_ENABLED", True):
            self.fields["cover_image"].validators.append(validate_file_infection)

        self.helper = FormHelper(self)
        self.fields["name"].label = False
        self.fields["description"].label = False

        self.fields["owners"].label = False
        self.fields["is_hidden"].label = False
        self.fields["profile_image"].label = False
        self.fields["cover_image"].label = False

    class Meta:
        model = Team
        fields = [
            "name",
            "description",
            "owners",
            "is_hidden",
            "profile_image",
            "cover_image",
        ]


class AddTeamMemberForm(forms.ModelForm):
    user = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    def __init__(self, *args, **kwargs):
        team = kwargs.pop("team", None)
        super(AddTeamMemberForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("user", style="width: 100%;"),
        )
        self.fields["user"].label = False

    class Meta:
        model = TeamMember
        fields = [
            "user",
        ]


class BulkAddTeamMemberForm(forms.Form):
    emails = forms.CharField(
        widget=forms.Textarea(
            attrs={
                "rows": 6,
                "placeholder": "Enter email addresses, one per line or separated by commas",
                "class": "form-control",
            }
        ),
        help_text="Paste email addresses separated by commas, semicolons, or one per line.",
    )

    def __init__(self, *args, **kwargs):
        self.team = kwargs.pop("team", None)
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("emails"),
        )
        self.fields["emails"].label = False

    def clean_emails(self):
        raw = self.cleaned_data["emails"]
        # Split on commas, semicolons, and newlines
        import re

        parts = re.split(r"[,;\n\r]+", raw)
        emails = [e.strip().lower() for e in parts if e.strip()]
        if not emails:
            raise forms.ValidationError("Please enter at least one email address.")
        return emails


class TeamMemberForm(forms.ModelForm):

    joined_at = forms.DateField(
        required=False,
        widget=DatePickerInput(),
    )

    left_at = forms.DateField(
        required=False,
        widget=DatePickerInput(
            range_from="joined_at",
            options={"format": "YYYY-MM-DD", "allowInputToggle": True},
        ),
    )

    def __init__(self, *args, **kwargs):
        team = kwargs.pop("team", None)
        super(TeamMemberForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("joined_at"),
            Field("left_at"),
        )

    class Meta:
        model = TeamMember
        fields = [
            "joined_at",
            "left_at",
        ]


class ServiceForm(forms.ModelForm):
    owners = forms.ModelMultipleChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    skillsRequired = forms.ModelMultipleChoiceField(
        required=False,
        queryset=Skill.objects.all().prefetch_related("category"),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/skills",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    skillsDesired = forms.ModelMultipleChoiceField(
        required=False,
        queryset=Skill.objects.all().prefetch_related("category"),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/skills",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
    )

    qualificationsRequired = forms.ModelMultipleChoiceField(
        required=False,
        queryset=Qualification.objects.all().select_related("awarding_body"),
        widget=QualificationSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
            },
        ),
    )

    qualificationsDesired = forms.ModelMultipleChoiceField(
        required=False,
        queryset=Qualification.objects.all().select_related("awarding_body"),
        widget=QualificationSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
            },
        ),
    )

    description = forms.CharField(
        required=False,
        widget=TinyMCE(
            attrs={
                "class": "tinymce",
                "data-tinymce": '{"height":"15rem","placeholder":"Write a description here..."}',
                "rows": 5,
            },
        ),
    )

    def __init__(self, *args, **kwargs):
        super(ServiceForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["name"].label = False
        self.fields["description"].label = False

        self.fields["owners"].label = False
        self.fields["link"].label = False
        self.fields["skillsRequired"].label = False
        self.fields["skillsDesired"].label = False
        self.fields["qualificationsRequired"].label = False
        self.fields["qualificationsDesired"].label = False
        self.fields["scoping_template"].label = False
        self.fields["scoping_template"].widget.attrs["class"] = "form-select"
        self.fields["category"].label = False
        self.fields["category"].empty_label = "Uncategorised"
        self.fields["category"].widget.attrs["class"] = "form-select"

    def save(self, commit=True):
        instance = super().save(commit=commit)

        if commit and instance.pk:
            # Clear existing owner permissions
            from guardian.models import UserObjectPermission

            UserObjectPermission.objects.filter(
                content_type__app_label="jobtracker",
                content_type__model="service",
                object_pk=instance.pk,
            ).delete()

            # Assign permissions to new owners
            for owner in self.cleaned_data.get("owners", []):
                assign_perm("change_service", owner, instance)
                assign_perm("delete_service", owner, instance)

        return instance

    class Meta:
        model = Service
        fields = [
            "name",
            "category",
            "owners",
            "description",
            "link",
            "is_core",
            "scoping_template",
            "skillsRequired",
            "skillsDesired",
            "qualificationsRequired",
            "qualificationsDesired",
        ]


class ServiceSkillRequirementGroupForm(forms.ModelForm):
    """One 'any one of' skill group for a service — a label plus the set of
    skills, holding any one of which (at the evaluated tier) satisfies it."""

    skills = forms.ModelMultipleChoiceField(
        required=False,
        queryset=Skill.objects.all().select_related("category"),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 0,
                "data-width": "100%",
                "data-ajax--url": "/autocomplete/skills",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=["name__icontains", "category__name__icontains"],
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].label = False
        self.fields["skills"].label = False
        self.fields["name"].widget.attrs.setdefault("class", "form-control")
        self.fields["name"].widget.attrs.setdefault(
            "placeholder", "e.g. Mobile platform, Code-review language"
        )

    class Meta:
        model = ServiceSkillRequirementGroup
        fields = ["name", "skills"]


ServiceSkillRequirementGroupFormSet = forms.inlineformset_factory(
    Service,
    ServiceSkillRequirementGroup,
    form=ServiceSkillRequirementGroupForm,
    extra=1,
    can_delete=True,
)


class WFTaskForm(forms.ModelForm):
    status = forms.IntegerField(
        widget=forms.Select(),
    )

    def __init__(self, *args, **kwargs):
        status_choices = kwargs.pop("status_choices")
        if "applied_model" in kwargs:
            _ = kwargs.pop("applied_model")
        super(WFTaskForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)

        self.fields["status"].widget.choices = status_choices
        self.fields["status"].label = False
        self.fields["task"].label = False

    class Meta:
        model = WorkflowTask
        fields = ["status", "task"]


class SkillForm(forms.ModelForm):
    prerequisites = forms.ModelMultipleChoiceField(
        queryset=Skill.objects.all(),
        required=False,
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/skills",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
        help_text="Skills that should be learned before this one",
    )

    related_skills = forms.ModelMultipleChoiceField(
        queryset=Skill.objects.all(),
        required=False,
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 2,
                "data-ajax--url": "/autocomplete/skills",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
        ),
        help_text="Skills that are commonly used together",
    )

    def __init__(self, *args, **kwargs):
        super(SkillForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["name"].label = False
        self.fields["description"].label = False
        self.fields["category"].widget.attrs["class"] = "form-select"
        for f in (
            "rating_desc_support",
            "rating_desc_independent",
            "rating_desc_specialist",
        ):
            self.fields[f].label = False
            self.fields[f].widget.attrs.setdefault("rows", 3)

        # Exclude the current skill from prerequisites and related skills to avoid self-reference
        if self.instance and self.instance.pk:
            self.fields["prerequisites"].queryset = Skill.objects.exclude(
                pk=self.instance.pk
            )
            self.fields["related_skills"].queryset = Skill.objects.exclude(
                pk=self.instance.pk
            )

    class Meta:
        model = Skill
        fields = [
            "category",
            "name",
            "description",
            "rating_desc_support",
            "rating_desc_independent",
            "rating_desc_specialist",
            "prerequisites",
            "related_skills",
        ]


class ServiceCategoryForm(forms.ModelForm):
    owners = forms.ModelMultipleChoiceField(
        required=False,
        queryset=User.objects.filter(is_active=True),
        widget=s2forms.ModelSelect2MultipleWidget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )
    services = forms.ModelMultipleChoiceField(
        required=False,
        queryset=Service.objects.all(),
        help_text="Services listed under this category. A service is in one "
        "category, so adding it here moves it out of its current one. Only "
        "services you can edit are offered.",
        widget=s2forms.Select2MultipleWidget(
            attrs={"class": "select2-widget", "data-width": "100%"}
        ),
    )
    has_colour = forms.BooleanField(
        required=False,
        label="Use a custom colour",
        help_text="Untick for the default badge styling.",
    )
    units = forms.ModelMultipleChoiceField(
        required=False,
        label="Offered by",
        queryset=OrganisationalUnit.objects.all(),
        help_text="Optional. Org units that deliver this kind of work.",
        widget=s2forms.Select2MultipleWidget(
            attrs={"class": "select2-widget", "data-width": "100%"}
        ),
    )

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_tag = False
        # Moving a service in/out of a category is a change to that service:
        # only offer the services this user may change.
        if user is not None:
            from guardian.shortcuts import get_objects_for_user

            self.changeable = get_objects_for_user(
                user, "jobtracker.change_service", Service, accept_global_perms=True
            )
        else:
            self.changeable = Service.objects.none()
        self.fields["services"].queryset = self.changeable
        if self.instance.pk:
            self.fields["services"].initial = self.instance.services.filter(
                pk__in=self.changeable.values("pk")
            )
            self.fields["units"].initial = self.instance.units.all()
        self.fields["colour"].widget = forms.TextInput(
            attrs={"type": "color", "class": "form-control form-control-color"}
        )
        self.fields["colour"].required = False
        self.fields["has_colour"].initial = bool(self.instance.colour)
        if not self.instance.colour:
            # A colour input always posts a value; start it on a useful one.
            self.initial.setdefault("colour", "#d9480f")

    def clean(self):
        cleaned = super().clean()
        colour = (cleaned.get("colour") or "").strip()
        # A colour <input> always posts something, so "no colour" is the
        # checkbox, not a magic value - any colour (black included) is valid.
        if not cleaned.get("has_colour"):
            cleaned["colour"] = ""
        elif not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
            self.add_error("colour", "Use a hex colour like #d9480f.")
        else:
            cleaned["colour"] = colour.lower()
        return cleaned

    def save(self, commit=True):
        if not commit:
            return super().save(commit=False)
        from django.db import transaction

        # All-or-nothing: the category, its services and its units.
        with transaction.atomic():
            instance = super().save(commit=True)
            self._save_relations(instance)
        return instance

    def _save_relations(self, instance):
        chosen = self.cleaned_data.get("services") or Service.objects.none()
        # Per-object saves (not .update()) so service history records the move.
        # Services the user can't change are never touched (they weren't offered).
        removable = instance.services.filter(pk__in=self.changeable.values("pk"))
        for svc in removable.exclude(pk__in=[s.pk for s in chosen]):
            svc.category = None
            svc.save()
        for svc in chosen:
            if svc.category_id != instance.pk:
                svc.category = instance
                svc.save()
        instance.units.set(self.cleaned_data.get("units") or [])

    class Meta:
        model = ServiceCategory
        fields = ["name", "description", "colour", "icon", "order", "owners"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class SkillCatForm(forms.ModelForm):

    def __init__(self, *args, **kwargs):
        super(SkillCatForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.fields["name"].label = False
        self.fields["description"].label = False

    class Meta:
        model = SkillCategory
        fields = ["name", "description"]


class JobSupportTeamRoleForm(forms.ModelForm):
    user = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True).exclude(
            email="deleted@chaotica.app"
        ),
        required=True,
        widget=s2forms.ModelSelect2Widget(
            attrs={
                "class": "select2-widget",
                "data-minimum-input-length": 3,
                "data-ajax--url": "/autocomplete/users",
                "data-ajax--cache": "true",
                "data-ajax--type": "GET",
            },
            search_fields=[
                "first_name__icontains",
                "last_name__icontains",
                "email__icontains",
            ],
        ),
    )

    def __init__(self, *args, **kwargs):
        self.job = kwargs.pop("job", None)
        super(JobSupportTeamRoleForm, self).__init__(*args, **kwargs)
        if self.instance.pk and self.instance.user_id:
            # Keep the current person selectable (and rendered) even if they've
            # since been deactivated.
            qs = User.objects.filter(
                Q(is_active=True) | Q(pk=self.instance.user_id)
            ).exclude(email="deleted@chaotica.app")
            self.fields["user"].queryset = qs
            self.fields["user"].widget.queryset = qs
        if self.instance.pk and self.instance.draws.exists():
            # Cash-outs belong to this person — re-pointing the role would
            # move their history onto someone else.
            self.fields["user"].disabled = True
            self.fields["user"].help_text = (
                "Locked: this person has cashed out hours on this role."
            )
        self.helper = FormHelper(self)
        self.helper.layout = Layout(
            Div(
                Row(Div(Field("user", style="width: 100%;"))),
                Row(Div(Field("role"), css_class="input-group input-group-dynamic")),
                Row(
                    Div(
                        Field("profile_percent"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Save",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )

    def clean_user(self):
        user = self.cleaned_data.get("user")
        job = self.job or getattr(self.instance, "job", None)
        if user and job is not None:
            clash = JobSupportTeamRole.objects.filter(job=job, user=user)
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise forms.ValidationError(
                    "{} is already on this job's support team.".format(user)
                )
        return user

    class Meta:
        model = JobSupportTeamRole
        fields = ("user", "role", "profile_percent")


class SupportBudgetDrawForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(SupportBudgetDrawForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.layout = Layout(
            Div(
                Row(
                    Column(
                        Div(
                            Field("period_start"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                    Column(
                        Div(
                            Field("period_end"),
                            css_class="input-group input-group-dynamic",
                        )
                    ),
                ),
                Row(
                    Div(
                        Field("hours_drawn"),
                        css_class="input-group input-group-dynamic",
                    )
                ),
                css_class="modal-body pt-3",
            ),
            Div(
                Div(
                    StrictButton(
                        "Cash out",
                        type="submit",
                        css_class="btn btn-outline-success ms-auto mb-0",
                    ),
                    css_class="button-row d-flex",
                ),
                css_class="modal-footer",
            ),
        )

    class Meta:
        model = SupportBudgetDraw
        fields = ("period_start", "period_end", "hours_drawn")
        widgets = {
            # Native date inputs only pre-populate from an ISO value; without an
            # explicit format Django renders the initial date in the en-gb locale
            # (dd/mm/yyyy), which the picker can't read, so it shows blank.
            "period_start": forms.DateInput(
                attrs={"type": "date"}, format="%Y-%m-%d"
            ),
            "period_end": forms.DateInput(
                attrs={"type": "date"}, format="%Y-%m-%d"
            ),
        }


class SupportBudgetBurnForm(forms.Form):
    """Burn (write off) support-budget hours without a timesheet cash-out — a
    budget-only adjustment to reconcile a budget against support done
    elsewhere. The period is hidden (used only to label the record)."""

    period_start = forms.DateField(widget=forms.HiddenInput)
    period_end = forms.DateField(widget=forms.HiddenInput)
    hours = forms.DecimalField(
        max_digits=8,
        decimal_places=2,
        min_value=Decimal("0.01"),
        label="Hours to burn",
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01"}),
    )
    note = forms.CharField(
        required=False,
        max_length=255,
        label="Reason (optional)",
        widget=forms.TextInput(
            attrs={"placeholder": "e.g. support delivered against another budget"}
        ),
    )


class SupportAutoDrawForm(forms.Form):
    """Choose how much of a member's free capacity to auto cash out across all
    their support jobs — the full free amount, or a specific number of hours
    (for members with contributions from elsewhere)."""

    MODE_FULL = "full"
    MODE_SPECIFIC = "specific"
    MODE_CHOICES = (
        (MODE_FULL, "The full free capacity for this period"),
        (MODE_SPECIFIC, "A specific number of hours"),
    )

    # Statuses a job can be in to have its support budget drawn, in-progress
    # first (the default) then the rest in workflow order.
    STATUS_CHOICES = [
        (s, label)
        for s, label in JobStatuses.CHOICES
        if s in JobStatuses.SUPPORT_DRAWABLE_STATUSES
    ]
    # "In progress and beyond" — the sensible default; earlier jobs are held.
    DEFAULT_STATUSES = [JobStatuses.IN_PROGRESS, JobStatuses.COMPLETED]

    period_start = forms.DateField(widget=forms.HiddenInput)
    period_end = forms.DateField(widget=forms.HiddenInput)
    mode = forms.ChoiceField(
        choices=MODE_CHOICES,
        initial=MODE_FULL,
        widget=forms.RadioSelect,
    )
    hours = forms.DecimalField(
        required=False,
        max_digits=7,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01"}),
    )
    statuses = forms.MultipleChoiceField(
        choices=STATUS_CHOICES,
        initial=DEFAULT_STATUSES,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        label="Only cash out jobs with status",
    )

    def __init__(self, *args, free_hours=None, **kwargs):
        self.free_hours = free_hours
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("mode") == self.MODE_SPECIFIC:
            hours = cleaned.get("hours")
            if not hours or hours <= 0:
                self.add_error("hours", "Enter how many hours to cash out.")
            elif self.free_hours is not None and hours > self.free_hours:
                self.add_error(
                    "hours",
                    "Only {}h of free time is available to cash out this "
                    "period.".format(floatformat(self.free_hours, 2)),
                )
        return cleaned

    def max_hours(self):
        """The hour cap to pass to ``auto_cash_out`` — ``None`` for the full
        free amount."""
        if self.cleaned_data.get("mode") == self.MODE_SPECIFIC:
            return self.cleaned_data.get("hours")
        return None

    def selected_statuses(self):
        """Chosen job statuses as ints, for ``auto_cash_out``."""
        return [int(s) for s in self.cleaned_data.get("statuses", [])]
