# Agent Note: Project Task Run Receipts

Status: implemented

English | [中文](2026-12-10-project-task-run-receipts.zh.md)

## Problem

A provider can exhaust quota and trigger a model change before a SuperAgent task finishes. The task row then describes the current worker and approval state. Reviewing the earlier attempt requires knowing its separate outcome and the provider that was scheduled for it.

## Decision

A Worker claim creates a receipt with its run ID and requested provider. Completion, cancellation, restart recovery and watchdog transitions finalize that receipt in the transaction that updates the task. Successful calls record the provider, model and transport they used. The task runtime view displays this history alongside the project's latest approval records.

## Alternatives considered

**Read only the current task and watchdog entries.** They describe scheduling and recovery. Watchdog entries cover detected incidents. Task rows switch to the current provider during relay.

## Consequences

Task receipts survive a relay and a backend restart. The view distinguishes calls already recorded in the store from older tasks with an empty history. Receipt reads finish against local storage.
