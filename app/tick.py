"""One tick: collect new mail, fire due timers, then let the worker run.

Cloud Scheduler calls this every minute. Between ticks nothing runs and
nothing is billed.
"""

from __future__ import annotations

import logging

from . import inbox, timers, worker
from .deps import Deps

log = logging.getLogger(__name__)


def tick(deps: Deps) -> dict:
    now = deps.clock()
    summary: dict = {"mail": 0, "timers": 0, "runs": []}
    try:
        summary["mail"] = inbox.ingest_mail(deps.store, deps.mailer, deps.settings, now)
    except Exception:
        log.exception("mail intake failed")
        summary["mail_error"] = True
    summary["timers"] = timers.fire_due(deps.store, deps.settings.timezone, now)
    summary["runs"] = [
        {k: r.get(k) for k in ("id", "outcome", "emails_sent", "error")} for r in worker.run_once(deps, now)
    ]
    return summary
