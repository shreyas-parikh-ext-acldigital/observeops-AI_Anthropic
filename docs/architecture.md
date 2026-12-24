# ObserveOps architecture and compatibility

This is a source-based inventory of the two existing ObserveOps repositories:

- `observeops-AI_Anthropic` (the current workspace)
- `ObserveOps_Claude` (the sibling repository)

It describes implemented behavior, not a claim that the two applications or their external integrations are interchangeable. `POST /api/v1/chat` and `GET /api/v1/integrations` are additive compatibility surfaces; the existing APIs and implementations remain in place.

## Component inventory

| Component | `observeops-AI_Anthropic`: responsibility and dependencies | `ObserveOps_Claude`: responsibility and dependencies | Reusable functionality | Gap, recommendation, and compatibility impact |
|---|---|---|---|---|
| Streamlit UI and entry point | `ui/streamlit_app.py` calls the API; `app/main.py` exposes `app_factory`; `README.md` documents separate API/UI processes. | `frontend/app.py` calls the API; `run.py` starts both processes. | Existing chat, evidence, health, settings, and report screens. | Preserve both UIs. API path, authentication, and chat request/response semantics differ. |
| FastAPI contract | `app/main.py`: `/chat`, `/investigate`, investigation polling/reports, health, routing, RAG, and metrics; Pydantic request validation and API-key authentication. | `backend/main.py`: `/api/chat`, integration and model settings, and RAG. Chat is synchronous and has no equivalent API-key dependency. | New `/api/v1/chat` request and response envelope and `/api/v1/integrations` descriptor envelope. | The versioned endpoints are additive, not a replacement for legacy routes. Their common fields do not equal identical authentication or execution semantics. |
| Intent router | `app/nlp/entities.py`, `app/nlp/intent.py`, `app/nlp/timeparse.py`: rule-based intent, entity, ticket, service, and time extraction. | `backend/agent/commands.py`, `backend/agent/alerts.py`, and `backend/llm/router.py`: command, alert, and task route selection. | Deterministic lookup and alert classification. | Intent vocabularies and defaults are not yet a shared contract. Preserve deterministic paths and avoid extra model calls for lookups. |
| Investigation orchestration | `app/agent.py`, `app/nlp/planner.py`: deterministic plans, async connector execution, follow-ups, correlation, validation, and report generation. | `backend/agent/graph.py`, `backend/agent/playbooks.py`: LangGraph classify/retrieve/reason workflow, tool-calling agent, and RCA evidence collection. | Existing tool-selection and incident workflows; the new API wrapper adapts the response without replacing either. | Do not assume synchronous graph calls provide current-repository background progress, ownership, or durable job semantics. |
| Tool and connector registry | `app/integrations/base.py`, `app/integrations/registry.py`: async `Integration` and `ToolSpec`, principal-based permissions, timeouts, caching, and audit logging. | `backend/integrations/base.py`, `backend/integrations/registry.py`, `backend/integrations/connectors.py`: synchronous connector instances and callable tools. | Both now describe actual registered operations through an integration capability response. | Descriptor shapes align, but parameter values are descriptions in one repository and Python annotations in the other. Treat this as discovery metadata, not a generated executable schema. |
| Connectors | `app/integrations/{aws,azure,confluence,datadog,grafana,jira,kubernetes,mongodb,twilio}.py`; HTTP helpers in `app/integrations/http.py`. Read-only `Integration.call` validates operation arguments. | `backend/integrations/connectors.py` includes AWS, Datadog, Grafana, Jira, Confluence, Twilio, MongoDB, Status.io, Azure Pipelines, and TestRail. `backend/integrations/outlook.py` implements a separate Outlook flow. | Existing per-service collectors and authentication methods. | The same service name does not imply the same operations. Azure Monitor and Azure Pipelines are distinct; Kubernetes is only implemented in the current workspace; Outlook is a companion UI flow, not a registry connector. |
| Evidence collection and provenance | `app/models.py`, connector-specific `Evidence` creation, and `app/integrations/registry.py`. Evidence records include source, event/collection times, IDs, resource/service, URL, raw reference, query parameters, and collection status. | Graph/playbook tools return source strings and structured connector data; `backend/llm/evidence.py` sanitizes model inputs and validates RCA quotations. | Source URLs, tool names, and the companion's exact-quote validation approach. | Companion does not yet emit the same normalized evidence record or per-record collection provenance. Do not infer evidence count or timestamps where none are returned. |
| Normalization and correlation | `app/correlation.py`: evidence IDs, time clusters, shared IDs, repeated patterns, dependency ordering, conflicts. Temporal correlation is explicitly not causation. | Correlation is handled by alert workflows and model prompts; no equivalent shared deterministic evidence correlation module was found. | Alert time windows and service/tool observations. | Align normalized evidence before attempting to unify correlation results; keep current conclusion gates deterministic. |
| Hybrid RAG | `app/rag/{hybrid,store,vectors,sync}.py`: SQLite FTS5, Qdrant, RRF, reranking, ACL/scope filtering, embedding fallback, Jira/Confluence sync. | `backend/rag/store.py`: Qdrant vector retrieval plus keyword and exact-identifier search; FastEmbed, Ollama, and Gemini embedding options. | Keyword, semantic, and operational-document retrieval. | Store, metadata, embedding, and access-filter contracts differ. Preserve current ACL enforcement; historical material is context, not live evidence. |
| LLM router | `app/llm/{router,routing,prompts}.py`: Gemini, Ollama, Copilot SDK, and generic OpenAI-compatible paid endpoint; task ranking, health, fallback, retries, and paid opt-in. | `backend/llm/router.py`, `backend/llm/copilot.py`: Gemini, Groq, OpenRouter, Ollama, LM Studio, OpenAI, Anthropic, Azure OpenAI, and Copilot. | Deterministic fallback, model health, configurable provider selection, and cloud-data redaction. | Provider names, `paid` mode behavior, fallback rules, and usage reporting differ. Preserve each repository's current billing and data-policy settings while adding any mappings. |
| RCA and quality | `app/rca.py`, `app/quality.py`: deterministic conclusion classification, citations, quality checks, evidence gaps, and 14-section reports. | `backend/llm/evidence.py`, `backend/agent/graph.py`: exact source quotation validation, model review, incident-specific playbooks, and unverified fallback. | Evidence-grounded reasoning, explicit gaps, and non-assertion of unsupported causes. | Reports and confidence policies differ. Do not equate model review or timestamp overlap with confirmation. |
| Response and exports | `app/render.py`, `app/rca.py`, and report endpoints provide tables, Markdown, HTML, and JSON record storage. | `frontend/app.py` displays chat and RCA; `backend/llm/evidence.py` renders an RCA response. | Existing HTML/Markdown report rendering and source links. | Companion response is not the same 14-section HTML report. Keep formats additive until mapped and tested. |
| MCP | No MCP server or dependency was found in this repository. | `mcp_server.py` registers connector callables and health with the MCP Python SDK. It includes Jira comment and Confluence publish operations. | Companion tool-discovery approach and connector registry reuse. | MCP is not currently shared with the current registry. The companion registry marks write operations as requiring approval in capability metadata, but this metadata is not itself an approval enforcement mechanism. |
| Persistence and jobs | `app/investigations.py`, `app/worker.py`: in-memory and local report records, optional PostgreSQL persistence and ARQ/Redis background jobs. | Local settings and Qdrant-backed retrieval; chat is synchronous. | Existing data and report stores. | Do not present the companion's synchronous chat as a durable job or share local data stores without an explicit storage migration. |
| Configuration and security | `app/config.py`, `app/security.py`: Pydantic Settings, API-key principals, integration permissions, secret masking, cloud redaction, and audit log. | `backend/config.py`: environment and local JSON settings; local launcher; separate Outlook delegated flow. | Environment-based credentials and per-provider settings. | Current `/api/v1` endpoints retain API-key authentication; companion endpoints retain existing local-backend access behavior. Shared deployment requires an explicit authentication boundary. |
| Observability and tests | `app/observability.py`, `app/metrics.py`; pytest coverage under `tests/`. | Logging in `backend/agent/graph.py`; tests under `tests/`. | Mocked tests for APIs, routing, tools, RAG, and failures. | Current README and affected tests previously contained merge markers; they are resolved. Companion tests require a runnable dependency environment and show pre-existing failures on the tested Python 3.14 environment. |

