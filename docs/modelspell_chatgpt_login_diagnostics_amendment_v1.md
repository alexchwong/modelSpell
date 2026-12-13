# ChatGPT login diagnostics amendment v1

This extends the [ChatGPT plan component contract](modelspell_0.4.2_chatgpt_plan_spec_v1.1.md) §§4–5 under the approved login verification v1.1 spec. The diagnostic is advisory. Authorization depends on the validated profile and its grant.

`ChatGPTAuthError` accepts optional keyword-only `diagnostic: str | None = None`. Original reasons, exports and other fields are preserved. Use only recognized pairs for additional guidance. Handle missing or unknown diagnostics generically.

| Reason | Allowed diagnostics |
| --- | --- |
| `identity_invalid` | `signing_keys_unavailable`, `signing_key_or_signature_rejected`, `issuer_mismatch`, `audience_mismatch`, `authorized_party_mismatch`, `nonce_invalid`, `token_expired`, `token_not_yet_valid`, `token_invalid` |
| `secure_storage_unavailable` | `storage_dependencies_missing`, `session_bus_unavailable`, `secret_service_unavailable`, `collection_locked`, `storage_unavailable` |

A missing or invalid nonce uses `nonce_invalid`. A rejected future issued-at or not-before time uses `token_not_yet_valid`; validator exceptions can group both. Malformed dates, other missing claims and unclassified refusals use `token_invalid`. A locked storage diagnosis requires a positive observation. Generic storage status can still indicate unavailability. Report fixed categories without raw exceptions, token data or account identifiers.

Reject malformed callback state without consuming the valid pending transaction. Reject malformed non-ASCII nonces before comparison. Apply the existing identity, origin and time checks at each verification. During renewal, an unusable successor after possible refresh consumption, including failed OIDC metadata retrieval during validation, raises the existing `renewal_uncertain` auth reason. Retain the marker and require reauthorization. A proven pre-send failure continues to use the existing temporary recovery path.

An exchange connection or timeout failure retains `reason="token_exchange_failed"` and is
also catchable as `ConnectError` or `RequestTimeout`, respectively. The CLI reports it as blocked.
The catalog skips model IDs that contain the current bearer token or do not use ASCII letters,
digits, dots, underscores and hyphens in segments beginning with a letter or digit. Slash and
colon can separate segments.

See [the operator walkthrough](../DEVEL.md#chatgpt-plan-live-acceptance-042-l01l06) and [the downstream guide](dependency_integration.md) for CLI and UI behavior.


The [v3.1 frictionless authentication amendment](https://github.com/alexchwong/modelSpell/blob/dd2f91ef50497b31a7916f5755a67e64f1d89986/docs/modelSpell_chatgpt_frictionless_auth_v3.1.md.txt) adds advisory service and browser UTC estimates.
An initially premature ID token at sign-in or rotation can undergo one full local recheck after five
monotonic seconds with the original key, leeway and access lifetime. A wall-clock step discards stale
advice and validation uses current UTC. The interactive observations are
`SignInAttempt.clock_offset_seconds` and `time_recheck`. The UI offers storage choice and recovery
within the current process. An unusable rotating successor retains the uncertainty marker.
