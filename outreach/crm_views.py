from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Case, Count, F, Q, Sum, When
from django.db.models.functions import Coalesce, Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from . import crm, lead_queue
from .crm_forms import (
    CRMFilterForm,
    DeadLeadForm,
    CommentForm,
    HandoffForm,
    LeadUpdateForm,
    LegacyRoutingForm,
    OpportunityForm,
    SubmissionForm,
)
from .models import Escalation, Opportunity, Prospect
from .permissions import (
    can_edit_lead,
    can_update_status,
    can_submit_lead,
    can_view_user_access,
    can_view_crm,
    is_ai_user,
    is_account_executive,
    is_manager,
    is_sales_manager,
    is_submission_user,
    is_system_admin,
    manages_lead,
    team_id,
    team_prospects,
)


@login_required
@require_http_methods(["GET", "POST"])
def legacy_routing(request):
    from . import legacy_handoffs

    if not can_view_user_access(request.user):
        raise PermissionDenied("System administration visibility is required.")
    if request.method == "POST" and not is_system_admin(request.user):
        raise PermissionDenied("AI user access is read-only.")
    action = request.POST.get("action")
    form = LegacyRoutingForm(request.POST if action == "save_routes" else None)
    if request.method == "POST":
        if action == "save_routes" and form.is_valid():
            try:
                form.save(request.user)
            except ValidationError as error:
                form.add_error(None, "; ".join(error.messages))
            else:
                messages.success(request, "Account Executive routing saved. Review the preview before importing historical escalations. Existing CRM assignments are unchanged.")
                return redirect("crm_legacy_routing")
        elif action == "backfill":
            try:
                review = signing.loads(request.POST.get("preview", ""), salt="legacy-cae-backfill", max_age=1800)
                if review["user"] != request.user.pk or request.POST.get("confirmed") != "yes":
                    raise signing.BadSignature
            except (signing.BadSignature, KeyError, TypeError):
                messages.error(request, "Confirm the current preview before importing; previews expire after 30 minutes.")
            else:
                created, skipped = legacy_handoffs.backfill(request.user, review["targets"])
                messages.success(request, f"Historical import completed: {created} leads assigned to Account Executives; {skipped} unchanged or no longer eligible. Original outreach records were preserved.")
                return redirect("crm_legacy_routing")
    rows = legacy_handoffs.preview()
    targets = [(row["prospect"].pk, row["executive"].pk) for row in rows if not row["reason"]]
    response = render(request, "crm/legacy_routing.html", {
        "form": form, "rows": rows, "ready_count": len(targets),
        "blocked_count": len(rows) - len(targets),
        "preview_token": signing.dumps({"user": request.user.pk, "targets": targets}, salt="legacy-cae-backfill", compress=True),
        "can_edit": is_system_admin(request.user),
    })
    response["Cache-Control"] = "private, no-store"
    return response


def activity_page(request, lead):
    return Paginator(lead.activities.select_related("actor"), 25).get_page(
        request.GET.get("activity_page")
    )


def detail_redirect(request, pk, route="crm_lead_detail"):
    # Carry the list filters through POST without accepting a redirect URL.
    return redirect(reverse(route, args=[pk], query=request.GET))


@login_required
def api_guide(request):
    return render(
        request,
        "crm/api_guide.html",
        {"statuses": Escalation.Status.choices, "stages": Opportunity.Stage.choices},
    )


