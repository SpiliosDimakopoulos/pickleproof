"""An object that gets more than its class says from a function."""

import threading


class Job:
    def __init__(self, ident: str):
        self.ident = ident


class OfJob(Exception):
    def __init__(self, job: Job):
        super().__init__("x")
        self.job = job


def submit(job: Job):
    job.thread = threading.Thread(target=print)
    raise OfJob(job)
