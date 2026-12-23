from datetime import timedelta

from django.db import migrations
from django.db.models import F
from django.db.models.functions import Trim
from django.utils import timezone


def schedule_follow_ups(apps, schema_editor):
    lead = apps.get_model("outreach", "Escalation")
    now = timezone.now()
    due = timezone.localdate(now) + timedelta(days=7)
    updated = (
        lead.objects.using(schema_editor.connection.alias)
        .alias(action=Trim("next_action"))
        .filter(
            approval_status="approved",
            status__in=["new", "following_up", "discovery_scheduled", "discovery_completed"],
            action="",
            next_action_date__isnull=True,
        )
        .update(
            next_action="Follow up with prospect",
            next_action_date=due,
            next_action_owner_id=None,  # Use the assigned Account Executive.
            version=F("version") + 1,
            updated_at=now,
        )
    )
    print(f"Scheduled {updated} open lead follow-ups due {due.isoformat()}.")


class Migration(migrations.Migration):
    dependencies = [("outreach", "0018_account_executive_label")]
    # A rollback must never clear a follow-up that a user may now be relying on.
    operations = [migrations.RunPython(schedule_follow_ups, migrations.RunPython.noop)]
