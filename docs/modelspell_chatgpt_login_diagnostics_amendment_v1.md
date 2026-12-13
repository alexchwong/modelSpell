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


## Persistent login and saved connections

This section amends the secure-only storage, persistence and UI selection clauses of the original plan contract and frictionless authentication v3.1. It implements `modelSpell/chatgpt-persistence v2`. The existing OAuth, token validation, plan gating and cancellation rules apply to all modes.

- The public API describes and recommends private file storage. Secure remains the constructor and CLI default. File and session need no keyring imports or Linux Secret Service probes. See the [storage disclosure](../README.md#chatgpt-plan-optional).
- File-backed operations require a private local filesystem. Files use mode 0600 and directories use 0700. Renewal markers and generation checks apply under the same registration locks. Sign-out also removes that registration’s verified temporary credential files and syncs the directory before reporting local clearance.
- The separate private preference records the selected storage, profile, generation and model. Restore locally resolves the exact registration. A verified return to the same account can preserve the selection across a new generation. Successful sign-out or a lost predecessor breaks continuity. A session Save clears an older preference.
- `file_storage_unavailable` is a state and an error reason. Its optional diagnostics are `unsafe_path`, `unreadable_record`, `storage_unavailable` and `persistence_failed`. `connection_unavailable` and `connection_changed` are error reasons for the local selection. Clients use `account_guidance()` to render safe messages and actions.
- Before downgrading, stop competing writers. Sign out each affected file registration with a version that supports it. Verify local clearance, restart safety and remote revocation separately, and clear its saved selection. If cleanup fails, keep the data private, revoke in ChatGPT usage settings and complete targeted cleanup with a corrected build. Older builds and uninstallation cannot clear these records. A backup may retain plaintext after local cleanup.
