from __future__ import annotations

import atexit

_provider = None


def configure_telemetry(settings):
    global _provider
    if not settings.otel_enabled:
        return None
    if not settings.otel_otlp_endpoint:
        raise RuntimeError("OTEL_ENABLED requires OTEL_EXPORTER_OTLP_ENDPOINT")
    if _provider is None:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        _provider = TracerProvider(resource=Resource.create({"service.name": settings.otel_service_name}))
        _provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel_otlp_endpoint)))
        trace.set_tracer_provider(_provider)
        atexit.register(_provider.shutdown)
    return _provider


def instrument_fastapi(app, settings):
    provider = configure_telemetry(settings)
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)
