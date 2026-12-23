from datetime import date, timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class FollowUpMigrationTests(TransactionTestCase):
    def test_only_approved_open_leads_with_neither_field_get_a_deadline(self):
        previous = ("outreach", "0018_account_executive_label")
        current = ("outreach", "0019_schedule_open_lead_follow_ups")
        executor = MigrationExecutor(connection)
        try:
            executor.migrate([previous])
            apps = executor.loader.project_state([previous]).apps
            owner = apps.get_model("auth", "User").objects.create(username="owner")
            prospect = apps.get_model("outreach", "Prospect")
            company = apps.get_model("outreach", "CompanyIdentity")
            lead = apps.get_model("outreach", "Escalation")

            def create(name, **fields):
                record = prospect.objects.create(
                    company=company.objects.create(key=name), company_name=name, created_by=owner,
                )
                return lead.objects.create(prospect=record, assigned_to=owner, **fields)

            eligible = [create(status, status=status, historical=True, next_action="  ") for status in
                        ["new", "following_up", "discovery_scheduled", "discovery_completed"]]
            overdue = date(2025, 1, 1)
            untouched = [
                create("Pending", approval_status="pending"),
                create("Dead", status="dropped"),
                create("Converted", status="converted"),
                create("Overdue", next_action="Call", next_action_date=overdue, next_action_owner=owner),
                create("Date only", next_action_date=overdue),
                create("Action only", next_action="Call"),
            ]
            before = list(lead.objects.filter(pk__in=[row.pk for row in untouched]).order_by("pk").values())
            MigrationExecutor(connection).migrate([current])
            for row in eligible:
                row.refresh_from_db()
                self.assertEqual(row.next_action, "Follow up with prospect")
                self.assertEqual(row.next_action_date, timezone.localdate() + timedelta(days=7))
                self.assertEqual(row.version, 2)
                self.assertIsNone(row.next_action_owner_id)
                self.assertEqual(row.assigned_to_id, owner.pk)
            self.assertEqual(before, list(lead.objects.filter(pk__in=[row.pk for row in untouched]).order_by("pk").values()))
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())


class PasswordProvisionMigrationTests(TransactionTestCase):
    def test_existing_accounts_keep_roles_and_passwords_without_trusting_old_passwords(self):
        executor = MigrationExecutor(connection)
        try:
            old = ("outreach", "0016_lead_intake_approval_and_ownership")
            new = ("outreach", "0017_profile_password_provisioned_by_admin")
            executor.migrate([old])
            apps = executor.loader.project_state([old]).apps
            user = apps.get_model("auth", "User").objects.create(
                username="existing", email="existing@example.com", password="!existing-unusable-password",
            )
            apps.get_model("outreach", "Profile").objects.create(user_id=user.pk, role="inside_sales")
            executor = MigrationExecutor(connection)
            executor.migrate([new])
            apps = executor.loader.project_state([new]).apps
            profile = apps.get_model("outreach", "Profile").objects.get(user_id=user.pk)
            self.assertFalse(profile.password_provisioned_by_admin)
            self.assertEqual(profile.role, "inside_sales")
            self.assertEqual(apps.get_model("auth", "User").objects.get(pk=user.pk).password, "!existing-unusable-password")
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())


class CompanyIdentityMigrationTests(TransactionTestCase):
    migrate_from = ("outreach", "0003_prospect_import_key_prospect_import_source_and_more")
    migrate_to = ("outreach", "0004_company_identity_and_api_tokens")

    def setUp(self):
        super().setUp()
        self.executor = MigrationExecutor(connection)
        self.executor.migrate([self.migrate_from])
        old_apps = self.executor.loader.project_state([self.migrate_from]).apps
        User = old_apps.get_model("auth", "User")
        Prospect = old_apps.get_model("outreach", "Prospect")
        creator = User.objects.create(username="migration-admin", email="admin@example.com")

        common = {
            "owner_id": None,
            "stage": "research",
            "company_name": "Shared Advisory",
            "location": "Chicago, IL",
            "created_by_id": creator.pk,
        }
        Prospect.objects.create(
            **common,
            workstream="intern",
            website="https://shared.example.com",
            import_key="shared.example.com",
        )
        Prospect.objects.create(
            **common,
            workstream="linkedin_outreach",
            website="https://www.shared.example.com/about",
            import_key="shared.example.com",
        )
        Prospect.objects.create(
            owner_id=None,
            workstream="inside_sales",
            stage="research",
            company_name="Distinct Advisory",
            website="https://distinct.example.com",
            location="Boston, MA",
            created_by_id=creator.pk,
        )

        self.executor = MigrationExecutor(connection)
        self.executor.migrate([self.migrate_to])
        self.apps = self.executor.loader.project_state([self.migrate_to]).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_existing_records_are_backfilled_and_cross_workstream_duplicates_share_id(self):
        Prospect = self.apps.get_model("outreach", "Prospect")
        CompanyIdentity = self.apps.get_model("outreach", "CompanyIdentity")
        shared = Prospect.objects.filter(company_name="Shared Advisory")

        self.assertEqual(Prospect.objects.filter(company_id__isnull=True).count(), 0)
        self.assertEqual(CompanyIdentity.objects.count(), 2)
        self.assertEqual(shared.values("company_id").distinct().count(), 1)


