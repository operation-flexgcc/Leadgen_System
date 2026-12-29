from datetime import timezone as datetime_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone

from .forms import DateInput, DateTimeLocalInput
from .lead_queue import sort_choices
from .models import Escalation, FounderCAEAssignment, Opportunity, Outreach, Profile, Prospect
from .permissions import (
    active_role, is_manager, is_sales_manager, role_membership_query, team_id, team_members,
)


def people(user=None):
    manager_id = team_id(user)
    return team_members(manager_id) if manager_id else get_user_model().objects.all()


def executives(user=None):
    return people(user).filter(
        role_membership_query(Profile.EXECUTIVE_ROLES), is_active=True,
    ).distinct().order_by("first_name", "email")


def configure_recipient(form, user):
    form.fields["assigned_to"].queryset = executives(user)
    if team_id(user):
        form.initial["assigned_to"] = team_id(user)
        form.fields["assigned_to"].help_text = "Choose your Sales Manager or a team Account Executive."


class ExecutiveChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.get_full_name()} ({obj.email})" if obj.get_full_name() else obj.email


class StyledForm:
    def style(self):
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


class MeetingWallTimeField(forms.DateTimeField):
    def to_python(self, value):
        # The paired IANA field, not the server's default zone, interprets wall time.
        # UTC parsing avoids unrelated DST validation in the application timezone.
        with timezone.override(datetime_timezone.utc):
            return super().to_python(value)


