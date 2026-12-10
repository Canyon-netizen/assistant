# Agent Note: Project Todos and Briefing Links

Status: implemented

English | [中文](2026-12-10-project-todos-and-briefing-links.zh.md)

## Problem

The Today view and project detail read the same research tasks. Without the project link in Today, users have to find the task again when they switch to its project. Briefing readers also need to know which project owns a task and whether it is complete.

## Decision

Today attaches links to active projects using the project-to-task relationship already stored by the local project service. Following a link opens and focuses the same task in its project detail. Both views read the task's recorded workflow status. The briefing appends a local project-and-task section built from the same task records.

## Alternatives considered

**Copy project titles into each todo when it is linked.** A copy would make the Today lookup short, and later project renames, archives and shared tasks would require keeping the copies in sync.

## Consequences

Project links reflect the active project catalog on each refresh. The Today view can display tasks while the project store is unavailable, along with the link status.
