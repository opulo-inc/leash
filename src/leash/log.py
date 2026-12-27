import logging


def logToPython(level, message):
    """Where messages go when nobody passes a log function: Python's logging, under "leash"."""
    logging.getLogger("leash").log(getattr(logging, level.upper()), message)
