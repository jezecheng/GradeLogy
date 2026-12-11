"""Public validation errors shared by system-bank import services."""


class PackageError(ValueError):
    """Package format or business error safe to show to the importer."""


class PackageSafetyError(PackageError):
    """Container/security error that must reject a package before any writes."""

    code = "unsafe_package"


class EditConflict(ValueError):
    """The caller's edit version is stale or conflicts with an active workflow."""