def filtered_records(rows, params, pipeline=False, *, browser_user=None, api_user=None):
    # Apply defaults only to the browser queue. An explicit blank executive
    # means "All", including on page changes and returns from a detail view.
    queue = browser_user is not None and not pipeline
    if queue:
        params = params.copy()
        if not params.get("sort"):
            params["sort"] = lead_queue.DEFAULT_SORT
        if is_account_executive(browser_user):
            params.setdefault("assigned_to", str(browser_user.pk))
        if "status" not in params and "status_filter" not in params:
            params.setlist("status", [value for value in Escalation.Status.values if value != Escalation.Status.DROPPED])
    form = CRMFilterForm(params or None, pipeline=pipeline, browser=queue, user=browser_user or api_user)
    prefix = "escalation__" if pipeline else ""
    rows = rows.annotate(
        salesperson_id=Coalesce(prefix + "prospect__owner_id", prefix + "prospect__created_by_id"),
        salesperson_name=Coalesce(prefix + "prospect__owner__first_name", prefix + "prospect__created_by__first_name"),
        salesperson_email=Coalesce(prefix + "prospect__owner__email", prefix + "prospect__created_by__email"),
        next_owner_id=Coalesce("next_action_owner_id", prefix + "assigned_to_id"),
        next_owner_name=Coalesce("next_action_owner__first_name", prefix + "assigned_to__first_name"),
        next_owner_email=Coalesce("next_action_owner__email", prefix + "assigned_to__email"),
    )
    if not pipeline:
        rows = rows.annotate(**{
            "next_owner_" + suffix: Case(
                When(opportunity__isnull=False, then=Coalesce("opportunity__next_action_owner" + field, "assigned_to" + field)),
                default=F("next_owner_" + suffix),
            ) for suffix, field in [("id", "_id"), ("name", "__first_name"), ("email", "__email")]
        })
    if not params:
        return form, rows
    if not form.is_valid():
        return form, rows.none()
    data = form.cleaned_data
    prefix = "escalation__" if pipeline else ""
    if data["search"]:
        term = data["search"].strip()
        query = (
            Q(**{prefix + "prospect__company_name__icontains": term})
            | Q(**{prefix + "prospect__contact_name__icontains": term})
            | Q(**{prefix + "prospect__contact_email__icontains": term})
        )
        if pipeline:
            query |= Q(name__icontains=term)
        rows = rows.filter(query)
    for field in ["assigned_to", "source_channel"]:
        if data[field]:
            rows = rows.filter(**{prefix + field: data[field]})
    for field in ["salesperson", "next_owner"]:
        if data[field]:
            rows = rows.filter(**{field + "_id": data[field].pk})
    if data["lead_source"]:
        rows = rows.filter(**{prefix + "prospect__lead_source": data["lead_source"]})
    if data["approval_status"]:
        rows = rows.filter(**{prefix + "approval_status": data["approval_status"]})
    if data["status"]:
        lookup = "stage" if pipeline else ("status__in" if queue else "status")
        rows = rows.filter(**{lookup: data["status"]})
    for key, lookup in [
        ("date_from", "escalated_at__date__gte"),
        ("date_to", "escalated_at__date__lte"),
    ]:
        if data[key]:
            rows = rows.filter(**{prefix + lookup: data[key]})
    if pipeline:
        if data.get("close_from"):
            rows = rows.filter(expected_close_date__gte=data["close_from"])
        if data.get("close_to"):
            rows = rows.filter(expected_close_date__lte=data["close_to"])
    due = data["due"]
    if due:
        if not pipeline:
            rows = rows.filter(approval_status=Escalation.Approval.APPROVED)
        rows = rows.exclude(
            **(
                {"stage__in": [Opportunity.Stage.WON, Opportunity.Stage.LOST]}
                if pipeline
                else {
                    "status__in": [
                        Escalation.Status.DROPPED,
                        Escalation.Status.CONVERTED,
                    ]
                }
            )
        )
        today = timezone.localdate()
        lookup, value = {
            "today": ("next_action_date", today),
            "overdue": ("next_action_date__lt", today),
            "upcoming": ("next_action_date__gt", today),
            "none": ("next_action_date__isnull", True),
        }[due]
        rows = rows.filter(**{lookup: value})
    return form, rows


