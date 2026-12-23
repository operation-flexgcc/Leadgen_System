from datetime import date, datetime, timedelta, timezone
from html import escape
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import formats, timezone as localtime

from outreach import crm
from outreach.models import Escalation, Outreach, Profile, Prospect
from outreach.templatetags.lead_dates import activity_value, handoff_dates
from outreach.tests.test_company_api import CompanyApiTestMixin


class LeadQueueTests(CompanyApiTestMixin, TestCase):
    def setUp(self):
        self.ae = self.make_user("owner@example.test", Profile.Role.ACCOUNT_EXECUTIVE)
        self.other = self.make_user("other@example.test", Profile.Role.ACCOUNT_EXECUTIVE)
        self.bdr = self.make_user("bdr@example.test", Profile.Role.INSIDE_SALES)
        self.manager = self.make_user("manager@example.test", Profile.Role.MANAGER)
        self.queue = reverse("crm_lead_list")
        self.lead = self.submit("North")
        self.client.force_login(self.ae)

    def submit(self, company, *, owner=None, rep=None):
        form, lead = crm.submit_lead(rep or self.bdr, {
            "company_name": company, "contact_name": "Sample Contact",
            "contact_email": "contact@example.test", "context": "Requested a call.",
            "assigned_to": (owner or self.ae).pk, "first_contact_date": "07 Nov, 2026",
        })
        self.assertIsNotNone(lead, form.errors)
        return lead

    def assert_rows(self, response, *expected):
        self.assertCountEqual([row.pk for row in response.context["page_obj"]], [row.pk for row in expected])
        self.assertEqual(response.context["summary"]["total"], len(expected))

    def assert_order(self, sort, *expected, **params):
        response = self.client.get(self.queue, {"sort": sort, **params})
        self.assertEqual([row.pk for row in response.context["page_obj"]], [row.pk for row in expected])
        self.assertEqual(response.context["filter_form"]["sort"].value(), sort or "next_action_date")
        self.assertContains(response, 'aria-sort="descending"' if sort.startswith("-") else 'aria-sort="ascending"', count=1)
        return response

    def test_sort_menu_and_all_text_headings_use_displayed_values(self):
        self.other.last_name = "Anderson"
        self.other.save()
        rep = self.make_user("amy@example.test", Profile.Role.INTERN, name="amy Agent")
        second = self.submit("alpha", owner=self.other, rep=rep)
        Escalation.objects.filter(pk=second.pk).update(status="following_up", next_action_owner=rep)
        Prospect.objects.filter(pk=second.prospect_id).update(lead_source="referral")
        Prospect.objects.filter(pk=self.lead.prospect_id).update(lead_source="inbound")
        response = self.client.get(self.queue)
        self.assertContains(response, '<th scope="col"', count=8)
        self.assertEqual(len(response.context["filter_form"].fields["sort"].choices), 16)
        self.assertContains(response, 'href="?sort=-next_action_date"')
        for key in ("company", "salesperson", "assigned_to", "lead_source", "status", "next_owner"):
            with self.subTest(key=key):
                first, last = (self.lead, second) if key == "lead_source" else (second, self.lead)
                self.assert_order(key, first, last, assigned_to="")
                self.assert_order("-" + key, last, first, assigned_to="")
        # "Sales intern" follows "Inside sales" even though their stored codes sort differently.
        Prospect.objects.filter(pk=second.prospect_id).update(lead_source="inbound")
        self.assert_order("lead_source", self.lead, second, assigned_to="")
        self.assert_order("-lead_source", second, self.lead, assigned_to="")
        Escalation.objects.filter(pk=second.pk).update(status="converted")
        self.assert_order("status", second, self.lead, assigned_to="")
        self.assert_rows(self.client.get(self.queue, {"sort": "assigned_to__password"}))

    def test_next_action_dates_sort_chronologically_and_undated_last(self):
        old = self.submit("Old")
        later = self.submit("Later")
        converted = self.submit("Pipeline")
        for lead, due in [(old, "2026-12-28"), (later, "2027-01-01"), (converted, "2026-01-01")]:
            Escalation.objects.filter(pk=lead.pk).update(next_action="Call", next_action_date=due)
        Escalation.objects.filter(pk=converted.pk).update(status="converted")
        self.assert_order("", old, later, converted, self.lead)
        self.assert_order("next_action_date", old, later, converted, self.lead)
        self.assert_order("-next_action_date", later, old, converted, self.lead)

    def test_outreach_shows_latest_or_first_match_without_duplicating_or_hiding_leads(self):
        other = self.submit("Second")
        missing = self.submit("Missing")
        for lead, seq, event, day in [
            (self.lead, 1, "connection_request", 9), (self.lead, 2, "connection_request", 7),
            (self.lead, 3, "connection_accepted", 10), (self.lead, 4, "inbound_response", 10),
            (other, 1, "connection_request", 8),
        ]:
            Outreach.objects.create(prospect=lead.prospect, sequence_number=seq, activity_type=event,
                                    outreach_date=date(2026, 12, day), medium="linkedin", recorded_by=self.bdr)
        response = self.assert_order("-outreach_date", self.lead, other, missing)
        rows = list(response.context["page_obj"])
        self.assertEqual((rows[0].outreach_label, rows[0].outreach_date), ("Prospect response", date(2026, 12, 10)))
        self.assertIsNone(rows[-1].outreach_date)
        self.assertContains(response, '<td>Not recorded</td>')
        self.assertEqual(response.context["summary"]["total"], 3)
        request = {"outreach_event": "connection_request"}
        response = self.assert_order("outreach_date", self.lead, other, missing, **request)
        self.assertContains(response, '<time datetime="2026-12-07">07 Dec, 2026</time>')
        self.assert_order("-outreach_date", other, self.lead, missing, **request)
        response = self.assert_order("outreach_date", self.lead, missing, other, outreach_event="connection_accepted")
        self.assertContains(response, '<time datetime="2026-12-10">10 Dec, 2026</time>')
        self.assertEqual(Outreach.objects.count(), 5)
        self.assert_rows(self.client.get(self.queue, {"outreach_event": "bad"}))

    def test_sort_applies_before_pagination_and_survives_round_trip(self):
        for i in range(25):
            self.submit(f"North {i:02}")
        self.submit("South")
        pairs = [("search", "North"), ("status", "new"), ("status", "following_up"),
                 ("outreach_event", "connection_request"), ("sort", "-company"), ("page", "2")]
        url = reverse("crm_lead_list", query=pairs)
        response = self.client.get(url)
        self.assertEqual(response.context["summary"]["total"], 26)
        self.assertEqual(list(response.context["page_obj"]), [self.lead])
        self.assertContains(response, 'href="?search=North&amp;status=new&amp;status=following_up&amp;outreach_event=connection_request&amp;sort=company"')
        detail = reverse("crm_lead_detail", args=[self.lead.pk], query=pairs)
        self.assertContains(response, escape(detail))
        self.assertContains(self.client.get(detail), escape(url))

    def test_autoapproval_approval_and_reopening_set_editable_dates_only_once(self):
        self.assertEqual((self.lead.next_action, self.lead.next_action_date), ("", None))
        automatic = self.submit("Manager", rep=self.manager)
        self.assertEqual(automatic.next_action_date, localtime.localdate() + timedelta(days=7))
        with patch("django.utils.timezone.localdate", return_value=date(2026, 12, 17)):
            _, approved = crm.approve_lead(self.manager, self.lead.pk, {"version": 1})
        self.assertEqual(approved.next_action, "Follow up with prospect")
        self.assertEqual(approved.next_action_date, date(2026, 12, 24))
        self.assertEqual(approved.activities.get(kind="approved").changes["next_action_date"]["after"], "2026-12-24")
        row = self.client.get(self.queue, {"search": "North"}).context["page_obj"][0]
        self.assertEqual(row.next_owner_id, self.ae.pk)
        for action, due in [("", ""), ("Call", ""), ("", "2026-12-23")]:
            form, saved = crm.update_lead(self.ae, approved.pk, {
                "version": 2, "status": "new", "next_action": action, "next_action_date": due,
            })
            self.assertIsNone(saved)
            self.assertTrue(form.errors)
        form, saved = crm.update_lead(self.ae, approved.pk, {
            "version": 2, "status": "new", "next_action": "Call", "next_action_date": "02 Nov, 2026",
        })
        self.assertIsNotNone(saved, form.errors)
        _, edited = crm.update_lead(self.ae, approved.pk, {"version": 3, "status": "following_up"})
        self.assertEqual((edited.next_action, edited.next_action_date), ("Call", date(2026, 11, 2)))
        _, dead = crm.mark_dead(self.ae, approved.pk, {"version": 4})
        self.assertIsNone(dead.next_action_date)
        with patch("django.utils.timezone.localdate", return_value=date(2026, 12, 28)):
            _, reopened = crm.update_lead(self.ae, approved.pk, {"version": 5, "status": "new"})
        self.assertEqual(reopened.next_action_date, date(2027, 1, 4))
        self.assertEqual(reopened.next_action, "Follow up with prospect")

    def test_approval_respects_existing_work_and_dead_status(self):
        Escalation.objects.filter(pk=self.lead.pk).update(
            next_action="Call", next_action_date="2025-01-01", next_action_owner=self.bdr,
        )
        _, lead = crm.approve_lead(self.manager, self.lead.pk, {"version": 1})
        self.assertEqual((lead.next_action, lead.next_action_date, lead.next_action_owner),
                         ("Call", date(2025, 1, 1), self.bdr))
        pending = self.submit("Pending")
        crm.mark_dead(self.ae, pending.pk, {"version": 1})
        _, dead = crm.approve_lead(self.manager, pending.pk, {"version": 2})
        self.assertEqual((dead.next_action, dead.next_action_date), ("", None))

    def test_dashboard_defaults_by_active_role_and_all_reps(self):
        linkedin = self.make_user("linkedin@example.test", Profile.Role.LINKEDIN_OUTREACH)
        second = self.submit("East", rep=linkedin)
        other = self.submit("West", owner=self.other)
        self.ae.profile.set_roles(["manager", "account_executive"])
        self.client.post(reverse("choose_role"), {"role": "account_executive"})
        response = self.client.get(reverse("dashboard"), follow=True)
        self.assert_rows(response, self.lead, second)
        filters = response.context["filter_form"].cleaned_data
        self.assertEqual(filters["assigned_to"], self.ae)
        self.assertIsNone(filters["salesperson"])
        self.assertCountEqual(filters["status"], set(Escalation.Status.values) - {"dropped"})
        self.assertContains(response, "Business Development Rep (BDR)")
        self.assertContains(response, "Account Executive")
        self.assert_rows(self.client.get(self.queue, {"salesperson": linkedin.pk}), second)
        self.assert_rows(self.client.get(self.queue, {"assigned_to": ""}), self.lead, second, other)
        self.client.post(reverse("choose_role"), {"role": "manager"})
        self.assert_rows(self.client.get(self.queue), self.lead, second, other)

    def test_status_union_survives_detail_save_and_back_link(self):
        closed = self.submit("South")
        crm.mark_dead(self.ae, closed.pk, {"version": 1})
        other = self.submit("West", owner=self.other)
        crm.update_lead(self.other, other.pk, {"version": 1, "status": "following_up"})
        pairs = [("assigned_to", ""), ("status", "new"), ("status", "following_up"), ("page", "1")]
        queue = reverse("crm_lead_list", query=pairs)
        detail = reverse("crm_lead_detail", args=[self.lead.pk], query=pairs)
        response = self.client.get(queue)
        self.assert_rows(response, self.lead, other)
        self.assertContains(response, escape(detail))
        saved = self.client.post(detail, {"version": 1, "status": "dropped"}, follow=True)
        self.assertEqual(saved.redirect_chain, [(detail, 302)])
        self.assertContains(saved, escape(queue))
        self.assert_rows(self.client.get(queue), other)
        self.assert_rows(self.client.get(self.queue))
        self.assert_rows(self.client.get(self.queue, {"status": "dropped"}), self.lead, closed)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.status, "dropped")
        self.assertEqual(self.lead.approval_status, "pending")
        self.assertIsNone(self.lead.approved_by)
        self.assertEqual(self.lead.activities.filter(kind="lead_updated").count(), 1)

    def test_empty_or_unknown_status_does_not_broaden_results(self):
        for params in [{"status_filter": "1"}, {"status": ["new", "unknown"]}]:
            response = self.client.get(self.queue, params)
            self.assert_rows(response)
            self.assertIn("status", response.context["filter_form"].errors)

    def test_dead_clears_follow_up_for_both_pending_and_approved_leads(self):
        approved = self.submit("Approved", rep=self.manager)
        for lead in (self.lead, approved):
            Escalation.objects.filter(pk=lead.pk).update(
                next_action="Call", next_action_date="2026-11-07", next_action_owner=self.bdr,
            )
            response = self.client.post(lead.get_absolute_url(), {"version": 1, "status": "dropped"})
            self.assertRedirects(response, lead.get_absolute_url())
            lead.refresh_from_db()
            self.assertEqual(lead.status, "dropped")
            self.assertEqual(lead.next_action, "")
            self.assertIsNone(lead.next_action_date)
            self.assertIsNone(lead.next_action_owner)
            self.assertEqual(lead.approval_status, "approved" if lead == approved else "pending")

    def test_pending_status_preserves_unrelated_data_and_rejects_stale_save(self):
        Escalation.objects.filter(pk=self.lead.pk).update(
            next_action="Call", next_action_date="2026-11-07", next_action_owner=self.bdr,
        )
        detail = self.lead.get_absolute_url()
        form = self.client.get(detail).context["form"]
        for key in ("assigned_to", "next_action", "next_action_owner", "next_action_date", "comment"):
            self.assertNotIn(key, form.fields)
            self.assertEqual(self.client.post(detail, {"version": 1, "status": "new", key: "1"}).status_code, 403)
        response = self.client.post(detail, {
            "version": 1, "status": "discovery_scheduled",
            "discovery_at": "07 Nov, 2026 11:30", "discovery_timezone": "America/Chicago",
            "discovery_outcome": "Do not apply", "drop_reason": "Do not apply",
        }, follow=True)
        self.assertContains(response, 'value="07 Nov, 2026 11:30"')
        self.assertContains(response, "07 Nov, 2026")
        self.assertNotContains(response, "2026-11-07")
        self.assertContains(self.client.post(detail, {"version": 1, "status": "dropped"}), "Reload it")
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.discovery_at, datetime(2026, 11, 7, 17, 30, tzinfo=timezone.utc))
        self.assertEqual(self.lead.discovery_outcome, "")
        self.assertEqual(self.lead.drop_reason, "")
        self.assertEqual(self.lead.next_action, "Call")
        self.assertEqual(self.lead.next_action_owner, self.bdr)
        self.assertEqual(self.lead.next_action_date, date(2026, 11, 7))
        self.assertEqual(self.lead.assigned_to, self.ae)
        self.assertEqual(self.lead.prospect.owner, self.bdr)

    def test_pending_edit_checks_ownership_and_csrf(self):
        data = {"version": 1, "status": "dropped"}
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(self.ae)
        self.assertEqual(guarded.post(self.lead.get_absolute_url(), data).status_code, 403)
        ai = self.make_user("observer@example.test", Profile.Role.AI_USER)
        for user in (self.other, self.bdr, ai):
            self.client.force_login(user)
            self.assertNotContains(self.client.get(self.lead.get_absolute_url()), "Save status")
            for operation in (crm.update_lead, crm.mark_dead):
                with self.assertRaises(PermissionDenied):
                    operation(user, self.lead.pk, data)
            self.assertEqual(self.client.post(self.lead.get_absolute_url(), data).status_code, 403)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.status, "new")

    def test_browser_filters_leave_api_and_pipeline_unchanged(self):
        other = self.submit("West", owner=self.other)
        crm.mark_dead(self.ae, self.lead.pk, {"version": 1})
        headers = {"Authorization": self.bearer(self.ae)}
        api = reverse("api_crm_leads")
        rows = self.client.get(api, headers=headers).json()["results"]
        self.assertCountEqual([r["id"] for r in rows], [self.lead.pk, other.pk])
        self.assertEqual(self.client.get(api, {"status": "dropped"}, headers=headers).json()["count"], 1)
        pipeline = self.client.get(reverse("crm_opportunity_list"))
        self.assertNotContains(pipeline, 'name="status_filter"')
        self.assertContains(pipeline, '<select name="status"')

    def test_dates_in_filters_and_structured_history(self):
        day = date(2026, 11, 7)
        self.assertEqual(formats.date_format(day), "07 Nov, 2026")
        self.assertEqual(self.lead.prospect.first_contact_date, day)
        Escalation.objects.filter(pk=self.lead.pk).update(escalated_at=datetime(2026, 11, 7, 12, tzinfo=timezone.utc))
        response = self.client.get(self.queue, {"date_from": "2026-11-07", "date_to": "07 Nov, 2026"})
        self.assert_rows(response, self.lead)
        self.assertContains(response, 'value="07 Nov, 2026"', count=2)
        self.assert_rows(self.client.get(self.queue, {"date_from": "08 Nov, 2026"}))
        self.assertEqual(activity_value("2026-11-07", "expected_close_date"), "07 Nov, 2026")
        self.assertEqual(activity_value("2026-11-07", "comment"), "2026-11-07")
        self.assertEqual(handoff_dates("Outreach #7: Call on 2026-11-07 (date only)."),
                         "Outreach #7: Call on 07 Nov, 2026 (date only).")
