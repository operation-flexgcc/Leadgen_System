from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from outreach import crm
from outreach.models import (
    CompanyUpdateAudit, CRMActivity, Escalation, Outreach, OutreachUpdateAudit, Profile,
    ProspectUpdateAudit,
)
from outreach.tests.test_company_api import CompanyApiTestMixin


class SalesManagerTests(CompanyApiTestMixin, TestCase):
    def setUp(self):
        self.admin = self.make_user("admin@example.test", Profile.Role.SYSTEM_ADMIN)
        self.manager = self.make_user("north@example.test", Profile.Role.SALES_MANAGER, "North Manager")
        self.other = self.make_user("south@example.test", Profile.Role.SALES_MANAGER, "South Manager")
        self.rep = self.report("North Rep", self.manager)
        self.executive = self.report("North Executive", self.manager, Profile.Role.ACCOUNT_EXECUTIVE)
        self.outsider = self.report("South Rep", self.other)
        self.headers = {"Authorization": self.bearer(self.manager)}

    def report(self, name, boss, role=Profile.Role.INSIDE_SALES):
        user = self.make_user(name.replace(" ", "").lower() + "@example.test", role, name)
        user.profile.reports_to = boss
        user.profile.save(update_fields=["reports_to"])
        return user

    def data(self, company, executive):
        return {
            "company_name": company, "website": f"https://{company.lower()}.example.test",
            "contact_name": "Customer", "contact_email": "customer@example.test",
            "context": "Requested a call", "assigned_to": executive.pk,
        }

    def submit(self, user, company, executive):
        form, lead = crm.submit_lead(user, self.data(company, executive))
        self.assertIsNotNone(lead, form.errors)
        return lead

    def convert(self, manager, lead):
        form, opportunity = crm.convert_lead(manager, lead.pk, {
            "name": lead.prospect.company_name + " deal", "requirements": "Discuss support",
            "stage": "qualified", "probability": 20, "decision_note": "Good fit",
            "assigned_to": manager.pk,
        })
        self.assertIsNotNone(opportunity, form.errors)
        return opportunity

    def record_activity(self, lead):
        return Outreach.objects.create(
            prospect=lead.prospect, sequence_number=1, medium=Outreach.Medium.EMAIL,
            outreach_date=timezone.localdate(), recorded_by=lead.prospect.owner,
            response="Requested a proposal",
        )

    def patch(self, route, pk, **data):
        return self.client.patch(reverse(route, args=[pk]), data, content_type="application/json", headers=self.headers)

    def test_only_admin_can_configure_sales_manager_and_reporting_relationship(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("user_create")), "Reports to")
        add = self.client.post(reverse("user_create"), {
            "full_name": "New Supervisor", "email": "supervisor@example.test",
            "roles": ["sales_manager"],
        })
        self.assertRedirects(add, reverse("user_list"))
        manager = get_user_model().objects.get(email="supervisor@example.test")
        payload = {"full_name": "North Rep", "email": self.rep.email, "roles": ["inside_sales"],
                   "reports_to": manager.pk}
        url = reverse("user_update", args=[self.rep.pk])
        self.assertRedirects(self.client.post(url, payload), reverse("user_list"))
        self.rep.profile.refresh_from_db()
        self.assertEqual(self.rep.profile.reports_to, manager)
        self.assertContains(self.client.get(reverse("user_list")), "New Supervisor", count=2)
        for actor in (self.manager, self.rep, self.make_user("ops@example.test", Profile.Role.MANAGER)):
            self.client.force_login(actor)
            self.assertEqual(self.client.post(url, {**payload, "reports_to": self.other.pk}).status_code, 403)
        self.rep.profile.refresh_from_db()
        self.assertEqual(self.rep.profile.reports_to, manager)

    def test_invalid_team_assignments_and_removing_manager_with_reports_are_blocked(self):
        self.client.force_login(self.admin)
        inactive = self.make_user("inactive@example.test", Profile.Role.SALES_MANAGER)
        inactive.is_active = False
        inactive.save()
        for user, role, boss in (
            (self.rep, "inside_sales", self.rep.pk), (self.rep, "inside_sales", self.executive.pk),
            (self.rep, "inside_sales", inactive.pk), (self.manager, "sales_manager", self.other.pk),
            (self.manager, "account_executive", ""), (self.rep, "manager", self.manager.pk),
        ):
            response = self.client.post(reverse("user_update", args=[user.pk]), {
                "full_name": user.get_full_name(), "email": user.email, "roles": [role], "reports_to": boss,
            })
            self.assertIn("reports_to", response.context["form"].errors)
        self.client.post(reverse("user_delete", args=[self.manager.pk]))
        self.manager.refresh_from_db()
        self.assertTrue(self.manager.is_active)
        self.assertEqual(self.manager.profile.role, Profile.Role.SALES_MANAGER)

    def test_report_submission_defaults_to_own_manager_and_approved_lead_can_be_reassigned(self):
        self.client.force_login(self.rep)
        page = self.client.get(reverse("crm_submit"))
        self.assertEqual(page.context["form"]["assigned_to"].value(), self.manager.pk)
        self.assertNotContains(page, self.other.email)
        for outsider in (self.other, self.outsider, self.rep):
            form, rejected = crm.submit_lead(self.rep, self.data("Invalid", outsider))
            self.assertIsNone(rejected)
            self.assertIn("assigned_to", form.errors)
        lead = self.submit(self.rep, "Northern", self.manager)
        self.assertEqual(lead.approval_status, "pending")
        url = reverse("crm_approve", args=[lead.pk])
        self.assertEqual(self.client.post(url, {"version": lead.version}).status_code, 403)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(lead.get_absolute_url()), url)
        self.assertEqual(self.client.post(url, {"version": lead.version}).status_code, 302)
        lead.refresh_from_db()
        self.assertEqual(lead.approved_by, self.manager)
        self.assertEqual(lead.approval_status, "approved")
        for field, target in [("assigned_to", self.other), ("assigned_to", self.rep), ("next_action_owner", self.outsider)]:
            result = self.patch("api_crm_lead_detail", lead.pk, version=lead.version, **{field: target.pk})
            self.assertEqual(result.status_code, 400, result.content)
        saved = self.patch("api_crm_lead_detail", lead.pk, version=lead.version,
                           assigned_to=self.executive.pk, next_action_owner=self.rep.pk)
        self.assertEqual(saved.status_code, 200, saved.content)
        lead.refresh_from_db()
        self.assertEqual(lead.assigned_to, self.executive)
        self.assertEqual(lead.next_action_owner, self.rep)
        self.assertContains(self.client.get(lead.get_absolute_url()), "Manager approved")

    def test_own_lead_and_pipeline_create_edit_and_reassign(self):
        lead = self.submit(self.manager, "PersonalFirm", self.manager)
        self.assertEqual(lead.prospect.owner_id, self.manager.pk)
        self.assertEqual(lead.approval_status, "approved")
        opportunity = self.convert(self.manager, lead)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse("crm_opportunity_list")), "PersonalFirm deal")
        self.assertContains(self.client.get(opportunity.get_absolute_url()), self.executive.email)
        for key in ("assigned_to", "next_action_owner"):
            result = self.patch("api_crm_opportunity_detail", opportunity.pk,
                                version=opportunity.version, **{key: self.other.pk})
            self.assertEqual(result.status_code, 400, result.content)
        saved = self.patch("api_crm_opportunity_detail", opportunity.pk, version=opportunity.version,
                           assigned_to=self.executive.pk, name="Revised deal")
        self.assertEqual(saved.status_code, 200, saved.content)
        opportunity.refresh_from_db()
        self.assertEqual(opportunity.name, "Revised deal")
        self.assertEqual(opportunity.escalation.assigned_to, self.executive)

    def test_dashboard_activity_and_exports_are_team_scoped_read_only_for_rep_history(self):
        lead = self.submit(self.rep, "Northern", self.manager)
        event = self.record_activity(lead)
        other = self.submit(self.outsider, "Southern", self.other)
        self.submit(self.manager, "PersonalFirm", self.manager)
        self.client.force_login(self.manager)
        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual(dashboard.context["summary"]["total"], 2)
        self.assertContains(dashboard, "North Rep")
        self.assertNotContains(dashboard, "South Rep")
        rep_only = self.client.get(reverse("dashboard"), {"owner": self.rep.pk})
        self.assertContains(rep_only, "Northern")
        self.assertNotContains(rep_only, "PersonalFirm")
        self.assertContains(self.client.get(lead.prospect.get_absolute_url()), event.response)
        self.assertEqual(self.client.get(reverse("outreach_update", args=[event.pk])).status_code, 403)
        self.assertEqual(self.client.get(other.prospect.get_absolute_url()).status_code, 404)
        exported = self.client.get(reverse("company_export", args=["csv"]))
        self.assertContains(exported, "Northern")
        self.assertNotContains(exported, "Southern")
        for name in ("user_list", "crm_migration_review", "prospect_bulk_import"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(other.prospect.get_absolute_url()).status_code, 404)
        self.assertNotContains(self.client.get(reverse("crm_lead_list")), "PersonalFirm")

    def test_other_team_is_excluded_from_crm_filters_details_edits_and_aggregates(self):
        own = self.submit(self.rep, "Northern", self.manager)
        outsider = self.submit(self.outsider, "Southern", self.other)
        pipeline = self.convert(self.other, self.submit(self.other, "Secret", self.other))
        for actor in (self.manager, self.executive):
            self.client.force_login(actor)
            page = self.client.get(reverse("crm_lead_list"), {"assigned_to": ""})
            self.assertEqual(page.context["summary"]["total"], 1)
            self.assertContains(page, own.prospect.company_name)
            self.assertNotContains(page, "South Rep")
            self.assertNotContains(page, self.other.email)
            self.assertEqual(self.client.get(outsider.get_absolute_url()).status_code, 404)
            self.assertEqual(self.client.get(pipeline.get_absolute_url()).status_code, 404)
            self.assertEqual(self.client.get(reverse("crm_opportunity_list")).context["summary"]["total"], 0)
            for action in ("crm_approve", "crm_comment", "crm_dead", "crm_convert", "crm_lead_detail"):
                response = self.client.post(reverse(action, args=[outsider.pk]), {"version": outsider.version})
                self.assertIn(response.status_code, (403, 404))
        outsider.refresh_from_db()
        self.assertEqual(outsider.approval_status, Escalation.Approval.PENDING)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("crm_lead_list")), "Southern")

    def test_team_activity_combines_recorded_events_and_filters_on_actor_and_record(self):
        lead = self.submit(self.rep, "Northern", self.manager)
        event = self.record_activity(lead)
        outsider = self.submit(self.outsider, "Southern", self.other)
        CRMActivity.objects.create(actor=self.rep, escalation=outsider, kind="comment", comment="Former deal")
        CRMActivity.objects.create(actor=self.executive, escalation=lead, kind="comment", comment="Team call")
        for model, kwargs in (
            (CompanyUpdateAudit, {"company": lead.prospect.company}),
            (ProspectUpdateAudit, {"prospect": lead.prospect}),
            (OutreachUpdateAudit, {"outreach": event}),
        ):
            model.objects.create(**kwargs, modified_by=self.rep, changed_values={"response": "Updated"})
        url = reverse("team_activity")
        self.client.force_login(self.manager)
        response = self.client.get(url)
        self.assertContains(response, "Team call")
        self.assertContains(response, "Requested a proposal")
        self.assertContains(response, "Requested a call")
        self.assertNotContains(response, "Southern")
        self.assertNotContains(response, "Former deal")
        filtered = self.client.get(url, {"member": self.rep.pk})
        self.assertNotContains(filtered, "Team call")
        self.assertEqual(filtered.context["page_obj"].paginator.count, 6)
        self.assertEqual(self.client.get(url, {"member": self.outsider.pk}).status_code, 404)
        for i in range(30):
            CRMActivity.objects.create(actor=self.executive, escalation=lead, kind="comment", comment=f"Note {i}")
        second = self.client.get(url, {"member": self.executive.pk, "page": 2})
        self.assertContains(second, "Team call")
        self.assertNotContains(second, "Note 29")
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_bearer_api_follows_current_team_for_lists_details_activity_and_write_permissions(self):
        own = self.submit(self.rep, "Northern", self.manager)
        event = self.record_activity(own)
        other = self.submit(self.outsider, "Southern", self.other)
        other_event = self.record_activity(other)
        pipeline = self.convert(self.other, self.submit(self.other, "Secret", self.other))
        for name, pk, blocked in (
            ("api_crm_lead_detail", own.pk, other.pk), ("api_crm_activity", own.pk, other.pk),
            ("api_prospect_detail", own.prospect_id, other.prospect_id),
            ("api_prospect_outreach_list", own.prospect_id, other.prospect_id),
            ("api_company_detail", own.prospect.company_id, other.prospect.company_id),
            ("api_outreach_detail", event.pk, other_event.pk),
        ):
            self.assertEqual(self.client.get(reverse(name, args=[pk]), headers=self.headers).status_code, 200)
            result = self.client.get(reverse(name, args=[blocked]), headers=self.headers)
            self.assertIn(result.status_code, (403, 404), result.content)
        self.assertEqual(self.patch("api_outreach_detail", event.pk, response="Changed").status_code, 403)
        self.assertEqual(self.patch("api_crm_opportunity_detail", pipeline.pk, name="Changed", version=1).status_code, 404)
        for name, count in [("api_crm_leads", 1), ("api_crm_opportunities", 0)]:
            result = self.client.get(reverse(name), headers=self.headers)
            self.assertEqual(result.json()["count"], count)
            self.assertNotContains(result, "Southern")

    def test_transfer_moves_rep_history_without_disclosing_or_changing_the_former_teams_deal(self):
        lead = self.submit(self.rep, "Northern", self.manager)
        self.record_activity(lead)
        crm.approve_lead(self.manager, lead.pk, {"version": lead.version})
        Escalation.objects.filter(pk=lead.pk).update(next_action="Private negotiation")
        url = reverse("api_prospect_detail", args=[lead.prospect_id])
        self.assertEqual(self.client.get(url, headers=self.headers).status_code, 200)
        self.rep.profile.reports_to = self.other
        self.rep.profile.save()
        self.assertIn(self.client.get(url, headers=self.headers).status_code, (403, 404))
        self.client.force_login(self.other)
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "Northern")
        self.assertNotContains(page, "Private negotiation")
        self.assertNotContains(self.client.get(lead.prospect.get_absolute_url()), lead.get_absolute_url())
        self.assertEqual(self.client.get(lead.get_absolute_url()).status_code, 404)
        lead.refresh_from_db()
        self.assertEqual(lead.assigned_to, self.manager)

    def test_switching_between_sales_manager_and_executive_cannot_open_another_team(self):
        self.manager.profile.set_roles([Profile.Role.SALES_MANAGER, Profile.Role.ACCOUNT_EXECUTIVE])
        outside = self.submit(self.outsider, "Southern", self.other)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse("choose_role")), "Sales Manager")
        for role in ("sales_manager", "account_executive"):
            self.client.post(reverse("choose_role"), {"role": role})
            self.assertEqual(self.client.get(outside.get_absolute_url()).status_code, 404)
