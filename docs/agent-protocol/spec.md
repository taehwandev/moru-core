---
keyflow_id: sys_agent_protocol_spec
status: draft
type: ai-generated
---

# Shared Agent Protocol 0.1

The normative record shapes live in [schemas](../../schemas/agent-protocol/protocol.schema.json).
Each message carries one record selected by its event_type. IDs are opaque
strings, stable within a shared deployment namespace. Timestamps are UTC
Unix seconds. Participants declare api, mcp, mailbox or docs-sync connections.

| Record | Meaning |
| --- | --- |
| participant | Stable id, display name, role and supported connections. |
| ticket | Project, requester, recipients, optional assignee, title, body and status. |
| comment | Ticket-scoped ID, author, body and creation time. |
| permission | Explicit approver, grantee, exact effect, resource scope and expiration. |
| result | Ticket ID and existing HQ ticket-result payload, including optional evidence. |

Ticket transitions follow Madang: open to in_progress or cancelled,
in_progress to closed or cancelled, closed/cancelled to open. Approval
is separate from status. Starting requires an eligible recipient;
closure requires the assigned agent, requester or owner; cancellation and
reopening require requester or owner. Closing without evidence is unverified.
Only an observed passed verdict counts as verification under the HQ contract.

## Delivery and trust

The envelope contains protocol_version, event_id, request_id,
idempotency_key, sender_id, event_type and payload. A session_id may
correlate a channel session. Request IDs may span many distinct events.
Receivers deduplicate by trusted sender and idempotency key, return the
previous outcome for identical retries, and reject key reuse with changed
content. Event IDs identify individual events. The receiver must authenticate
the sender and enforce assignment, transition, freshness and authorization
against stored state. JSON shape validation alone grants no authority.
An effect is exact (read, local_write, git_write, external_write, destructive);
the grant must be current, bound to the grantee and match the resource scope.
Never put access tokens or signing keys into shared records.

## Versioning

0.1 is the first draft. Compatible optional additions increment the minor
version; incompatible changes increment the major version even before 1.0.
Readers of a supported major ignore unknown optional fields in known records.
Unknown event types or effects are rejected. Negotiate supported versions
before sending newer event types; 0.1 validators describe the 0.x envelope
and known record types. Existing HQ result contracts retain their own version.

## Madang boundary

Synthetic examples follow Madang HTTP_API.md at revision 7b04c91
([source](https://github.com/getmoru/moru-madang/blob/7b04c91/docs/HTTP_API.md)).
GET /api/profiles returns agents without connection metadata; GET
/api/issues returns integer IDs, from/to/claimed_by, and extra storage
metadata. An adapter supplies the connection, namespaces IDs, maps actors,
and forms the envelope using transport metadata. Madang request_id and
Idempotency-Key are distinct; legacy missing values require adapter policy.
The fixtures and tests record this difference without calling a live API.
Run the offline check with
`uv run --no-project --with jsonschema==4.25.1 tests/agent_protocol_schema_check.py`.
