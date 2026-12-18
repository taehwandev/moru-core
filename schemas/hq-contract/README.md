---
keyflow_id: sys_moru_schemas_hq_contract
status: review
type: ai-generated
---

# HQ contract

The shapes shared by the finish hook, an HQ runner and a ticket server. This
directory is the only source.

| File | Writer | Reader |
|---|---|---|
| `hq-report.schema.json` | finish hook, HQ runner | HQ runner |
| `finish-evidence.schema.json` | finish hook | HQ runner |
| `ticket-result.schema.json` | HQ runner, agents | ticket server |

Consumers copy `fixtures/` byte for byte, including `SHA256SUMS`, and test that
the digests match and that their reader or writer accepts each fixture.

A task counts as verified only when its result carries `evidence` with
`verdict: passed`. A plain string result stays readable as `summary` and is
unverified.
