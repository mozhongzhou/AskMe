import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "enforce_panel_mode: use the real panel-mode lease check in this test",
    )


@pytest.fixture(autouse=True)
def _legacy_tests_bypass_panel_mode(request, monkeypatch):
    """Existing feature tests exercise panel writes without a Hermes session.

    Production always requires a live `/askme` panel-mode lease. Tests that cover
    that gate explicitly mark themselves `enforce_panel_mode`.
    """
    if request.node.get_closest_marker("enforce_panel_mode"):
        return
    from askme.application.panel_mode_service import PanelModeRegistry

    monkeypatch.setattr(PanelModeRegistry, "is_active", lambda self: True)


# Legacy fixtures predate mandatory 2–5 recommended options; strict path has its own tests.
import os as _os
_os.environ.setdefault("ASKME_RELAX_OPTIONS_VALIDATION", "1")
