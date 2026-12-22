# Changelog

All notable changes to ReconAI are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) once tagged releases begin. Until the first tagged release, changes are grouped by date under Unreleased.

## [Unreleased]

### Added
- SECURITY.md describing supported versions and private vulnerability reporting through GitHub Security Advisories (2026-12-22).
- CODE_OF_CONDUCT.md, adapted from the Contributor Covenant 2.1 (2026-12-22).
- Prometheus `/metrics` endpoint for the outbox worker (#19, 2026-12-19).
- GitHub Actions workflow that checks formatting, plus Prettier configuration for the frontend (#21, #24, 2026-12-19).
- AGENTS.md, CONTRIBUTING.md and issue forms (#18, 2026-12-18).

### Changed
- README front section rewritten to state what is built and what is planned explicitly (2026-12-18).
- The Python tree formatted with ruff and the frontend with Prettier (2026-12-19).

### Removed
- The one-off tree-setup workflow (2026-12-19).

### Dependencies
- Dependabot bumps for lucide-react, vite, SQLAlchemy, pytest, actions/setup-python and actions/setup-node (2026-12-14 to 2026-12-21).