## Additive API contract

Both backends expose:

- `POST /api/v1/chat` with `{"query": "<non-empty text>"}`.
- `GET /api/v1/integrations` with `{"integrations": [...]}`.

The versioned chat response contains `answer`, `mode`, `intent`, `investigation_id`, `evidence_count`, `sources`, `provider`, `model`, and `tools_used`. Unavailable values are `null`; sources use `name`, `url`, and `details`. The companion does not currently produce the same mode, investigation ID, normalized evidence count, or structured evidence as the current workspace, so those response fields are explicitly `null`.

Integration descriptors contain `name`, `configured`, `authentication`, and `operations`. Operation descriptors contain `name`, `description`, `parameters`, `read_only`, and `requires_approval`. Only registered operations are listed. Companion Jira comment and Confluence publish tools are identified as writes requiring approval; the descriptor does not yet implement an approval workflow.

Existing routes are unchanged: current `/chat` and `/investigate` remain authenticated and retain their async job capabilities; companion `/api/chat` and its settings routes retain their current payloads. The versioned endpoints are not a replacement for legacy clients.

## Standardized target architecture

```mermaid
flowchart TD
  UI[Existing Streamlit UIs] --> API[Versioned FastAPI contract and legacy adapters]
  API --> IR[Smart intent router]
  IR --> FAST[Deterministic fast answer]
  IR --> ORCH[Existing agent or graph orchestrator]
  ORCH --> REG[Shared connector registry adapter]
  MCP[MCP server] --> REG
  REG --> COL[Existing service connectors]
  COL --> EVID[Normalized evidence and provenance]
  EVID --> COR[Deterministic correlation]
  EVID --> RAG[Hybrid RAG - historical context]
  COR --> RCA[Grounded RCA and quality checks]
  RAG --> RCA
  RCA --> LLM[Policy-gated multi-provider LLM router]
  FAST --> OUT[Response formatter, reports, exports]
  RCA --> OUT
  LLM --> OUT
  SEC[Configuration, auth, redaction, audit, observability] -. policy .-> API
  SEC -. policy .-> REG
  SEC -. policy .-> LLM
```

