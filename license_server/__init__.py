"""Local-admin licensing service. This package and its keys are never shipped to clients."""

from .service import LicenseError, LicenseService

__all__ = ["LicenseError", "LicenseService"]
