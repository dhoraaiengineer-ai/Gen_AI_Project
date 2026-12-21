# Auronexa GovernAI — authorization policy (policy decision point for the backend's PEPs).
#
# Phase 2 baseline: default deny. Nothing is allowed until Phase 5 adds tenant-, role-, resource-
# and agent-aware rules with their tests. The backend must also treat an unreachable OPA, an
# undefined decision or a malformed response as deny (fail closed, CLAUDE.md §3.11).
package auronexa.authz

default allow := false
