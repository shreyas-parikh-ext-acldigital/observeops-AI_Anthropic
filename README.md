# ObserveOps AI

Read-only, evidence-driven NOC/DevOps investigation platform. FastAPI backend + Streamlit UI.
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
Integrations: Datadog, AWS, Azure, Jira, Confluence, Grafana, Twilio, MongoDB, Kubernetes. LLMs: Ollama, Gemini, optional paid OpenAI-compatible.
=======
Integrations: Datadog, AWS, Azure, Jira, Confluence, Grafana, Twilio, MongoDB, Kubernetes. LLMs: Ollama, Gemini, GitHub Copilot SDK, optional paid OpenAI-compatible.
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
Integrations: Datadog, AWS, Azure, Jira, Confluence, Grafana, Twilio, MongoDB, Kubernetes. LLMs: Ollama, Gemini, optional paid OpenAI-compatible.
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
Integrations: Datadog, AWS, Azure, Jira, Confluence, Grafana, Twilio, MongoDB, Kubernetes. LLMs: Ollama, Gemini, GitHub Copilot SDK, optional paid OpenAI-compatible.
=======
Integrations: Datadog, AWS, Azure, Jira, Confluence, Grafana, Twilio, MongoDB, Kubernetes. LLMs: Ollama, Gemini, optional paid OpenAI-compatible.
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df

## Run (Windows PowerShell)
```powershell
cd observeops
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1               # if blocked: Set-ExecutionPolicy -Scope Process Bypass
pip install -r requirements.txt
Copy-Item .env.example .env ; notepad .env  # fill ONLY what you have; unset integration = disabled

# local models (optional; skip for LLM_MODE=builtin)
ollama pull qwen2.5:3b ; ollama pull qwen2.5:7b ; ollama pull llama3.1:8b ; ollama pull nomic-embed-text

# terminal 1 - API
uvicorn app.main:app_factory --factory --port 8000
# terminal 2 - UI (use a key from OBSERVEOPS_API_KEYS)
$env:OBSERVEOPS_API_URL = "http://localhost:8000" ; $env:OBSERVEOPS_API_KEY = "ObserveOpsTest"
streamlit run ui\streamlit_app.py

# tests (no network or credentials needed)
pip install -r requirements-dev.txt ; pytest
python scripts\bench.py                     # measures ObserveOps's own overhead with mocked integrations

# try a different mode for one session ($env: values override .env)
$env:LLM_MODE = "local" ; uvicorn app.main:app_factory --factory --port 8000
# switch embeddings (creates/backfills a separate vector collection; nothing is overwritten)
$env:EMBED_PROVIDER = "ollama"
# load history (admin key)
Invoke-RestMethod -Method Post http://localhost:8000/rag/sync -Headers @{"X-API-Key"="change-me-long-random-string"} -ContentType "application/json" -Body '{"sources":["jira","confluence"],"limit":50}'
python scripts\ingest.py --kind rca .\past_rcas
```

## LLM_MODE
| Mode | May use | Notes |
|---|---|---|
| `builtin` | nothing generative | Deterministic planner, fast path, correlation, rule-based RCA. No model endpoint is contacted. |
| `local` | Ollama only | |
| `free` | Ollama + free-tier cloud | Gemini counts as free only when `GEMINI_TIER=free`. Never paid. |
| `hybrid` (default) | Ollama + free cloud; paid only if `LLM_ALLOW_PAID=true` | Light tasks → local; heavy reasoning → free cloud; paid is always last. |
| `auto` | all eligible, ranked per task | Score = capability fit, success rate, latency, cost, quality-failure history. Paid still needs `LLM_ALLOW_PAID=true`. |
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
| `paid` | `PAID_LLM_*` models only | Choosing this mode is the explicit permission to spend. |

Eligibility is a hard filter applied before scoring. **Tasks** (`app/llm/routing.py`): lookup (never an LLM), classify, summarize, follow-up, RAG synthesis, agent tool-calls, investigate, RCA, judge. Each has a minimum capability and a "cheap-first" or "strongest-first" preference. Capability is a documented heuristic (parameter count for local models, tier names for cloud), not a benchmark; override by editing `estimate_capability`.

