# Orca + Cotal: deleted

2026-12-03: one orchestrator, native Orca. Do not set a project up on Orca + Cotal; git history keeps it (last in main
at fefffa6).

What is left here is only what code that is not removed yet still reads, until the follow-up lc-a0jb.8 removes both:

- `personas/`, `skills/orca-cotal-lanes/`, `templates/lane-brief.md`: read by `core/scripts/project-setup`'s Cotal path
  and by `scripts/machine-coordinator-setup`, which builds on it;
- `scripts/machine-coordinator-setup`, and the links `scripts/project-setup` and `scripts/project-pause`;
- the links `templates/lanes.tsv`, `templates/adapt` and `scripts/orca-host-install`: native Orca uses these three,
  they live in `../native-orca/`, and project-setup still names the old paths.
