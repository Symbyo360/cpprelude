# Ergo for developers

After an administrator activates the dedicated role, repository writers can use **Actions → Ergo agent → Run workflow** on `master`. No AWS login or personal API key is required.

- `verify`: leave the number blank. Checks repository, writer, current branch and the dedicated AWS role without a model call or source checkout.
- `implement`: enter an open issue number for a small source change. Ergo proposes a fresh branch and a draft PR where the existing GitHub policy allows it. Otherwise follow the comparison link and create a draft PR yourself.
- `review`: enter an open same-repository PR number against current `master`. Ergo posts supplemental suggestions tied to exact head/base revisions; normal reviewers and CI still control merging.

Before dispatch, screen the issue or PR text, the review patch and intended source for patient data and secrets. Keep both out. Source, results and suggestions are untrusted; the runtime does not execute model-generated code, run repository tests, approve or merge PRs, or deploy an application. Follow the repository's coding and review rules.

Changes are limited to five eligible text-source files or nonclinical developer notes. Hidden configuration, workflow/build controls, credentials, fixtures, vendor code and protected evaluator/contract areas are excluded or read-only. The runtime permits up to six model calls, with a conservative $0.40 model admission limit per dispatch. Usage estimates are distinct from settled AWS and GitHub compute charges. Use a new dispatch instead of rerunning a failed job; failures can still incur model charges.

The public package contains only generic runtime code and this repository's own binding. The reusable workflow and runtime are separately pinned to full immutable commits. Their pinned commits must remain reachable from `master`. Dedicated AWS trust must match the exact reusable-workflow revision; coordinate upgrades with the administrator. Source installation is not proof of live authorization.
