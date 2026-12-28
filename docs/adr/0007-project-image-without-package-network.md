# 0007. Prebuild project images for offline checks

Status: accepted.

## Decision

The control configuration builds the project's tools and locked dependencies into an image based on a vendor kit pinned by digest. Runs, including checks, use that image without needing access to package servers.

## Options

- Open package servers and install dependencies during each run (retrospective).
- Build the image once and use it in fresh sandboxes (chosen).

## Reasons

- The vendor kit can lack the runtime and packages the project needs.
- Building outside the run keeps package access out of the sandbox policy. [ADR 0002](0002-network-closed-by-default.md)

## Limits

The owner rebuilds the image when the project's locked dependencies change.
