"""Typed exceptions. Every message says what happened and what to do."""

from __future__ import annotations


class SeedError(Exception):
    """Root of every error the core raises on purpose."""


class ConfigError(SeedError):
    """core/config.json or state/options.json holds a missing or bad value."""


class OptionError(ConfigError):
    """An owner option is unknown or outside its allowed range."""


class SandboxError(SeedError):
    """The sandbox could not be prepared or could not run a process."""


class SetupError(SeedError):
    """Setup was not done for this location, or the membrane is not proven."""


class SnapshotError(SeedError):
    """A git operation on the body repository failed."""


class ModelRequestError(SeedError):
    """The model endpoint rejected a request in a way that retrying cannot fix."""


class ShutdownRequested(SeedError):
    """The owner asked the runner to shut down while it was waiting."""


class InstanceError(SeedError):
    """Another runner already owns this project folder."""


class ToolRefused(SeedError):
    """A tool call was refused. The message is shown to the organism."""
