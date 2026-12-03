"""Local web UI (T12). Entry point: ``python -m ios_sync.web`` (127.0.0.1 only)."""

from ios_sync.web.app import assert_loopback, create_app, reconcile_hook

__all__ = ["assert_loopback", "create_app", "reconcile_hook"]
