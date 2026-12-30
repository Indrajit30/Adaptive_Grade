"""Local recognition worker; durable jobs already contain the instructor's paid-use consent."""

import logging

from backend.app.services.automatic_exams import process_one as process_exam
from backend.app.services.automatic_recognition import process_one
from backend.app.services.visual_regrading import process_one as process_visual


def run(engine, settings, stop):
    while not stop.is_set():
        try:
            progressed = process_one(engine, settings)
            progressed = process_exam(engine, settings) or progressed
            progressed = process_visual(engine, settings) or progressed
        except Exception:
            logging.getLogger(__name__).error("Recognition queue operation could not complete")
            progressed = False
        if not progressed:
            stop.wait(1)
