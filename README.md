<p id="vouch" align="center">
  <a href="#vouch">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="assets/readme/hero-dark.svg" />
      <img src="assets/readme/hero-light.svg" alt="Vouch: evidence-led threat intelligence for investigating suspicious messages" width="880" />
    </picture>
  </a>
</p>

<p align="center">
  Vouch turns user-forwarded messages and suspicious artifacts into bounded, auditable investigations —<br />
  and abstains when the evidence is not enough.
</p>

<p align="center">
  <a href="#quickstart"><img src="assets/readme/button-start.svg" alt="Get started" width="220" /></a>
  <a href="docs/ARCHITECTURE.md"><img src="assets/readme/button-architecture.svg" alt="Read the architecture" width="280" /></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.13-19483f?style=flat-square" alt="Python 3.13" />
  <img src="https://img.shields.io/badge/package_manager-uv-b6cf65?style=flat-square&labelColor=17221f" alt="Uses uv" />
  <img src="https://img.shields.io/badge/status-architecture_showcase-19483f?style=flat-square" alt="Architecture showcase" />
</p>

<p align="center"><a href="#capabilities">Capabilities</a> · <a href="#architecture">Under the hood</a> · <a href="#quickstart">Get started</a> · <a href="#current-status">Current status</a></p>

## The short version

Vouch investigates suspicious content forwarded from WhatsApp, Telegram, or a web client. It canonicalizes the submission, extracts typed entities, gathers modality-specific observations, and records them in an append-only evidence ledger.

An investigation runtime reasons over those records under hard limits. Every conclusion must be grounded in ledger evidence. When scope is uncovered, limits are exhausted, or evidence is insufficient, Vouch returns `Inconclusive`.

---

<p id="capabilities" align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/heading-capabilities-dark.svg" />
    <img src="assets/readme/heading-capabilities.svg" alt="Capabilities" width="760" />
  </picture>
</p>

### Intake across real-world channels

Authenticated FastAPI endpoints accept WhatsApp webhooks, Telegram updates, and web investigation requests. Each submission is persisted with a digest and handed to the processing path through a transactional outbox.

### One investigation model for many artifacts

The preprocessing layer adapts incoming payloads and extracts typed entities before routing work by modality. The repository contains paths for messages, URLs, APKs, documents, images, and related artifact observations.

### Evidence before conclusions

The append-only ledger stores observations, tool results, hypotheses, and verification events as immutable records. Workers receive role-scoped evidence; they do not get to invent observations or rewrite prior findings.

### Bounded agent runtime

The orchestrator partitions work into task envelopes with scoped evidence, allowed tools, and resource limits. Tool access is authorized at the execution boundary and is subject to budgets, retries, rate limits, and audit events.

### Fail closed

Vouch exposes four decision states:

`Malicious` · `Suspicious` · `Benign` · `Inconclusive`

`Inconclusive` is the safe terminal state when evidence or coverage is insufficient. The deterministic gate can add findings, but it cannot overturn the investigation’s verified result.

---

<p id="architecture" align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/heading-architecture-dark.svg" />
    <img src="assets/readme/heading-architecture.svg" alt="Under the hood" width="760" />
  </picture>
</p>


<p align="center"><img src="assets/diagrams/themed-architecture.webp" alt="Vouch system architecture showing deterministic preprocessing, evidence ledger, bounded investigation runtime, verification, and decision output" width="960" /></p>

Vouch separates deterministic work from model-assisted investigation:

1. **Canonicalize and extract** — normalize input and create typed entities.
2. **Analyze and record** — run modality-specific analysis and append observations to the ledger.
3. **Plan and investigate** — partition the case into independently scoped tasks.
4. **Synthesize and verify** — combine findings, apply deterministic checks, and verify support or contradiction.
5. **Decide** — emit a grounded verdict or `Inconclusive`.

See the full system model in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), including ledger record families, task-envelope fields, role-scoped reads, and invariants.

---

<p id="quickstart" align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/heading-quickstart-dark.svg" />
    <img src="assets/readme/heading-quickstart.svg" alt="Get started" width="760" />
  </picture>
</p>

### Prerequisites