This is a target boundary, not a claim that the two codebases already share an in-process registry, evidence store, provider router, MCP server, or report engine.

## Prioritized implementation plan

1. **Establish a clean test baseline:** resolve merge markers, run full suites in declared Python environments, and document supported runtimes.
2. **Stabilize contracts:** add contract tests and versioned schemas for chat, integration discovery, health, evidence, and reports while preserving legacy routes.
3. **Adapt connectors and MCP:** wrap existing connector APIs, enforce per-tool permissions, make write approval enforceable, and expose only registered capabilities.
4. **Align evidence and investigation modes:** normalize provenance, keep fast paths deterministic, and map investigation/deep-RCA responses without replacing either orchestrator.
5. **Align provider policy and UI visibility:** map provider/mode semantics, report active routing and usage accurately, and retain explicit paid opt-in and cloud-data policy.
6. **Validate both repositories independently:** mocked unit/API tests first; live integrations only with separately authorized credentials and an explicit live-test request.

## Validation and limitations

- Current-workspace interpreter observed during discovery: Python 3.14.2. The two READMEs previously recommended Python 3.12 or Python 3.10–3.12; neither repository declares Python 3.14 support.
- Current workspace: full `pytest -q` passed (122 tests).
- Companion repository: the versioned-contract test passed (1 passed, 36 deselected) under Python 3.14.2. A broader chat-test run produced 35 passes and two failures (a Streamlit AppTest timeout and AWS profile expectation); the pre-change baseline for those failures was not established.
- No live integrations were tested.
- The repositories are separate Git projects with different dependency sets, settings stores, and legacy clients. These adapters do not migrate data, merge authentication systems, or prove live service compatibility.
