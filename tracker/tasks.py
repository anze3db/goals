from potatoq import shared_task

from tracker.digest import send_digest
from tracker.models import Source
from tracker.sync import sync_source
from users.models import User


@shared_task
def sync_source_task(source_id: int) -> int:
    source = Source.objects.filter(pk=source_id, enabled=True).first()
    if source is None:
        return 0
    return sync_source(source)


@shared_task
def sync_all_sources() -> int:
    """Runs daily (POTATOQ beat_schedule) and fans out one task per source."""
    source_ids = [source.pk for source in Source.objects.filter(enabled=True) if source.provider.pulls]
    for source_id in source_ids:
        sync_source_task.delay(source_id)
    return len(source_ids)


@shared_task
def send_weekly_email_task(user_id: int) -> bool:
    user = User.objects.filter(pk=user_id, weekly_email=True, is_active=True).first()
    if user is None:
        return False
    return send_digest(user)


@shared_task
def send_weekly_emails() -> int:
    """Runs on Monday mornings (POTATOQ beat_schedule) and fans out one email per subscribed user."""
    user_ids = list(User.objects.filter(weekly_email=True, is_active=True).exclude(email="").values_list("pk", flat=True))
    for user_id in user_ids:
        send_weekly_email_task.delay(user_id)
    return len(user_ids)