def ordered_records(rows, form):
    sort = form.cleaned_data.get("sort", "") if form.is_bound and form.is_valid() else ""
    if sort:
        key = sort.lstrip("-")
        name = Lower(key + "_name")
        email = Lower(key + "_email")
        return rows.order_by(name.desc(nulls_last=True) if sort.startswith("-") else name.asc(nulls_last=True), email.desc() if sort.startswith("-") else email.asc(), "pk")
    return rows.order_by(F("next_action_date").asc(nulls_last=True), "-pk")


def list_context(request, rows, pipeline=False):
    form, rows = filtered_records(rows, request.GET, pipeline=pipeline, browser_user=request.user)
    active = rows.exclude(
        **(
            {"stage__in": [Opportunity.Stage.WON, Opportunity.Stage.LOST]}
            if pipeline
            else {
                "status__in": [Escalation.Status.DROPPED, Escalation.Status.CONVERTED]
            }
        )
    )
    if not pipeline:
        active = active.filter(approval_status=Escalation.Approval.APPROVED)
    today = timezone.localdate()
    summary = {
        "total": rows.count(),
        "active": active.count(),
        "overdue": active.filter(next_action_date__lt=today).count(),
        "today": active.filter(next_action_date=today).count(),
        "pending": rows.filter(**{("escalation__" if pipeline else "") + "approval_status": Escalation.Approval.PENDING}).count(),
    }
    query = request.GET.copy()
    query.pop("page", None)
    if pipeline:
        rows = ordered_records(rows, form)
    else:
        options = form.cleaned_data if form.is_valid() else {}
        sort = options.get("sort") or lead_queue.DEFAULT_SORT
        rows = lead_queue.with_outreach(rows, options.get("outreach_event"), team_id(request.user))
        rows = lead_queue.ordered_leads(rows, sort)
    context = {
        "filter_form": form,
        "page_obj": Paginator(rows, 25).get_page(request.GET.get("page")),
        "headings": [] if pipeline else lead_queue.headings(sort),
        "summary": summary,
        "query_string": query.urlencode(),
        "pipeline": pipeline,
        "today": today,
    }
    if pipeline:
        context["values_by_currency"] = (
            active.exclude(estimated_value__isnull=True)
            .values("currency")
            .annotate(total=Sum("estimated_value"), count=Count("pk"))
            .order_by("currency")
        )
    return context


@login_required
def lead_list(request):
    return render(
        request, "crm/list.html", list_context(request, crm.visible_leads(request.user))
    )


@login_required
def opportunity_list(request):
    if not can_view_crm(request.user):
        raise PermissionDenied
    rows = crm.visible_opportunities(request.user)
    return render(request, "crm/list.html", list_context(request, rows, pipeline=True))