class RemoveResearchStageMigrationTests(TransactionTestCase):
    migrate_from = ("outreach", "0008_outreach_update_audit")
    migrate_to = ("outreach", "0009_remove_research_stage")

    def setUp(self):
        super().setUp()
        self.executor = MigrationExecutor(connection)
        self.executor.migrate([self.migrate_from])
        old_apps = self.executor.loader.project_state([self.migrate_from]).apps
        User = old_apps.get_model("auth", "User")
        CompanyIdentity = old_apps.get_model("outreach", "CompanyIdentity")
        Prospect = old_apps.get_model("outreach", "Prospect")
        creator = User.objects.create(username="stage-migration-admin")
        research_company = CompanyIdentity.objects.create(
            key="research-stage.example.com"
        )
        contacted_company = CompanyIdentity.objects.create(
            key="contacted-stage.example.com"
        )
        Prospect.objects.create(
            company=research_company,
            stage="research",
            company_name="Research Stage Advisory",
            website="https://research-stage.example.com",
            created_by=creator,
        )
        Prospect.objects.create(
            company=contacted_company,
            stage="contacted",
            company_name="Contacted Stage Advisory",
            website="https://contacted-stage.example.com",
            created_by=creator,
        )

        self.executor = MigrationExecutor(connection)
        self.executor.migrate([self.migrate_to])
        self.apps = self.executor.loader.project_state([self.migrate_to]).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_research_records_are_promoted_and_other_stages_are_unchanged(self):
        Prospect = self.apps.get_model("outreach", "Prospect")

        self.assertEqual(
            Prospect.objects.get(company_name="Research Stage Advisory").stage,
            "eligible",
        )
        self.assertEqual(
            Prospect.objects.get(company_name="Contacted Stage Advisory").stage,
            "contacted",
        )


class ExecutiveCRMMigrationTests(TransactionTestCase):
    def test_additive_migration_preserves_legacy_records_without_creating_handoffs(self):
        previous = ("outreach", "0009_remove_research_stage")
        executor = MigrationExecutor(connection)
        self.addCleanup(self.restore_latest_schema)
        executor.migrate([previous])
        apps = executor.loader.project_state([previous]).apps
        user = apps.get_model("auth", "User").objects.create(username="crm-migration-source")
        company = apps.get_model("outreach", "CompanyIdentity").objects.create(key="legacy.example.com")
        prospect = apps.get_model("outreach", "Prospect").objects.create(company=company, created_by=user, owner=user, workstream="inside_sales", stage="interested", company_name="Legacy firm", website="https://legacy.example.com", interest_signal="Requested meeting", comments="Keep all notes")
        outreach = apps.get_model("outreach", "Outreach").objects.create(prospect=prospect, recorded_by=user, sequence_number=1, medium="email", outreach_date="2026-09-01", response="Client reply")
        before = {key: value for key, value in prospect.__dict__.items() if key != "_state"}
        self.restore_latest_schema()
        executor = MigrationExecutor(connection)
        apps = executor.loader.project_state(executor.loader.graph.leaf_nodes()).apps
        saved = apps.get_model("outreach", "Prospect").objects.get(pk=prospect.pk)
        self.assertEqual({key: getattr(saved, key) for key in before}, before)
        self.assertEqual(saved.lead_source, "")
        self.assertIsNone(saved.first_contact_date)
        self.assertFalse(saved.is_test)
        self.assertEqual(apps.get_model("outreach", "Outreach").objects.get(pk=outreach.pk).response, "Client reply")
        self.assertEqual(apps.get_model("outreach", "Escalation").objects.count(), 0)
        self.assertEqual(apps.get_model("outreach", "Opportunity").objects.count(), 0)

    @staticmethod
    def restore_latest_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
