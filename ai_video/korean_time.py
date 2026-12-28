"""Korea Standard Time for generation records."""
from datetime import UTC, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))


def now_kst():
    return datetime.now(KST)


def parse_as_kst(value):
    """Read ISO timestamps, treating legacy offset-free records as UTC."""
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(KST)
