# Agent Note: Versioned Project Evidence Exports

Status: implemented

English | [中文](2026-12-10-versioned-project-evidence-exports.zh.md)

## Problem

Researchers revisit the same experiment evidence in group meetings, manuscript revisions and progress reports. A workflow can finish or a citation can change between preview and download. Reports from different times can refer to different evidence while carrying the same title.

## Decision

The user selects run receipts under a confirmed experiment card and may include a revision of a manuscript from that project. The preview digest covers the manifest and the manuscript's safe LaTeX export. Save resolves the selection again and checks the digest before storing it. The three downloads use the saved record, and its manifest records sources, dates, citation gaps, and the receipts used in the meeting chart.

The meeting chart pairs verified baseline and variant receipts by recorded repetition, data digest, complete measurement conditions, code commit, execution mode, metric and unit. Failed runs and missing attachments remain visible in the evidence report.

A selected local PPTX can supply the cover and slide layouts for the meeting download. The template renderer uses the saved evidence and its comparison chart.

## Alternatives considered

**Resolve the sources for every download.** That would update the report automatically as runs finish and citations change. Comparing materials from a meeting and a later manuscript draft would then require reconstructing each set of source revisions.

## Consequences

A new preview and snapshot capture subsequent edits or completed runs. Each saved record occupies local project storage for the manifest and the selected manuscript's safe LaTeX text. Removing the project removes its saved records.
