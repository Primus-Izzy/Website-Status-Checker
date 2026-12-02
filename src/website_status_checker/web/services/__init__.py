"""Service layer for the web GUI: one shared instance of each service per process."""

from functools import lru_cache

from .file_handler import FileHandler
from .job_manager import JobManager
from .processor import ProcessorService

__all__ = ["FileHandler", "JobManager", "ProcessorService", "get_services"]


class Services:
    def __init__(self) -> None:
        self.jobs = JobManager()
        self.files = FileHandler()
        self.processor = ProcessorService(self.jobs, self.files)


@lru_cache(maxsize=1)
def get_services() -> Services:
    """
    The single set of services shared by every router.

    (Each router used to create its own JobManager, so a job uploaded through
    one router could not be found by the next.)
    """
    return Services()
