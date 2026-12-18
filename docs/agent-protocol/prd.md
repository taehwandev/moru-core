---
keyflow_id: sys_agent_protocol_prd
status: draft
type: ai-generated
---

# Shared Agent Protocol

## Decision

Moru Core owns a provider-neutral collaboration contract for participants,
tickets, comments, permissions, results and messages. Start at version 0.1.

## Outcome

Madang, Moru Control, HQ, local agents and document-only participants can
eventually exchange the same concepts over their existing connections.
Operators retain authority over effects, and verification remains explicit.

## Acceptance

- English specification, JSON Schema and synthetic examples agree.
- Ticket statuses match Madang's current four states.
- Offline tests accept valid examples, reject malformed records and document
  the differences from Madang's current HTTP responses.
- Existing HQ contracts remain authoritative for HQ completion evidence.
- The architecture records a future Poppy interoperability boundary.

This phase delivers preparation only. Product adapters, network endpoints,
authentication implementation and model calls are outside its scope.
