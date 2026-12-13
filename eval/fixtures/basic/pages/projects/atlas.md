---
kind: knowledge
title: atlas
---
# atlas

A side project that turns order exports into a small warehouse.

## Schedule

- atlas loads orders into DuckDB every night at 01:00.[^ka7m5qe]

## Runtime

- atlas runs on forge under a systemd timer.[^kg3x9wd]
- The atlas repo uses uv with Python 3.13.[^ky2f6vb]

## Deploys

- atlas deploys with `just deploy`, which builds the image and restarts the timer on forge.[^kj4b8sw]
- atlas deploys happen only on weekdays before 16:00.[^kh7n3pz]

[^ka7m5qe]: raw/2026/11/2026-11-25-atlas-ac1f7c6e.md#L2
[^kg3x9wd]: raw/2026/11/2026-11-25-atlas-ac1f7c6e.md#L3
[^ky2f6vb]: raw/2026/11/2026-11-25-atlas-ac1f7c6e.md#L4
[^kj4b8sw]: raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md#L8
[^kh7n3pz]: raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md#L9
