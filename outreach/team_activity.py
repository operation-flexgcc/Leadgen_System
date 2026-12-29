"""Read-only activity for current team members on accessible records."""

from django.core.paginator import Paginator
from django.db.models import Value
from django.urls import reverse

from .crm import visible_leads
from .models import (
    CompanyUpdateAudit, CRMActivity, Outreach, OutreachUpdateAudit, ProspectUpdateAudit,
)
from .permissions import team_prospects


def activity_page(manager, actors, page_number):
    prospects = team_prospects(manager.pk)
    sources = {
        "prospect": prospects.filter(created_by__in=actors).select_related("created_by"),
        "outreach": Outreach.objects.filter(
            prospect__in=prospects, recorded_by__in=actors,
        ).select_related("prospect", "recorded_by"),
        "crm": CRMActivity.objects.filter(
            escalation__in=visible_leads(manager), actor__in=actors,
        ).select_related("escalation__prospect", "actor"),
        "prospect_update": ProspectUpdateAudit.objects.filter(
            prospect__in=prospects, modified_by__in=actors,
        ).select_related("prospect", "modified_by"),
        "outreach_update": OutreachUpdateAudit.objects.filter(
            outreach__prospect__in=prospects, modified_by__in=actors,
        ).select_related("outreach__prospect", "modified_by"),
        "company_update": CompanyUpdateAudit.objects.filter(
            company_id__in=prospects.values("company_id"), modified_by__in=actors,
        ).select_related("modified_by"),
    }
    # Paginate a small union of keys in the database, then fetch only this
    # page's events using the same record and actor restrictions.
    keys = [
        qs.order_by().annotate(event_kind=Value(kind)).values_list("created_at", "pk", "event_kind")
        for kind, qs in sources.items()
    ]
    timeline = keys[0].union(*keys[1:], all=True).order_by("-created_at", "event_kind", "-pk")
    page = Paginator(timeline, 25).get_page(page_number)
    rows = list(page.object_list)
    records = {
        (kind, pk): obj
        for kind, qs in sources.items()
        for pk, obj in qs.in_bulk([key for _, key, source in rows if source == kind]).items()
    }
    page.object_list = [
        describe(kind, records[kind, pk]) for _, pk, kind in rows if (kind, pk) in records
    ]
    return page


def describe(kind, record):
    event = {"when": record.created_at}
    if kind == "crm":
        lead = record.escalation
        return dict(event, actor=record.actor, title=record.kind.replace("_", " ").capitalize(),
                    company=lead.prospect.company_name, url=lead.get_absolute_url(), note=record.comment)
    if kind == "prospect":
        prospect = record
        event.update(actor=record.created_by, title="Prospect added")
    elif kind == "outreach":
        prospect = record.prospect
        event.update(actor=record.recorded_by, title=record.get_activity_type_display(),
                     date=record.outreach_date, medium=record.get_medium_display(), note=record.response)
    else:
        # A company can span multiple teams. Never disclose combined audit values.
        event.update(actor=record.modified_by, title=kind.replace("_", " ").capitalize(),
                     note=", ".join(field.replace("_", " ") for field in record.changed_values))
        if kind == "company_update":
            return dict(event, company=str(record.company_id))
        prospect = record.outreach.prospect if kind == "outreach_update" else record.prospect
    return dict(event, company=prospect.company_name, url=reverse("prospect_detail", args=[prospect.pk]))