<<<<<<< HEAD
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
| `paid` | Paid-tier Gemini, GitHub Copilot, and `PAID_LLM_*` models | Choosing this mode is the explicit permission to use paid or premium-request models. |

Eligibility is a hard filter applied before scoring. **Tasks** (`app/llm/routing.py`): lookup (never an LLM), classify, summarize, follow-up, RAG synthesis, agent tool-calls, investigate, RCA, judge. Each has a minimum capability and a "cheap-first" or "strongest-first" preference. Capability is a documented heuristic (parameter count for local models, tier names for cloud), not a benchmark; override by editing `estimate_capability`.

GitHub Copilot is available through the official Copilot SDK. Set `COPILOT_GITHUB_TOKEN` to a GitHub OAuth access token and configure `COPILOT_MODELS` in `.env`; GitHub personal access tokens (classic or fine-grained) are rejected by the Copilot model endpoint. Copilot is treated as a paid provider, so hybrid/auto require `LLM_ALLOW_PAID=true` to use it. The SDK stores its runtime data under `OBSERVEOPS_DATA_DIR/copilot` (or `./data/copilot` when unset). See the [Copilot SDK authentication guide](https://github.com/microsoft/copilot-sdk/blob/main/docs/auth/authenticate.md).

The **Integrations** tab shows a compact status table and provides a service-specific setup form. Admin API keys can test entered values without saving, or save them to the backend `.env` and apply the new settings immediately. Secret fields are write-only in the UI; leaving them blank keeps the saved value. Protect the backend `.env` file as it contains credentials.

<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
=======
| `paid` | `PAID_LLM_*` models only | Choosing this mode is the explicit permission to spend. |

Eligibility is a hard filter applied before scoring. **Tasks** (`app/llm/routing.py`): lookup (never an LLM), classify, summarize, follow-up, RAG synthesis, agent tool-calls, investigate, RCA, judge. Each has a minimum capability and a "cheap-first" or "strongest-first" preference. Capability is a documented heuristic (parameter count for local models, tier names for cloud), not a benchmark; override by editing `estimate_capability`.

>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
## Fallback engine
Errors are classified, not just counted: **auth** (never retried with unchanged credentials; provider blocked until reset), **quota** (never retried; model/provider cooled down for `quota_cooldown`), **rate limit** (waits `Retry-After`/`retryDelay`, bounded), **timeout/5xx** (bounded exponential backoff, then provider circuit breaker after 3 failures), **model unavailable** (demoted), **context exceeded** (next model with a larger window, or the evidence is compressed and retried), **invalid JSON** and **failed validation** (handled by the quality loop below). If nothing works you get the deterministic result plus the routing events — never an empty error.

## Quality loop (investigations and RCA)
`app/quality.py` runs deterministic checks: schema, evidence IDs exist, every statement cited, timestamps consistent, claimed service relationships exist, no over-confident wording, hypotheses only with cross-source evidence, limitations disclosed, required integrations queried. On a blocking failure the agent (1) names the failed criteria, (2) re-queries transient-failed integrations once, (3) retries with a corrected prompt, (4) switches model after the same failure twice, (5) revalidates. If it still fails you get a partial result with only validated statements. An optional judge model (`LLM_QUALITY_JUDGE`) can only *withdraw* hypotheses and is skipped if no different model exists.

## RCA conclusion levels (computed from evidence, never chosen by a model)
`UNKNOWN` (no cross-source correlation / no evidence-backed hypothesis → "Root cause not confirmed with available evidence.") · `POSSIBLE` · `STRONGLY_SUPPORTED` (≥2 independent sources tied together by shared IDs, timing, or dependency order; quality passed; no conflicts) · `CONFIRMED` (strongly supported **and** a person stated the root cause in a Jira comment of this incident). 14-section report as Markdown and standalone HTML (`GET /investigations/{id}/report.html`).

## Retrieval
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
FTS5/BM25 + Qdrant vectors → RRF → document-level access filter → optional metadata filters → deterministic reranker. One Qdrant collection per embedding fingerprint (`provider:model@version:dim`), tracked per document, so switching `EMBED_PROVIDER` backfills a new collection and never mixes vectors. Unchanged documents are not re-embedded. `POST /rag/sync` (admin) incrementally pulls resolved Jira incidents + comments and Confluence runbooks/RCAs.
=======
FTS5/BM25 + Qdrant vectors → RRF → document-level access filter → optional metadata filters → deterministic reranker. One Qdrant collection per embedding fingerprint (`provider:model@version:dim`), tracked per document, so switching `EMBED_PROVIDER` backfills a new collection and never mixes vectors. Unchanged documents are not re-embedded. FastEmbed downloads its model from Hugging Face on first use; if outbound access is blocked, use a cached model or switch to Ollama. `POST /rag/sync` (admin) incrementally pulls resolved Jira incidents + comments and Confluence runbooks/RCAs.
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
FTS5/BM25 + Qdrant vectors → RRF → document-level access filter → optional metadata filters → deterministic reranker. One Qdrant collection per embedding fingerprint (`provider:model@version:dim`), tracked per document, so switching `EMBED_PROVIDER` backfills a new collection and never mixes vectors. Unchanged documents are not re-embedded. `POST /rag/sync` (admin) incrementally pulls resolved Jira incidents + comments and Confluence runbooks/RCAs.
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
FTS5/BM25 + Qdrant vectors → RRF → document-level access filter → optional metadata filters → deterministic reranker. One Qdrant collection per embedding fingerprint (`provider:model@version:dim`), tracked per document, so switching `EMBED_PROVIDER` backfills a new collection and never mixes vectors. Unchanged documents are not re-embedded. FastEmbed downloads its model from Hugging Face on first use; if outbound access is blocked, use a cached model or switch to Ollama. `POST /rag/sync` (admin) incrementally pulls resolved Jira incidents + comments and Confluence runbooks/RCAs.
=======
FTS5/BM25 + Qdrant vectors → RRF → document-level access filter → optional metadata filters → deterministic reranker. One Qdrant collection per embedding fingerprint (`provider:model@version:dim`), tracked per document, so switching `EMBED_PROVIDER` backfills a new collection and never mixes vectors. Unchanged documents are not re-embedded. `POST /rag/sync` (admin) incrementally pulls resolved Jira incidents + comments and Confluence runbooks/RCAs.
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
Document-level permissions = integration ACL + scope ACL (`project:KEY`, `space:KEY`) + private conversation memory. They are applied to what the *platform* indexed; they are **not** a copy of Jira/Confluence per-issue/page security. Index only what your API-key groups may see.

## Acceptance tests → automated tests
| # | Scenario | Test |
|---|---|---|
| 1 | builtin works without LLM | `test_routing::test_builtin_never_calls_any_model`, `test_agent2::test_builtin_mode_end_to_end_without_any_generative_call` |
| 2 | local = Ollama only | `test_routing::test_local_mode_only_ollama` |
| 3 | free never pays | `test_routing::test_free_mode_never_pays` |
| 4 | hybrid is task-aware | `test_routing::test_hybrid_is_task_aware_and_paid_needs_permission` |
| 5 | Ollama down | `test_routing::test_ollama_down_falls_back_to_free_cloud_then_reports` |
| 6 | Gemini quota exhausted | `test_routing::test_quota_exhaustion_is_remembered_not_hammered` |
| 7 | switch embed provider | `test_embed_rag2::test_switching_embed_provider_never_mixes_vectors` |
| 8 | complex RCA | `test_agent2::test_complex_rca_end_to_end_is_evidence_backed` |
| 9 | insufficient evidence | `test_agent2::test_insufficient_evidence_reports_unknown` |
| 10 | simple question, no RCA | `test_agent2::test_simple_question_launches_no_investigation_machinery` |
| 11 | all providers down | `test_agent2::test_all_providers_down_everything_deterministic_still_works` |

## Security
Read-only everywhere (GET + allow-listed read POSTs; Mongo filter validation; AWS/Azure/K8s read APIs only). Per-key integration permissions; investigations visible only to their owner (and admins). Audit log masks secrets. Cloud prompts are redacted (secrets, emails, IPs, phones) and can be blocked per source or entirely (`LLM_CLOUD_DATA_POLICY`, `LLM_CLOUD_BLOCKED_SOURCES`). HTML reports escape all untrusted text and are served with a restrictive CSP.

## Known limitations
See the final notes in the delivery summary: unverified live APIs, per-request mode override not implemented, model statistics are in-memory (reset on restart), reranker is deterministic (no cross-encoder).
