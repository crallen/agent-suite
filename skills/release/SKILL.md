---
name: release
description: Prepare a release with changelog, version bump, and release notes from the commits since the last tag
argument-hint: [version hint (optional)]
disable-model-invocation: true
---

Load the `git-conventions` skill and follow it.

Prepare a release for this project, honoring any version hint in the request. Start by reading the recent tags (`git tag --sort=-version:refname | head -5`) and the commits since the last one (`git log <last tag>..HEAD --oneline`, or `git log --oneline -20` when there is no tag). From that history, determine the appropriate version bump and generate release notes.