@login_required
@require_http_methods(["GET", "POST"])
def submit(request):
    if not can_submit_lead(request.user):
        raise PermissionDenied
    form = SubmissionForm(user=request.user)
    if request.method == "POST":
        form, lead = crm.submit_lead(request.user, request.POST)
        if lead:
            messages.success(request, "Lead added and approved for executive follow-up." if lead.approval_status == "approved" else "Lead saved. Pending manager approval before executive follow-up.")
            return redirect(lead)
    return render(
        request,
        "crm/form.html",
        {
            "form": form,
            "title": "Add lead",
            "intro": ("Your leads are approved immediately. Choose yourself or an executive on your team."
                      if is_sales_manager(request.user) else
                      "Sales Manager, Manager and System admin submissions are approved immediately. Other leads wait for manager approval."),
            "submit_label": "Add lead",
            "back_url": "crm_lead_list",
            "executive_required": True,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def handoff(request, pk):
    from .views import get_scoped_prospect

    if is_ai_user(request.user):
        raise PermissionDenied("AI user access is read-only.")
    prospect = get_scoped_prospect(request.user, pk)
    if not (is_manager(request.user) or prospect.owner_id == request.user.pk):
        raise PermissionDenied("Claim this prospect before escalating it.")
    existing = Escalation.objects.filter(prospect=prospect).first()
    if existing:
        if not crm.visible_leads(request.user).filter(pk=existing.pk).exists():
            raise PermissionDenied
        return redirect(existing)
    form = HandoffForm(
        prospect=prospect,
        user=request.user,
        initial={
            "context": prospect.interest_signal or prospect.founder_escalation_notes
        },
    )
    if request.method == "POST":
        form, lead = crm.escalate_prospect(request.user, pk, request.POST)
        if lead:
            messages.success(request, "The Account Executive handoff is recorded.")
            return redirect(lead)
    return render(
        request,
        "crm/form.html",
        {
            "form": form,
            "title": f"Escalate {prospect.company_name}",
            "intro": "Select the responsible Account Executive and record the client reply and next-step context.",
            "submit_label": "Escalate lead",
            "back_url": "dashboard",
            "executive_required": True,
        },
    )


def can_open_original(user, lead):
    if is_sales_manager(user):
        return team_prospects(user.pk).filter(pk=lead.prospect_id).exists()
    return can_view_user_access(user) or is_manager(user) or lead.prospect.owner_id == user.pk


@login_required
@require_http_methods(["GET", "POST"])
def lead_detail(request, pk):
    lead = get_object_or_404(crm.visible_leads(request.user), pk=pk)
    editable = can_edit_lead(request.user, lead)
    status_editable = can_update_status(request.user, lead)
    converted = lead.status == Escalation.Status.CONVERTED
    form = (
        LeadUpdateForm(instance=lead, user=request.user)
        if status_editable and not converted
        else None
    )
    if request.method == "POST":
        form, saved = crm.update_lead(request.user, pk, request.POST)
        if saved:
            messages.success(request, "Lead updated.")
            return detail_redirect(request, pk)
        # ModelForm validation can mutate its instance; display stored data.
        lead.refresh_from_db()
    return render(
        request,
        "crm/detail.html",
        {
            "lead": lead,
            "can_approve": manages_lead(request.user, lead),
            "can_open_original": can_open_original(request.user, lead),
            "form": form,
            "can_edit": editable,
            "comment_form": CommentForm() if editable else None,
            "activities": activity_page(request, lead),
            "opportunity": Opportunity.objects.filter(escalation=lead).first(),
            "pipeline_detail": False,
            "dead_form": DeadLeadForm() if status_editable and not converted and lead.status != Escalation.Status.DROPPED else None,
        },
    )


@login_required
@require_POST
def approve(request, pk):
    form, lead = crm.approve_lead(request.user, pk, request.POST)
    if lead:
        messages.success(request, "Lead approved for executive follow-up.")
    else:
        messages.error(request, "; ".join(form.errors.as_text().splitlines()))
    return detail_redirect(request, pk)


@login_required
@require_POST
def dead(request, pk):
    form, lead = crm.mark_dead(request.user, pk, request.POST)
    if lead:
        messages.success(request, "Lead marked dead. Active follow-up cleared; history preserved.")
    else:
        messages.error(request, "; ".join(form.errors.as_text().splitlines()))
    return detail_redirect(request, pk)


@login_required
@require_http_methods(["GET", "POST"])
def remove_test(request, pk):
    if not is_system_admin(request.user):
        raise PermissionDenied
    lead = get_object_or_404(Escalation.objects.select_related("prospect"), pk=pk, prospect__is_test=True)
    if request.method == "POST":
        crm.remove_test_lead(request.user, pk, request.POST.get("confirmation", ""))
        messages.success(request, "Synthetic lead, CRM activity and any sample opportunity removed.")
        return redirect("crm_lead_list")
    return render(request, "crm/remove_test.html", {"lead": lead})


@login_required
@require_http_methods(["GET", "POST"])
def convert(request, pk):
    lead = get_object_or_404(crm.visible_leads(request.user), pk=pk)
    crm.require_editor(request.user, lead)
    existing = Opportunity.objects.filter(escalation=lead).first()
    if existing:
        return redirect(existing)
    form = OpportunityForm(
        user=request.user,
        lead=lead,
        initial={
            "name": lead.prospect.company_name,
            "requirements": lead.context,
            "next_action": lead.next_action,
            "next_action_date": lead.next_action_date,
            "next_action_owner": lead.next_action_owner_id,
        },
    )
    if request.method == "POST":
        form, opportunity = crm.convert_lead(request.user, pk, request.POST)
        if opportunity:
            messages.success(request, "Lead moved to the sales pipeline.")
            return redirect(opportunity)
    return render(
        request,
        "crm/form.html",
        {
            "form": form,
            "title": "Move to sales pipeline",
            "intro": f"Create an opportunity for {lead.prospect.company_name}. The original handoff and history remain linked.",
            "submit_label": "Move to sales pipeline",
            "back_url": "crm_lead_list",
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def opportunity_detail(request, pk):
    if not can_view_crm(request.user):
        raise PermissionDenied
    record = get_object_or_404(
        crm.visible_opportunities(request.user),
        pk=pk,
    )
    lead = record.escalation
    editable = can_edit_lead(request.user, lead)
    form = (
        OpportunityForm(instance=record, lead=lead, user=request.user)
        if editable
        else None
    )
    if request.method == "POST":
        form, saved = crm.update_opportunity(request.user, pk, request.POST)
        if saved:
            messages.success(request, "Sales opportunity updated.")
            return detail_redirect(request, pk, "crm_opportunity_detail")
        record.refresh_from_db()
    return render(
        request,
        "crm/detail.html",
        {
            "lead": lead,
            "opportunity": record,
            "pipeline_detail": True,
            "can_open_original": can_open_original(request.user, lead),
            "form": form,
            "can_edit": editable,
            "comment_form": CommentForm() if editable else None,
            "activities": activity_page(request, lead),
        },
    )


@login_required
@require_POST
def comment(request, pk):
    form, lead = crm.add_comment(request.user, pk, request.POST)
    if lead:
        messages.success(request, "Comment added to the activity history.")
    else:
        messages.error(request, "Enter a comment of up to 5,000 characters.")
    return detail_redirect(request, pk)


@login_required
def migration_review(request):
    if not can_view_user_access(request.user):
        raise PermissionDenied
    candidates = crm.review_candidates()
    search = request.GET.get("search", "").strip()
    if search:
        candidates = candidates.filter(
            Q(company_name__icontains=search) | Q(contact_name__icontains=search)
        )
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        "crm/migration_review.html",
        {
            "page_obj": Paginator(candidates, 25).get_page(request.GET.get("page")),
            "search": search,
            "query_string": query.urlencode(),
            "can_edit": is_system_admin(request.user),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def migrate_candidate(request, pk):
    if not is_system_admin(request.user):
        raise PermissionDenied
    existing = Escalation.objects.filter(prospect_id=pk).first()
    if existing:
        return redirect(existing)
    prospect = get_object_or_404(crm.review_candidates(), pk=pk)
    form = HandoffForm(
        prospect=prospect,
        historical=True,
        initial={
            "context": prospect.interest_signal
            or prospect.founder_escalation_notes
            or prospect.comments
        },
    )
    if request.method == "POST":
        form, lead = crm.escalate_prospect(
            request.user, pk, request.POST, historical=True
        )
        if lead:
            messages.success(
                request,
                "Historical lead added to the executive queue. Original outreach history is preserved.",
            )
            return redirect(lead)
    return render(
        request,
        "crm/form.html",
        {
            "form": form,
            "title": f"Review {prospect.company_name}",
            "intro": "Confirm that this historical lead belongs in the executive queue. Leave the original escalation date blank if unknown.",
            "submit_label": "Approve historical handoff",
            "back_url": "crm_migration_review",
            "prospect": prospect,
            "executive_required": True,
        },
    )
