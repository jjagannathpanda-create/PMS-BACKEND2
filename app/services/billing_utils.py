from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP


def round_money(value: Decimal) -> Decimal:
    """Round monetary amounts to 2 decimal places using standard half-up rounding."""
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def local_date_range(start_date: date, end_date: date) -> tuple[datetime, datetime]:
    """Return timezone-aware [start, end_exclusive) bounds for local calendar dates."""
    local_tz = datetime.now().astimezone().tzinfo
    start_dt = datetime.combine(start_date, time.min, tzinfo=local_tz)
    end_exclusive_dt = datetime.combine(
        end_date + timedelta(days=1), time.min, tzinfo=local_tz
    )
    return start_dt, end_exclusive_dt