class LegacyRoutingForm(StyledForm, forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current = dict(FounderCAEAssignment.objects.values_list("founder_account", "executive_id"))
        for key, label in Prospect.FounderAccount.choices:
            self.fields[key] = ExecutiveChoice(
                queryset=executives(), required=False, label=label,
                initial=current.get(key), empty_label="Leave unchanged / not configured",
                help_text="Select the existing active Account Executive account for this founder. Manager-only accounts are excluded.",
            )
        self.style()

    def save(self, actor):
        from django.db import transaction

        with transaction.atomic():
            for key, executive in self.cleaned_data.items():
                if executive:
                    route = FounderCAEAssignment.objects.filter(founder_account=key).first()
                    route = route or FounderCAEAssignment(founder_account=key)
                    route.executive = executive
                    route.updated_by = actor
                    route.full_clean()
                    route.save()


class SubmissionForm(StyledForm, forms.ModelForm):
    is_test = forms.BooleanField(required=False, label="Synthetic test record", help_text="For verification only. A system admin can permanently remove this sample and its CRM history. Never use for real business data.")
    assigned_to = ExecutiveChoice(
        queryset=get_user_model().objects.none(), label="Account Executive"
    )
    context = forms.CharField(
        max_length=5000,
        label="Lead context and reason for handoff",
        widget=forms.Textarea(attrs={"rows": 4}),
    )

    class Meta:
        model = Prospect
        labels = {
            "contact_linkedin_url": "LinkedIn profile",
            "lead_source": "Lead source",
        }
        help_texts = {
            "contact_email": "Provide at least one contact method: email, phone or LinkedIn."
        }
        fields = [
            "workstream",
            "lead_source",
            "first_contact_date",
            "company_name",
            "website",
            "location",
            "contact_name",
            "contact_title",
            "contact_email",
            "contact_phone",
            "contact_linkedin_url",
        ]
        widgets = {"first_contact_date": DateInput()}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        configure_recipient(self, user)
        self.fields["contact_name"].required = True
        # Legacy channel remains an internal routing field, not the lead's origin.
        self.fields["workstream"].disabled = True
        self.initial["workstream"] = active_role(user) if active_role(user) in Prospect.Workstream.values else Prospect.Workstream.INSIDE_SALES
        if is_manager(user) and self.is_bound and self.data.get("workstream") in Prospect.Workstream.values:
            # Older API clients explicitly specify a legacy routing channel.
            self.initial["workstream"] = self.data["workstream"]
        self.fields["workstream"].widget = forms.HiddenInput()
        self.fields["first_contact_date"].help_text = "Actual or planned first contact, independent of when the lead is entered. Leave blank if unknown."
        self.style()

    def clean(self):
        data = super().clean()
        if not any(
            data.get(f)
            for f in ["contact_email", "contact_phone", "contact_linkedin_url"]
        ):
            self.add_error(
                "contact_email", "Add an email, phone number, or LinkedIn profile."
            )
        return data


class HandoffForm(StyledForm, forms.Form):
    assigned_to = ExecutiveChoice(
        queryset=get_user_model().objects.none(), label="Account Executive"
    )
    context = forms.CharField(
        max_length=5000,
        label="Client reply and handoff context",
        widget=forms.Textarea(attrs={"rows": 5}),
    )
    response_confirmed = forms.BooleanField(
        label="A client reply has been received and is ready for executive follow-up."
    )
    escalated_at = forms.DateTimeField(
        required=False,
        widget=DateTimeLocalInput(),
        label="Original escalation date (if known)",
        help_text="Leave blank when the historical date is unknown. Times use the application time zone.",
    )

    def __init__(self, *args, prospect, historical=False, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        configure_recipient(self, user)
        if prospect.workstream != Prospect.Workstream.LINKEDIN_OUTREACH or historical:
            self.fields.pop("response_confirmed")
        if not historical:
            self.fields.pop("escalated_at")
        self.style()

    def clean_escalated_at(self):
        value = self.cleaned_data.get("escalated_at")
        if value and value > timezone.now():
            raise forms.ValidationError(
                "The original escalation date cannot be in the future."
            )
        return value


class LeadUpdateForm(StyledForm, forms.ModelForm):
    discovery_at = MeetingWallTimeField(
        required=False,
        label="Discovery meeting time",
        widget=DateTimeLocalInput(),
        help_text="Enter the time in the meeting time zone specified below.",
    )
    version = forms.IntegerField(widget=forms.HiddenInput())
    comment = forms.CharField(
        required=False,
        max_length=5000,
        widget=forms.Textarea(attrs={"rows": 3}),
        label="Add a dated comment",
    )

    class Meta:
        model = Escalation
        fields = [
            "assigned_to",
            "status",
            "next_action",
            "next_action_date",
            "next_action_owner",
            "discovery_at",
            "discovery_timezone",
            "discovery_outcome",
            "drop_reason",
        ]
        widgets = {
            "next_action_date": DateInput(),
            "discovery_at": DateTimeLocalInput(),
            "discovery_outcome": forms.Textarea(attrs={"rows": 3}),
            "drop_reason": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {
            "assigned_to": "Account Executive",
            "discovery_at": "Discovery meeting time",
            "discovery_timezone": "Meeting time zone (e.g. America/Chicago)",
        }
        help_texts = {
            "discovery_at": "Enter the time in the meeting time zone specified below."
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["version"] = self.instance.version
        self.status_only = not (is_manager(user) or is_sales_manager(user)) and self.instance.approval_status == Escalation.Approval.PENDING
        if self.instance.discovery_at and self.instance.discovery_timezone:
            try:
                self.initial["discovery_at"] = timezone.localtime(
                    self.instance.discovery_at,
                    ZoneInfo(self.instance.discovery_timezone),
                ).replace(tzinfo=None)
            except (ZoneInfoNotFoundError, ValueError):
                pass
        self.fields["status"].choices = [
            (v, l)
            for v, l in Escalation.Status.choices
            if v != Escalation.Status.CONVERTED
        ]
        self.fields["next_action_owner"] = ExecutiveChoice(queryset=action_owners(user), required=False, label="Next-step owner", help_text="Leave blank to use the assigned Account Executive.")
        if self.instance.approval_status == Escalation.Approval.APPROVED:
            self.fields["next_action_date"].help_text = (
                "When reopening, leave both fields blank to schedule a follow-up in seven days."
                if self.instance.status == Escalation.Status.DROPPED
                else "Open leads require both a next action and a due date."
            )
        if is_manager(user) or is_sales_manager(user):
            self.fields["assigned_to"] = ExecutiveChoice(
                queryset=executives(user),
                label="Account Executive",
            )
        else:
            self.fields.pop("assigned_to")
        if self.status_only:
            for name in ("next_action", "next_action_date", "next_action_owner", "comment"):
                self.fields.pop(name)
            for name, required_for in self.status_fields.items():
                self.fields[name].widget.attrs["data-for-status"] = required_for
        self.style()

    status_fields = {
        "discovery_at": Escalation.Status.DISCOVERY_SCHEDULED,
        "discovery_timezone": Escalation.Status.DISCOVERY_SCHEDULED,
        "discovery_outcome": Escalation.Status.DISCOVERY_COMPLETED,
        "drop_reason": Escalation.Status.DROPPED,
    }

    def clean(self):
        data = super().clean()
        if self.status_only:
            # Keep all inputs available for corrections on a validation error.
            # ModelForm applies only cleaned fields to the locked instance.
            for name, required_for in self.status_fields.items():
                if data.get("status") != required_for:
                    data.pop(name, None)
        elif data.get("status") == Escalation.Status.DROPPED:
            data.update(next_action="", next_action_date=None, next_action_owner=None)
        else:
            # A partial status or reassignment submission must not reset the schedule.
            for name in ("next_action", "next_action_date", "next_action_owner"):
                if name not in self.data:
                    data[name] = getattr(self.instance, name)
            if (
                self.instance.approval_status == Escalation.Approval.APPROVED
                and self.instance.status != Escalation.Status.DROPPED
                and not data.get("next_action")
                and not data.get("next_action_date")
            ):
                self.add_error("next_action", "Keep a next action and due date for an approved, open lead.")
        tz_name = data.get("discovery_timezone", "").strip()
        if tz_name:
            try:
                meeting_tz = ZoneInfo(tz_name)
            except (ZoneInfoNotFoundError, ValueError):
                self.add_error(
                    "discovery_timezone",
                    "Use an IANA time zone such as America/Chicago or Asia/Kolkata.",
                )
            else:
                # The entered time is a wall-clock time in the explicitly selected zone.
                value = data.get("discovery_at")
                if value:
                    naive = value.replace(tzinfo=None)
                    if (
                        naive.replace(tzinfo=meeting_tz, fold=0).utcoffset()
                        != naive.replace(tzinfo=meeting_tz, fold=1).utcoffset()
                    ):
                        self.add_error(
                            "discovery_at",
                            "This time is ambiguous or does not exist due to daylight saving. Choose another time.",
                        )
                    else:
                        data["discovery_at"] = naive.replace(tzinfo=meeting_tz)
        if data.get("discovery_at") and not tz_name:
            self.add_error(
                "discovery_timezone",
                "Enter the meeting time zone whenever a meeting time is set.",
            )
        return data


def action_owners(user=None):
    return people(user).filter(is_active=True).filter(
        role_membership_query([role for role in Profile.Role.values if role != Profile.Role.AI_USER])
    ).distinct().order_by("first_name", "last_name", "email")


class DeadLeadForm(StyledForm, forms.Form):
    version = forms.IntegerField(widget=forms.HiddenInput())
    reason = forms.ChoiceField(required=False, choices=[
        ("", "No reason specified"), ("not_interested", "Not interested"),
        ("not_a_fit", "Not a fit"), ("no_budget", "No budget"),
        ("no_response", "No response"), ("timing", "Timing"),
        ("competitor", "Chose another provider"), ("other", "Other"),
    ], label="Reason (optional)")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style()


class OpportunityForm(StyledForm, forms.ModelForm):
    version = forms.IntegerField(required=False, widget=forms.HiddenInput())
    assigned_to = ExecutiveChoice(
        queryset=get_user_model().objects.none(), label="Account Executive"
    )
    comment = forms.CharField(
        required=False,
        max_length=5000,
        label="Add a dated comment",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    decision_note = forms.CharField(
        max_length=2000,
        label="Reason for moving this lead to the sales pipeline",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta:
        model = Opportunity
        fields = [
            "name",
            "requirements",
            "stage",
            "estimated_value",
            "currency",
            "probability",
            "expected_close_date",
            "next_action",
            "next_action_date",
            "next_action_owner",
            "closure_reason",
        ]
        widgets = {
            "expected_close_date": DateInput(),
            "next_action_date": DateInput(),
            "requirements": forms.Textarea(attrs={"rows": 4}),
            "closure_reason": forms.Textarea(attrs={"rows": 2}),
        }
        help_texts = {
            "estimated_value": "Optional until known. Values are reported separately for each currency.",
            "probability": "0–100 percent.",
            "currency": "Three-letter code, such as USD, GBP or INR.",
        }

    def __init__(self, *args, user, lead, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["next_action_owner"] = ExecutiveChoice(queryset=action_owners(user), required=False, label="Next-step owner", help_text="Leave blank to use the assigned Account Executive.")
        if self.instance.pk:
            self.fields.pop("decision_note")
            self.initial["version"] = self.instance.version
            self.fields["version"].required = True
        else:
            self.fields.pop("version")
            self.fields["stage"].choices = [
                (v, l)
                for v, l in Opportunity.Stage.choices
                if v not in {Opportunity.Stage.WON, Opportunity.Stage.LOST}
            ]
        if is_manager(user) or is_sales_manager(user):
            self.fields["assigned_to"].queryset = executives(user)
            self.initial["assigned_to"] = lead.assigned_to_id
        else:
            self.fields.pop("assigned_to")
        self.style()

    def clean_currency(self):
        return self.cleaned_data["currency"].strip().upper()


class CommentForm(StyledForm, forms.Form):
    comment = forms.CharField(
        max_length=5000,
        label="Add a dated comment",
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "activity_%s")
        super().__init__(*args, **kwargs)
        self.style()


class CRMFilterForm(forms.Form):
    salesperson = ExecutiveChoice(queryset=get_user_model().objects.none(), required=False, label="Business Development Rep (BDR)", empty_label="All BDRs")
    next_owner = ExecutiveChoice(queryset=get_user_model().objects.none(), required=False, label="Next-step owner", empty_label="All next-step owners")
    lead_source = forms.ChoiceField(required=False, choices=[("", "All lead sources"), *Prospect.LeadSource.choices])
    approval_status = forms.ChoiceField(required=False, choices=[("", "All approvals"), *Escalation.Approval.choices], label="Approval")
    sort = forms.ChoiceField(required=False, choices=[("", "Next action date"), ("salesperson", "BDR A–Z"), ("-salesperson", "BDR Z–A"), ("next_owner", "Next-step owner A–Z"), ("-next_owner", "Next-step owner Z–A")], label="Sort by")
    search = forms.CharField(required=False, label="Company, contact or opportunity")
    assigned_to = ExecutiveChoice(
        queryset=get_user_model().objects.none(),
        required=False,
        label="Account Executive",
        empty_label="All Account Executives",
    )
    source_channel = forms.ChoiceField(
        required=False,
        choices=[("", "All channels"), *Prospect.Workstream.choices],
        label="Legacy outreach channel",
    )
    status = forms.MultipleChoiceField(
        choices=Escalation.Status.choices, widget=forms.CheckboxSelectMultiple,
        error_messages={"required": "Select at least one status."},
    )
    due = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All action dates"),
            ("today", "Today"),
            ("overdue", "Overdue"),
            ("upcoming", "Upcoming"),
            ("none", "No action date"),
        ],
    )
    date_from = forms.DateField(
        required=False, widget=DateInput(), label="Escalated from"
    )
    date_to = forms.DateField(
        required=False, widget=DateInput(), label="Escalated through"
    )
    close_from = forms.DateField(
        required=False, widget=DateInput(), label="Expected close from"
    )
    close_to = forms.DateField(
        required=False, widget=DateInput(), label="Expected close through"
    )

    def __init__(self, *args, pipeline=False, browser=False, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        users = people(user).order_by("first_name", "email")
        for name in ["salesperson", "next_owner"]:
            self.fields[name].queryset = users
        self.fields["assigned_to"].queryset = users.filter(role_membership_query(Profile.EXECUTIVE_ROLES)).distinct()
        if team_id(user):
            self.fields["assigned_to"].empty_label = "All team executives"
        if pipeline or not browser:
            self.fields["status"] = forms.ChoiceField(
                label="Stage" if pipeline else "Status", required=False,
                choices=[("", "All stages" if pipeline else "All statuses"),
                         *(Opportunity.Stage.choices if pipeline else Escalation.Status.choices)],
            )
        else:
            self.fields["sort"].choices = list(sort_choices())
            self.fields["outreach_event"] = forms.ChoiceField(
                required=False, label="Outreach event",
                choices=[("", "Latest activity"), *Outreach.ActivityType.choices],
            )
        if not pipeline:
            self.fields.pop("close_from")
            self.fields.pop("close_to")
            self.order_fields(["assigned_to", "salesperson", "search", "lead_source", "source_channel",
                               "next_owner", "approval_status", "due", "date_from", "date_to", "sort", "status"])
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxSelectMultiple):
                field.widget.attrs["class"] = "filter-control"

    def clean(self):
        data = super().clean()
        for low, high in [("date_from", "date_to"), ("close_from", "close_to")]:
            if data.get(low) and data.get(high) and data[low] > data[high]:
                self.add_error(high, "The end date must be on or after the start date.")
        return data
