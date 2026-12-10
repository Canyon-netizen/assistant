---
kind: upgrade-guide
description: Custom Schemastery callbacks stay in the process that defines them.
---

# Upgrade serialized Schemastery transforms

English | [中文](guide.zh.md)

## Change

Older Schemastery envelopes re-created transform callbacks from source strings. New envelopes carry built-in recipes for dates, regular expressions, and binary conversions. A custom transform callback stays in its defining process. Applications that hydrate a custom transform can validate the input there and send it to the defining process for conversion.

## Migration

1. Locate consumers that call a custom transform on a schema returned by `Schema.toJSON()`.
2. Keep the live schema where the transform runs, or construct the transform in the receiving process from a local function you ship.
3. Run a representative input through the conversion and verify the output. The settings editor can validate the declared input of a transported custom transform with the `allowOpaqueTransforms` option while the host handles conversion.