- Python 3.13
- [uv](https://docs.astral.sh/uv/)
- Docker, for the local PostgreSQL, Redis, and observability stack

### Install

```bash
uv sync
```

### Run locally

Create `.env` with the secrets and service URLs required by your environment, then start the local stack:

```bash
docker compose -f docker/docker-compose.yml up -d
```

For development overrides:

```bash
docker compose -f docker/docker-compose.yml -f docker/compose.dev.yml up -d
```

The compose stack runs migrations, API, outbox relay, workers, and supporting services. For direct local processes:

```bash
uv run uvicorn vouch.api.server:app --reload
uv run python -m vouch.api.outbox
uv run python -m vouch.worker
uv run alembic upgrade head
```

The API listens on `http://127.0.0.1:8000`. Health check: `GET /ping`.

### Configuration

| Variable | Purpose |
| --- | --- |
| `POSTGRES_URL` | PostgreSQL connection string |
| `REDIS_URL` | Redis connection string |
| `WHATSAPP_SECRET` | WhatsApp webhook signature verification |
| `TELEGRAM_WEBHOOK_SECRET` | Telegram secret-token verification |
| `WHATSAPP_ACCESS_TOKEN` | WhatsApp media and reply access |
| `TELEGRAM_BOT_TOKEN` | Telegram bot access |
| `TAVILY_API_KEY` | Tavily-backed investigation lookups |
| `ABUSE_CH_AUTH_KEY` | Abuse.ch threat-intelligence feeds |
| `VIRUSTOTAL_API_KEY` | VirusTotal lookups |
| `URLSCAN_API_KEY` | urlscan lookups |
| `VOUCH_WORKER_COUNT` | Worker concurrency; defaults to `4` |
| `VOUCH_LOG_LEVEL` | Logging level; defaults to `INFO` |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | OpenTelemetry exporter protocol |

### Engineering notes

#### Transactional intake

The API persists a submission and outbox event together. A relay publishes committed work to Redis, and workers process it with leases and idempotency controls.

#### Least-privilege tools

Agents can request tools, but cannot grant themselves access. Authorization, budgets, rate limits, and side-effect policy are enforced by the tool gateway on every call.

#### Artifact safety

Untrusted artifacts stay behind preprocessing and tool boundaries. URL inspection applies normalization and private-network checks before network access; subprocess work is isolated and receives a minimal environment.

#### Observable execution

Structured logs, audit events, correlation IDs, OpenTelemetry traces, and profiling hooks provide visibility into intake, tool calls, workers, and investigations. See [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md).

## Codebase map

```text
src/vouch/
├── api/             # FastAPI intake, webhook verification, transactional outbox
├── db/              # SQLAlchemy models and async session factory
├── preprocessing/   # Canonicalization, adaptation, and typed entity extraction
├── ledger/          # Append-only evidence contract and record models
├── agents/          # Agent graphs, prompts, model clients, and typed contracts
├── tools/           # Registry, authorization, budgets, rate limits, and tools
├── queue/           # Redis Streams event transport
├── investigation.py # Investigation lifecycle and completion handling
├── pipeline.py      # Preprocessing, routing, fan-out, and decision flow
├── worker.py        # Investigation worker process
├── response.py      # Grounded response templates
├── config.py        # Pydantic settings
├── observability/   # Audit, sanitization, correlation, and tracing
└── telemetry.py     # OpenTelemetry and Pyroscope wiring
```

---

<p id="current-status" align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/heading-status-dark.svg" />
    <img src="assets/readme/heading-status.svg" alt="Current status" width="760" />
  </picture>
</p>

### Completed So Far

- FastAPI intake routes for WhatsApp, Telegram, and web investigation requests.
- PostgreSQL persistence, migrations, transactional outbox, Redis Streams, and worker leases.
- Preprocessing, typed entities, evidence ledger models, agent/tool contracts, and observability modules.
- Unit tests covering API contracts, LLM clients, utilities, and web tools.

### WIP

- The full task-delegated architecture and evaluation harness are documented in `docs/` and `specs/`.
- End-to-end capability coverage, benchmark results, production deployment, and polished product demonstrations are not claimed here until verified in the repository.

Future development belongs in the project issue tracker and should preserve the evidence-first, fail-closed contract.

## Documentation

- [Architecture specification](docs/ARCHITECTURE.md)
- [Engineering decisions](docs/ENGINEERING.md)
- [Evaluation harness](docs/EVAL-HARNESS.md)
- [Database and migrations](docs/DATABASE.md)
- [Observability](docs/OBSERVABILITY.md)
- [Web tools security](docs/security/web.md)
- [Test references](references/)

<p align="center"><sub>Vouch — evidence first, bounded by design.</sub></p>
