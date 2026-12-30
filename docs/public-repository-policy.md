# Public source and release surface

Public repositories contain implementation, reproducible tests, technical specifications, licensing and operator documentation intended for users. Local agent configuration, persistent assistant memory, private prompts, session handoffs, personal machine paths and operational secrets belong outside tracked public source and release artifacts. The project uses AI-assisted development tools. This separation makes no claim of manual-only development or independent security certification.

Keep local agent instructions available to development tools but ignored by Git. Never force-add ignored instructions. Removing a tracked file affects future trees, not historical commits, tags, releases or already distributed archives. Published immutable releases must not be rewritten for this policy.

Before every release:

1. Run `python3 scripts/check-public-surface.py --index` during review, and `--ref HEAD` on the exact candidate commit.
2. Review every finding. Preserve legitimate technical material; redact or relocate only material explicitly approved for that purpose. A report filename or mention of AI alone is not a removal rule.
3. Run the same command with `--artifact PATH` for each source archive, sdist and wheel. Nested archive scanning is bounded and does not extract files. Unsupported or oversized artifacts are not certified; audit them with an approved artifact-specific procedure.
4. Check Docker build-context exclusions, image contents, source manifests, checksums and packaging commands. An ignored working-tree file can still leak through a manual filesystem archive.
5. Require the public-surface CI check before release packaging. Repository administrators must enable the required check through the normal approved GitHub process; a workflow alone cannot prevent an authorized user from bypassing branch protection or publishing manually.

The gate checks tracked Git blobs, not ignored local instructions. It also checks artifact contents, including untracked files accidentally archived. Findings contain filenames, line numbers and categories, never matching secret values. A small explicit set of policy and test sources may contain rule examples; private agent filenames remain prohibited even there. Sensitive-pattern review is not an exhaustive secret-scanning or security certification.

Historical technical evidence may acknowledge an internal tool without publishing its instructions or state. Fifteen owner-reviewed reports are accepted only at their exact SHA-256 content hashes, solely for this acknowledgement. Any content change requires renewed review. Filename, personal-path and secret checks remain active. Four private operational reports are prohibited by exact path even if force-added or manually archived.
