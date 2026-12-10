---
description: "Records a persistence type transition and its compatibility acknowledgement."
kind: persistence-change
---

# 2026-12-10-request-context-usage

English | [中文](2026-12-10-request-context-usage.zh.md)

## Summary

Adds optional per-request context observations to persisted token usage.

## Table of Contents

- [Declaration](#declaration)
- [Compatibility](#compatibility)
- [Verification](#verification)
- [Dev Note](#dev-note)

<a id="declaration"></a>
## Declaration

```yaml persistence-change
schemaVersion: 1
id: 2026-12-10-request-context-usage
baseline: false
changes:
  - root: "event:assistant/attempt"
    previous: "2026-09-16-session-format-v4"
    after: "6b6a99135f5d3ec8d407e3e29fbb2a265654c860bc36364c2bc838169b94d1b9"
    decision: same-version
  - root: "event:assistant/message"
    previous: "2026-09-16-session-format-v4"
    after: "87a777c702d193b0f3646e32d0c975dcf03b06edae893f90c0542a0168939db7"
    decision: same-version
  - root: "event:compaction/summary"
    previous: "2026-09-16-session-format-v4"
    after: "6d646d62fcb853dbf11df2dd97b640309200351094d81ba4571c94812b4a111f"
    decision: same-version
```

<a id="compatibility"></a>
## Compatibility

Existing records remain readable. The new observation supplies context telemetry independently of the original accounting fields. Older Session readers preserve the optional field, and older usage consumers can use the existing accounting fields.

<a id="verification"></a>
## Verification

The Codex adapter, token-meter and client regression suites passed in 199 tests, including replay of historical cumulative-only usage and JSON projection checkpoints.

<a id="dev-note"></a>
## Dev Note

None.
