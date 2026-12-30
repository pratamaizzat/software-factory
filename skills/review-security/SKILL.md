---
name: review-security
description: >-
  Use this skill when the user invokes /review-security or asks for a read-only
  security review checking injection, auth/authz, secret leaks, unsafe defaults,
  race conditions, and spec security mitigations.
---

# Review Security

Performs a strictly **read-only** security review of a branch diff, pull request, or working tree. Works both **standalone** (invoked directly by a developer) and in **`/builder` pipeline mode** (emitting canonical Review Verdict JSON `v1.0`).

## Execution Model

- **Read-only:** Never edit files, never create commits, and never push to remotes.
- **Direct or delegated:** Run directly in the current session, or delegate to a subagent using [AGENT-BRIEF.md](./AGENT-BRIEF.md) when your host harness supports subagents.
- **Host preferences:** Model and tool restrictions are intentionally kept out of this shared skill. Configure any host-specific preferences in your repository convention docs.

## Modes

- **Standalone mode:** When invoked without a pipeline spec or verdict path, audit the target diff (`git diff <base>...HEAD`, PR diff, or specified files) and report actionable findings grouped by severity (`blocker`, `warning`, `nit`).
- **Pipeline mode (`/builder`):** When given a spec (`.factory/runs/spec-<N>.json`), diff base, and output path, write a canonical Review Verdict JSON file matching the schema below and validate it with `validate_build_report.py validate-review`.

## Review Checklist

1. **Input validation & injection:**
   - Command/shell injection (unsafe string interpolation into subprocess or shell execution).
   - SQL, NoSQL, LDAP, template, or query injection.
   - XSS, unsafe HTML rendering, and open redirects.
   - Path traversal (`..`, absolute paths, symlink escapes) and SSRF on user-controlled URLs or hosts.
   - Untrusted deserialization or unbounded payload/regex processing (ReDoS, memory DoS).
2. **Authentication, authorization & secrets:**
   - Missing or bypassed authentication/authorization checks and tenant/resource isolation gaps.
   - Hardcoded tokens, keys, passwords, credentials, or sensitive data leaked in logs/errors/responses.
3. **Unsafe defaults, cryptography & dependencies:**
   - Weak hashes/ciphers, predictable randomness for security tokens, disabled TLS verification.
   - Overly permissive CORS, file permissions, sandbox flags, or elevated privileges.
   - Suspicious or unpinned new dependencies introduced by the diff.
4. **Concurrency & TOCTOU:**
   - Time-of-check/time-of-use races on files, locks, balances, or auth state.
5. **Spec mitigations (when spec is provided):**
   - Every safeguard promised in `technical_design.security_and_rollout` is actually implemented and tested.

## Severity Rules

- **Anti-inflation rule:** Returning `status: "pass"` with `0` findings is valid and expected on a clean diff. Never invent hypothetical issues to appear thorough. If unsure between `blocker` and `warning`, choose `warning`.
- **`blocker`:** Only a concrete, reachable exploit path (untrusted source → sink), auth/authz bypass, leaked secret, injection/path traversal/SSRF vector, unsafe privilege escalation, or unimplemented required mitigation from `security_and_rollout`. Purely theoretical defense-in-depth belongs in `warning`.
- **`warning`:** Hardening gap, defense-in-depth weakness, or risky default that is not immediately exploitable but warrants fixing or explicit tracking.
- **`nit`:** Low-risk hygiene improvement or clearer security comment/naming.

## Review Verdict JSON Contract (`schema_version: "1.0"`)

```json
{
  "schema_version": "1.0",
  "reviewer": "security",
  "status": "pass",
  "summary": "No injection, auth, secret, path-traversal, or default-configuration issues found.",
  "checked_files": [
    "src/handler.py"
  ],
  "findings": [
    {
      "id": "SEC-1",
      "severity": "warning",
      "title": "Explicitly cap request body size before JSON parsing",
      "file": "src/handler.py",
      "line": 58,
      "spec_refs": ["NFR-2"],
      "evidence": "json.loads is called on the raw stream without checking Content-Length or max bytes.",
      "suggested_fix": "Reject payloads exceeding the configured maximum before reading the full body."
    }
  ]
}
```

- `status` MUST be `"changes_requested"` if and only if there is at least one `"blocker"` finding.
- `status` MUST be `"pass"` if and only if there are zero `"blocker"` findings.
- Every finding MUST cite concrete `evidence` (exploit path, unsafe sink, or missing mitigation) and an actionable `suggested_fix`.
