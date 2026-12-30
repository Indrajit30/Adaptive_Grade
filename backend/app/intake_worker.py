"""Local extraction worker. PostgreSQL holds the queue and fences stale workers."""

import argparse
import logging
from threading import Event

from backend.app.config import get_settings
from backend.app.db import get_engine
from backend.app.services.intake import process_one

logger = logging.getLogger(__name__)


def run(engine, settings, stop: Event):
    while not stop.is_set():
        try:
            progressed = process_one(engine, settings)
        except Exception:
            # Parser/source errors are recorded per job. Infrastructure failures recover by lease.
            # Do not log exception bodies, SQL parameters, filenames or extracted student text.
            logger.error("PDF intake worker could not complete a queue operation")
            progressed = False
        if not progressed:
            stop.wait(settings.intake_poll_seconds)


def main():
    parser = argparse.ArgumentParser(description="Run local PDF extraction queue (no model calls)")
    parser.add_argument("--once", action="store_true", help="Process at most one eligible PDF")
    args = parser.parse_args()
    settings = get_settings()
    if args.once:
        process_one(get_engine(), settings)
    else:
        run(get_engine(), settings, Event())


if __name__ == "__main__":
    main()
