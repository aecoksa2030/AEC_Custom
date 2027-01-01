"""Rules for self-service punches deferred for HR allocation, in site-local time."""
from datetime import timedelta


def paired_hours(rows, day):
    if not rows or len(rows) % 2:
        raise ValueError("Complete each check-in with a check-out before posting.")
    elapsed = timedelta()
    previous = None
    for i in range(0, len(rows), 2):
        start, end = rows[i:i+2]
        if start.log_type != "IN" or end.log_type != "OUT":
            raise ValueError("The workday contains an invalid IN/OUT sequence.")
        if (start.time.date() != day or end.time <= start.time or
                (previous and start.time <= previous) or end.time - start.time > timedelta(days=1)):
            raise ValueError("Review the dates and times of the check-in pairs.")
        elapsed += end.time - start.time
        previous = end.time
    if elapsed > timedelta(days=1):
        raise ValueError("Review workdays longer than 24 hours with HR.")
    return round(elapsed.total_seconds() / 3600, 6)
