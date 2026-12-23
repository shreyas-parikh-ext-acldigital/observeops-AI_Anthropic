import pytest

from app.config import Settings
from app.observability import configure_telemetry


def test_enabled_telemetry_requires_explicit_otlp_endpoint():
    settings = Settings(_env_file=None, otel_enabled=True)

    with pytest.raises(RuntimeError, match="OTEL_EXPORTER_OTLP_ENDPOINT"):
        configure_telemetry(settings)
