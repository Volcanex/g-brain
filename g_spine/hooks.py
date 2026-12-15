"""What happens to an alert after it reaches the phone.

alerts.send() calls on_alert() once for every alert it delivers (not for ones the
cooldown suppressed, not in dry-run). It is the one seam for turning alerts into
tickets or G-Command items: fill it in here, keep it fast, and let it raise freely;
send() catches and logs anything it throws, so the page itself never depends on it.

Callers that own their own repetition (g-cron check, which pages once, reminds daily
and pages on recovery) pass no dedup_key; source is then the stable identity
("<host> <job id>" for jobs, "<host> unreachable" for hosts).
"""


def on_alert(level, source, msg, dedup_key=None, click=None):
    return None
