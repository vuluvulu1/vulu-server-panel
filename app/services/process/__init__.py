from .base import ProcessBackend, ProcessError
from .subprocess_backend import SubprocessBackend

process_manager: ProcessBackend = SubprocessBackend()

__all__ = ["process_manager", "ProcessError", "ProcessBackend"]
