"""Display and ordering for the browser's escalated lead list."""

from django.db.models import Case, CharField, F, OuterRef, Subquery, Value, When
from django.db.models.functions import Coalesce, Concat, Lower, NullIf, Trim

from .models import Escalation, Outreach, Prospect
from .permissions import team_prospects


DEFAULT_SORT = "next_action_date"
COLUMNS = (
    ("company", "Company"),
    ("salesperson", "BDR"),
    ("assigned_to", "Account Executive"),
    ("lead_source", "Lead source / channel"),
    ("status", "Status"),
    ("next_owner", "Next-step owner"),
    ("next_action_date", "Next action"),
    ("outreach_date", "Outreach date"),
)


def sort_choices():
    for key, label in COLUMNS:
        if key in ("next_action_date", "outreach_date"):
            yield key, f"{label} · earliest first"
            yield "-" + key, f"{label} · latest first"
        else:
            yield key, f"{label} A–Z"
            yield "-" + key, f"{label} Z–A"


def headings(sort):
    for key, label in COLUMNS:
        yield {
            "label": label,
            "active": sort.lstrip("-") == key,
            "descending": sort == "-" + key,
            "next_sort": "-" + key if sort == key else key,
        }


def display_label(field, choices):
    return Case(
        *(When(**{field: code}, then=Value(label)) for code, label in choices),
        default=Coalesce(NullIf(field, Value("")), Value("Not recorded")),
        output_field=CharField(),
    )


def with_outreach(rows, event, manager_id=None):
    # Select a single event per prospect without joining history into the result
    # set. On the same day the highest sequence is the most recent activity.
    history = Outreach.objects.filter(prospect_id=OuterRef("prospect_id"))
    if manager_id:
        history = history.filter(prospect__in=team_prospects(manager_id))
    if event:
        history = history.filter(activity_type=event).order_by("outreach_date", "sequence_number")
    else:
        history = history.order_by("-outreach_date", "-sequence_number")
    history = history.annotate(label=display_label("activity_type", Outreach.ActivityType.choices))
    return rows.annotate(
        outreach_date=Subquery(history.values("outreach_date")[:1]),
        outreach_label=Subquery(history.values("label")[:1]),
    )


def display_name(name, email):
    return Lower(Coalesce(NullIf(name, Value("")), email, output_field=CharField()))


def ordered_leads(rows, sort):
    full_name = Trim(Concat("assigned_to__first_name", Value(" "), "assigned_to__last_name"))
    keys = {
        "company": [Lower("prospect__company_name")],
        "salesperson": [display_name("salesperson_name", "salesperson_email")],
        "assigned_to": [display_name(full_name, "assigned_to__email")],
        "lead_source": [
            Lower(display_label("prospect__lead_source", Prospect.LeadSource.choices)),
            Lower(display_label("source_channel", Prospect.Workstream.choices)),
        ],
        "status": [Lower(display_label("status", Escalation.Status.choices))],
        "next_owner": [display_name("next_owner_name", "next_owner_email")],
        "next_action_date": [Case(
            When(status__in=[Escalation.Status.DROPPED, Escalation.Status.CONVERTED], then=None),
            default=F("next_action_date"),
        )],
        "outreach_date": [F("outreach_date")],
    }
    descending = sort.startswith("-")
    ordering = [
        key.desc(nulls_last=True) if descending else key.asc(nulls_last=True)
        for key in keys[sort.lstrip("-")]
    ]
    return rows.order_by(*ordering, "-pk")
