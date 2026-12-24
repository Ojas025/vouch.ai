# Engineering Decisions & Concepts

## Transactional Outbox
- Atomically update the database and send messages to a message broker
- It is undesirable to couple the two services, 2PC (Two-Phase Commit) is out.
- Use a separate MessageRelay service to send messages to the message broker after db transaction
- Insert into an OUTBOX table
- Message consumer must be idempotent

## APK Malware Analysis
- Traditional ML models suffer from concept drift, shallow features, lack of semantic understanding and interpretability.
- LLMs have semantic reasoning capabilities, but processing raw code directly incurs token overhead.
- An on-demand deterministic analysis toolset, with an LLM to orchestrate the process based on the ReAct paradigm.
- Deterministic State Representation:
	1. Extract critical configuration metadata from `AndroidManifest.xml`
	2. Dalvik bytecode -> Intermediate representation
	3. Global call graph & API inverted index
- Malware understanding is a reasoning problem under partial observability.
- Forms of grounding:
	1. **Domain grounding** to structure analysis in a manner consistent with professional security practice.
	2. **Semantic grounding** so that it knows where to inspect by using related analysis tools.
	3. **Knowledge grounding** where observed behaviors are connected to externally verifiable threat knowledge.
- The goal is to iteratively build and verify hypotheses about potentially malicious behavior.
	- Turn JVM bytecode into queryable program graph like graphify for better navigability and discovery

## Policy-Enforcement
- The agent can request a tool; it cannot grant itself permission to use it.
- Least privilege: only grant the tools required for the given task.
- Enforce authorization at the tool-execution boundary, on every call, rather than trusting the model.
- Require a separate approval decision before a restricted action executes

## Agents
- For resuming investigation through LangGraph checkpoints, audit and ensure idempotency of the side effects caused by each node in the graph.
- Run a cron job or prune checkpoints for completed/dead investigations to avoid unbounded growth of the database.
- Use a postgres connection pool for the checkpointer as multiple concurrent investigations may be running and writing to the same Postgres database.

## Data Flow Ontology
- **Artifact**: Represents immutable user-submitted content.
  - SHA-256 content-addressable, deduplicated and immutable.
  - Responsible for byte location, content integrity and file metadata.
  - Does not contain investigative information or acquisition-specific metadata.
  - Evidence items do not reference artifacts directly.
- **Entity**: Represents canonical investigative data.
  - Has a stable, investigation-scoped identity.
  - Deduplicated according to type-specific canonicalization and identity rules.
  - Payload represents the immutable canonical form of acquired information, whether scalar or structured.
  - Multiple acquisitions can resolve to the same canonical entity.
  - Acquisition information is maintained separately through `EntityAcquisition` relationships.
- **EntityAcquisition**: Represents how an entity entered the investigation.
  - References the resulting canonical entity.
  - Records its originating source, investigative context and responsible execution, where applicable.
  - Distinguishes between `submitted`, `extracted` and `discovered` acquisitions.
  - Preserves multiple acquisition paths independently.
  - Remains append-only.
- **Evidence**: Represents findings established from investigative data and research.
  - References the canonical entity IDs substantiating the finding.
  - Records the operation responsible for generating the finding.
  - Payload is a self-contained, free-text description of the finding.
  - Remains immutable once committed to the ledger.
  - Subsequent evidence may support, contradict, complement or supersede existing evidence without modifying it.

## Server-Sent-Events
- Three valid approaches for sending events to the respective clients:
	1. **Best-effort event delivery:**
		- Workers push events directly to redis stream `events:<submission_id>`
		- If redis is down, events are lost
		- Clients can recover the current investigation status, but not the historical timeline

	2. **Durable event log with transactional outbox:**
		- Persist events to Postgres
		- Relay publishes events asynchronously to redis stream `events:<submission_id>`
		- Entire timeline can be reconstructed from Postgres, but requires additional storage and complexity

	3. **Different durability guarantee based on event criticality:**
		- Critical events are persisted to Postgres and relayed to redis stream
		- Non-critical events are pushed directly to redis stream
- Since these are only required for improving perceived responsiveness, best-effort delivery is reasonable.
- This leads to graceful degradation - even if secondary capability is unavailable, the primary capability of investigation is unaffected. Accepting information loss in exchange for lower complexity, reduced Postgres writes and independent failure handling.
