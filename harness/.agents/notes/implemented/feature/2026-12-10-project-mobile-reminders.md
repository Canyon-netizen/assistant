# Agent Note: Project Mobile Reminders

Status: implemented

English | [中文](2026-12-10-project-mobile-reminders.zh.md)

## Problem

Two scheduler passes can see the same due task. A process can also stop while an IM provider is handling a request. Retrying that request can send a duplicate reminder.

## Decision

The project task reminder action uses configured IM channels and the current task state. It claims each task, scheduling revision and reminder stage in the task database before submitting an IM request. The receipt records a confirmed send or an unconfirmed outcome. Today shows the receipt alongside the task.

Feishu reminder cards carry a task action that reads its current status. Other IM channels display the corresponding command.

## Alternatives considered

**Save the receipt after the IM request.** This would leave a gap where overlapping scheduler passes or a restart could submit the same reminder again.

## Consequences

A scheduler pass can process newly due events after a channel reconnects. An interrupted or failed delivery stays visible for that event. Updating the task's reminder schedule creates a new scheduling revision.
