# Contributing

AgenticWorkflow welcomes reproducible bug reports, provider integration improvements, and workflow feedback.

## Changes

- Describe the problem, expected behavior, and a minimal reproduction.
- Keep changes focused and preserve project-specific policies and provider settings.
- Add a regression test when a change fixes a bug.
- Run `python3 -B -m unittest discover -s tests` on macOS before submitting changes.
- Clearly distinguish automated fixture results from live provider validation.

## Privacy

Use synthetic repositories and test data. Remove project names, credentials, local paths, private records and raw session payloads from examples, logs and screenshots. Never submit another user's data without permission.

If you discover a vulnerability, use GitHub's private vulnerability reporting feature when available. Avoid posting exploit details or sensitive data in a public issue.
