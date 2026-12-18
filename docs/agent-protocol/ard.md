---
keyflow_id: sys_agent_protocol_ard
status: draft
type: ai-generated
---

# Architecture decision

Keep a transport-independent record contract in Moru Core. Reuse the existing
HQ ticket-result schema for completion evidence. Existing HQ reports and finish
receipts remain independent runtime artifacts. A future adapter can project
them into a collaboration result without changing their writers.

## Personal Agent Protocol alignment

The October 2026 [draft announcement](https://sierra.ai/blog/poppy) introduced
Poppy. The [November release](https://sierra.ai/blog/releasing-poppy) and
[official specification 1.0](https://personalagentprotocol.org/docs/1.0/spec)
are the current reference as of 2026-12-18.

| Poppy concept | Moru 0.1 concept | Future adapter work |
| --- | --- | --- |
| Agent identity and pairwise user identity (4.1, 5.1) | participant id, role; envelope sender_id | Bind trusted operator identity and per-company pseudonymous user; validate issuer and signatures. |
| User authorization and service scopes (4.7) | permission approver_id, grantee_id, effect, scope, expires_at | Translate scoped consent and revocation into local policies; intersect both sides' permissions. |
| Cross-channel session (5) | optional session_id; request_id correlates work | Verify Poppy-Session JWT, audience and delegated keys; keep session lifecycle separate from tickets. |
| OAuth account access (4) | permission record | Implement discovery, sign-in, scoped tokens and revocation outside shared records. |
| Discovery and channels (3, 7, 8) | participant connections | Advertise supported HTTPS API/MCP capabilities; map conversations where appropriate. |

Poppy discovery, session identity and account authorization are separate
layers. Local IDs and permission records are descriptive data until trusted
services bind and verify them. Mailbox and docs-sync are local transports.
A Moru ticket is a collaboration work item; Poppy task coverage describes
service capabilities and exclusions. The Moru draft may change as the
external standard evolves. Revisit this mapping before implementing adapters.

## Alternatives and trade-offs

Using Madang's HTTP response as the common contract would couple every
transport to its storage IDs and response metadata. A translation boundary
preserves product autonomy at the cost of explicit mapping and validation.
Adopting Poppy directly would still require a local work and evidence model.
Rollback in this preparation phase consists of removing the draft artifacts.
