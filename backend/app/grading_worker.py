"""Run the durable offline grading queue; no provider tasks are supported."""

import argparse
import logging
from threading import Event

from backend.app.config import get_settings
from backend.app.db import get_engine
from backend.app.services.grading_queue import process_one

logger = logging.getLogger(__name__)


def run(engine, settings, stop: Event):
    while not stop.is_set():
        try:
            progressed = process_one(engine, settings)
        except Exception:
            logger.error("Offline grading worker could not complete a queue operation")
            progressed = False
        if not progressed:
            stop.wait(settings.grading_poll_seconds)


def main():
    parser = argparse.ArgumentParser(description="Process local offline grading jobs")
    parser.add_argument("--once", action="store_true", help="Process at most one eligible paper")
    args = parser.parse_args()
    settings = get_settings()
    if args.once:
        process_one(get_engine(), settings)
    else:
        run(get_engine(), settings, Event())


if __name__ == "__main__":
    main()
