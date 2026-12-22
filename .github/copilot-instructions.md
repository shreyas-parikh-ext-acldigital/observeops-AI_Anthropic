# Copilot instructions

## Project shape
- This is a Python application with a FastAPI backend in `app/` and a Streamlit UI in `ui/`.
- The UI communicates with the backend over HTTP; keep service credentials in the backend, not in UI code.
- Integrations are read-only. Preserve that boundary: use GET requests and only explicitly allow-listed POST requests that perform reads.
- LLM routing and evidence validation are safety-critical. Preserve deterministic fallbacks, routing eligibility rules, redaction, and evidence checks.
- Treat Copilot and other premium-request providers as paid; do not bypass the `LLM_ALLOW_PAID`/`LLM_MODE` opt-in. Keep Copilot SDK tools disabled for inference-only calls.

## Changes
- Keep changes focused and follow existing patterns. Reuse shared helpers and types such as `Integration`, `ToolSpec`, `IntegrationError`, and `ReadOnlyHTTP`.
- Add or update environment settings in `app/config.py` and document their names in `.env.example`. Never commit `.env` values, credentials, or tokens.
- Do not add credentials or direct service access to the Streamlit UI.
- Avoid changing generated or local runtime data under `data/` unless the task specifically requires it.
- Add focused pytest coverage for new behavior, including relevant failure cases. Tests should use mocks and must not require live credentials or network access.

## Validation
- Run the smallest relevant test selection with `pytest`.
- For broad changes, run the full suite with `pytest`.
- Follow the Windows PowerShell commands and setup documented in `README.md`.
