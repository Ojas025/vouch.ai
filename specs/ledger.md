# Spec: Evidence Ledger

- **Prefix:** `LED`
- **Status:** `draft`
- **Interface:** See below
- **Test locations:** unit: `tests/v1/unit/test_ledger.py`; integration: not applicable; e2e: not applicable

## Design

- Evidence is scoped per investigation.
- Evidence is append-only, never updated or deleted.
- Each evidence item should get a unique identifier.
- When the evidence corrects or updates on a previous evidence, it explicitly references the superseeded evidence item.
- The system should be able to reconstruct what was believed/known at a given point in time.
- Each evidence item should contain:
	- A unique identifier
	- Provenance information (who created it, when, etc.)
	- A reference to the evidence it supersedes (if any)
	- Evidence payload
- Add evidence relationships instead of just superseeds: 
	- `supersedes`: evidence item A supersedes evidence item B
	- `supports`: evidence item A supports evidence item B
	- `contradicts`: evidence item A contradicts evidence item B
	- `derived_from`: evidence item A is derived from evidence item B
- The evidence items that have not been superseeded point to the current state of knowledge.
