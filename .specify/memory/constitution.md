<!--
Sync Impact Report
- Version change: 1.1.0 -> 1.2.0
- Modified principles: II. Data Integrity Over Convenience
- Added principles: VI. Privacy and Scoped Sharing
- Added sections: none
- Removed sections: none
- Added operational safeguards: player-data reconciliation, bounded/reviewable imports,
  notification consent, and public-only PWA caching
- Follow-up TODO: confirm the original ratification date
-->

# Wednesday Night FC Constitution

## Core Principles

### I. Matchday Value First
Every feature MUST serve casual weekly football: managing the upcoming match,
attendance, payments, teams, results, or useful historical stats. The current
game, who is playing, team sides, and relevant stats MUST be easy to find and
scan on desktop and mobile. Secondary features MUST NOT obscure the matchday
tasks or require unnecessary navigation.

### II. Data Integrity Over Convenience
Attendance, teams, scores, payments, player identities, and stats MUST follow
explicit, consistent rules. Skill ratings MUST be treated as approximate inputs
for balancing teams, not as definitive measures of a player's ability or worth.
Team generation MUST use player ratings as a balancing input and retain an
admin path for manual adjustment. Historical games MUST NOT be silently changed
by presentation logic. Abandoned games MUST remain distinguishable from played
games, MUST have their scores cleared, and MUST be excluded from attendance,
results, and payment summaries. Attendance statistics MUST count only players
marked `playing`; win/loss/draw statistics MUST require both final scores and a
recorded team assignment. Payment reconciliation suggestions MUST NOT change
paid status without an explicit admin action. Destructive operations MUST
provide confirmation and a recoverable path where practical.

### III. Secure by Default
Administrative actions MUST require authenticated access and MUST protect
state-changing requests against cross-site request forgery. Credentials,
session secrets, tokens, and personal player data MUST NOT be written to logs.
Production deployments MUST use configured secrets rather than development
fallbacks, and uploaded files MUST be validated, size-limited, and safely
processed.

### IV. Tested, Observable, and Verifiable
Every change that affects calculations, persistence, authentication, imports,
or user workflows MUST include focused regression coverage. Changes MUST be
validated with the narrowest useful automated checks plus a production-relevant
smoke test when runtime behavior is affected. Failures MUST be diagnosable via
structured logs and health checks without exposing sensitive data.

### V. Simple, Accessible, and Maintainable
The simplest design that satisfies the requirement MUST be preferred over
framework or abstraction-heavy solutions. Shared UI patterns MUST be reused
rather than recreated with template-specific inline styling. Interfaces MUST
support keyboard navigation, visible focus, readable contrast, responsive
layouts, and information that is not conveyed by color alone. Team views MUST
identify sides and player assignments clearly in text. Stats MUST use consistent
definitions across views, with labels or product guidance that make each metric
understandable. Code MUST be organized so domain logic can be tested
independently from HTTP and rendering.

### VI. Privacy and Scoped Sharing
Public views MUST expose only the player information needed for their purpose;
contact details, internal skill ratings, payment status, and admin controls
MUST remain private. A player payment-history share link MUST be read-only and
limited to that player's history, MUST NOT expose contact details or admin
controls, and MUST be revocable. Service-worker caches MUST contain only
intentionally public pages and assets, never authenticated or token-protected
views. These limits let players view useful information without exposing
unrelated personal or administrative data.

## Security and Operational Constraints

- The application MUST continue to support the documented Flask, SQLite, and
	server-rendered template architecture unless a feature specification justifies
	a change.
- SQLite foreign-key behavior, migrations, and deletion semantics MUST be
	explicit and tested before schema changes are deployed.
- Production configuration MUST define a strong `SECRET_KEY` and
	`ADMIN_PASSWORD` or an equivalent secure authentication mechanism.
- Backups MUST be taken before risky data or schema operations, and restore
	procedures MUST be documented and periodically verified.
- Dependencies MUST be kept to the smallest practical production set; optional
	OCR dependencies SHOULD be isolated when they materially affect deployment
	size or startup time.
- Player merges and deletions MUST preserve or explicitly reconcile attendance,
	team assignments, payment transactions, and share tokens.
- CSV and payment imports MUST enforce documented size and field limits.
	PayPal re-imports MUST be idempotent by transaction identity; unmatched
	transactions MUST remain reviewable, and suggested matches MUST NOT be
	treated as confirmed payments.
- Reminder notifications MUST respect the app-wide setting and browser
	permission. Offline caching MUST NOT include private admin or payment pages.

## Development Workflow and Quality Gates

- Non-trivial work MUST begin with a written specification or implementation
	plan that identifies affected routes, templates, data rules, and risks.
- Implementation tasks MUST be ordered by dependency and MUST identify their
	validation steps.
- A change MUST NOT be considered complete until focused tests, syntax checks,
	editor diagnostics, and `git diff --check` pass as applicable.
- UI changes MUST be checked at both desktop and mobile widths, including the
	primary matchday workflow and relevant empty, error, and loading states.
- Documentation MUST be updated when routes, workflows, configuration,
	deployment behavior, or user-facing terminology changes.
- Reviews MUST check constitution compliance, data integrity, security impact,
	accessibility, and whether the implementation introduces unnecessary
	complexity.

## Governance

This constitution governs feature specifications, plans, tasks, implementation,
and reviews for Wednesday Night FC. When another document conflicts with it,
the conflict MUST be resolved in favor of this constitution unless the
constitution is formally amended first.

Amendments MUST document the reason for change, affected principles, migration
or compatibility impact, and updated validation expectations. Amendments use
Semantic Versioning: MAJOR for incompatible governance changes or principle
removals, MINOR for new or materially expanded principles, and PATCH for
clarifications that do not change obligations. Every amendment MUST update the
version and last-amended date and MUST include a temporary sync impact report
for review. Amendments MUST be reviewed and approved by the project maintainer
before adoption.

Compliance MUST be reviewed during planning and before completion. Any
intentional exception MUST be recorded in the relevant plan or specification,
including its rationale, scope, owner, and an expiry or review condition.

**Version**: 1.2.0 | **Ratified**: TODO(RATIFICATION_DATE): confirm original adoption date | **Last Amended**: 2026-12-19
