# Issues to be solved

## Referencing Issues

- EntityRef is in-memory reference of processed values extracted from the source. These even though persisted, cannot be referenced through ids and nor are they stored separately.
- An evidence should have as reference:
	- source of output (tool, artifact, etc.)
	- artifact reference
	- entities referred
- Need to differentiate between these properly for avoiding further confusion and proper referencing.
