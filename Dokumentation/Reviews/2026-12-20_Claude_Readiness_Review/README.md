# TimeLapse Pro — Independent Maturity & Readiness Review (Claude, 2026-12-20)

**Status:** Review artefact — read-only assessment, no changes made.
**Basis:** `main@2eeadaf` (2026-11-11), unmerged branches and open PRs as of 2026-12-20.
**Live GRC (PostgreSQL) was NOT accessible.** Nothing here is live status; the GRC remains authoritative.
**Public edition:** security-sensitive specifics are deliberately omitted and referenced by GRC ID or
generic category only. The full edition is held privately by the product owner.

Evidence classes: **S** source/CI on main · **B** unmerged branch/PR · **H** historical claim in HANDOVER_LOG ·
**L** current live evidence (none available) · **U** unverified/contradicted.

## 1. Verdict

| Scenario | Decision |
|---|---|
| Continue closed LAB on owner's own Edges | **GO, conditional** on two quick containment items (P0-2, P0-3) |
| Paid pilot, single customer, no customer logins | **NO-GO** until P0-0, P0-1, P0-2, P0-3, P0-5, P0-6, P0-7 are closed (est. 3–6 weeks) |
| Multi-customer, internet-facing production | **NO-GO** (realistically 10–14 weeks, wide uncertainty) |

Engineering quality is in many areas well above hobby level (signed artifacts, change tickets,
fail-closed updates, route-auth sweeps, security scanning, candid handovers). The main weakness is
**status truth**: merged code, deployed state and documentation have drifted apart.

## 2. Cross-cutting findings

1. **Stale status documents (S):** `00_START_HER` 2026-07-17, `PRIORITIZED_BACKLOG` 2026-07-10,
   risk/evidence registers July 2026, `GO_LIVE_CHECKLIST_v10` 2026-10-01; PAKKE header 2026-09-13.
2. **`main` idle since 2026-11-11.** December tracks (#327, #328, #329) are not registered in
   PAKKE_SPOR/HANDOVER on main (ADR-003 §14). #327 and #328 conflict with each other.
3. **Deployed artefacts not traceable to `main` (S/H):** at least one live service and one start
   script are not present on main.
4. **Security-relevant PRs unmerged for 2–3 months** (#246, #259, #297–#299). 26 open PRs in total.
5. **ADR-001 stalled:** `headend/main.py` at 17,549 lines against a ratchet ceiling of 17,550.
6. **Tests (S, run locally):** 1,781 passed, 11 skipped, 3 failed (root-environment artefacts, not
   product defects). 544 integration tests in 21 files are never run in CI; CI uses SQLite while
   production uses PostgreSQL (#301 open).
7. **A prior "Edge NO-GO review 2026-12-13" is referenced by #327/#328 but is not in the repository.**

## 3. Gap register

Effort in person-days (pd), ranges reflect uncertainty.

### P0 — blocks pilot/production

| ID | Gap | Evidence | Owner | Acceptance test | Effort |
|---|---|---|---|---|---|
| P0-0 | No live status snapshot; go/no-go cannot be signed | S | Owner + read-only agent | Read-only GRC/host snapshot stored as GRC evidence with SHA-256 | 0.5–1 |
| P0-1 | Current external exposure has no recorded go/no-go or risk acceptance; GO_LIVE contradicts reality | H/S | Owner | Signed GRC decision; external scan matches allowlist; live configs = repo; GO_LIVE rewritten | 1–2 |
| P0-2 | Unresolved credential finding (see GRC item, 2026-09-19) | H | Owner | GRC item closed with evidence | 0.25–0.5 |
| P0-3 | CI/CD trust-boundary review item (private details) | S | Owner | Setting verified; target architecture decided | 0.5 / 2–4 |
| P0-4 | Multi-tenant authorization model not yet enforced on main | S/B (#297–#299) | Claude + Codex review | Merged; tenant sweep test in CI; cross-tenant negative tests | 4–8 |
| P0-5 | Edge delivery-integrity defects from 2026-12-13 review; fixes unmerged and conflicting | B (#327, #328) | Owner/Codex | Review doc committed; one reconciled PR; 72 h power-cut/restart soak with 0 missing captures | 6–12 |
| P0-6 | Data-at-rest / unattended-boot protection gap (see GRC boot-storage finding) | H | Owner | Protection in place; cold-boot test healthy without console login | 4–10 |
| P0-7 | No database + image restore evidence (only code/docs restore tested) | H | Codex | Restore to fresh instance; row counts; image hash sample; measured RTO/RPO; off-site restore | 2–4 |

### P1 — reliable, supportable operation

| ID | Gap | Evidence | Acceptance test | Effort |
|---|---|---|---|---|
| P1-1 | Edge management/mTLS track unmerged; deployed parts not on main | B (#246, #259) | Merged or re-scoped; all live services traceable to main | 5–10 |
| P1-2 | Three inconsistent "online" thresholds; no planned-reboot ack | H/B (#310) | One connectivity model; no false alarm on planned reboot | 3–5 |
| P1-3 | Edge filesystem durability decisions pending | H (2026-11-03) | Decision recorded; power-cut test clean | 3–15 |
| P1-4 | `/api/health` is liveness only yet gates rollback; no external dead-man switch | S | Deep readiness endpoint; external heartbeat alerts < 10 min | 2–3 |
| P1-5 | Forward-only migrations; deploy does not reinstall dependencies | S | Expand/contract rule; locked dependency install + completeness gate; rollback rehearsal | 3–5 |
| P1-6 | CI ≠ production (SQLite; integration tier skipped) | S/B (#301) | Postgres CI; nightly integration tier | 2–4 |
| P1-7 | SIEM timestamp offset for some sources | H | ±1 s across three source types | 1–2 |
| P1-8 | Public repository contains operational inventory detail | S | Inventory moved to private storage; history decision recorded | 1–3 |
| P1-9 | Edge service/port allowlist and intrusion-protection findings | H | Allowlist matches; GRC items closed | 1 |
| P1-10 | Regulatory: CRA Art. 14 reporting (applies from 11 Sep 2026 if placed on market), GDPR DPIA/DPA, AI region verification | H | Role decided; reporting runbook; DPIA signed | 3–6 + legal |
| P1-11 | Manual admin-credential check (C-03); agent principal model 2/5 (M-05) | S | Recorded check; time-boxed, logged agent grants | 3–6 |
| P1-12 | Governance hygiene: PR backlog, unregistered tracks, ADR index missing ADR-0007 | S | Disposition per PR; register regenerated | 1–2 |

### P2 — maturity and customer experience
Customer onboarding/status page/SLA; release follow-ups from 2026-11-11; fleet version skew;
legacy cleanup; AI Act intended-use statement (Annex III dates now 2 Dec 2027); resume ADR-001
extraction and decide ADR-004/ADR-0007.

## 4. Staged roadmap

| Stage | Window | Content | Exit criterion |
|---|---|---|---|
| 0 Evidence & containment | Week 1 | P0-0–P0-3, commit NO-GO review | Live snapshot in GRC; containment closed or accepted |
| 1 Data integrity | Weeks 2–4 | P0-5, P0-7, P1-4, P1-2 | Zero-loss soak; restore evidence; external heartbeat |
| 2 Security boundaries | Weeks 4–8 | P0-4, P0-6, P1-1, P1-8, P1-9, P1-11 | Tenant tests green; data protected; live traceable to main |
| 3 Operability & compliance | Weeks 8–12 | P1-3, P1-5–P1-7, P1-10, P2-1 | Pilot go/no-go re-run against rewritten GO_LIVE |
| 4 Platform | From week 10 | PA adapter (§5), ADR-001, P2 | Adapter tests pass with PA absent |

Live-evidence collection: a read-only checklist (read-only DB transaction, no restarts, no secret
reads, redaction before sharing) is held in the private edition.

## 5. Design brief — optional Mission PA cockpit integration

**Principle:** each product stays fully operational, locally authoritative and independently secured
when PA is unreachable or absent.

**Existing interfaces (do not duplicate):** GRC register/dashboard, SIEM events/summary, ITIM
health/metrics/alerts, backup and update flow status, e-mail notifications, maintenance windows.
They are human-session APIs (JWT + RBAC + MFA); a pull integration would widen attack surface and
couple PA to internal schemas.

**Proposal: outbound, push-only, versioned status adapter (`mission.status/v1`).**
- Envelope: `product_id`, `instance_id`, `schema_version`, monotonic `seq`, `observed_at`,
  `produced_at`, `valid_until`, `kind` (health | grc_summary | security_summary | update_state |
  backup_state | maintenance), `status` ∈ {ok, degraded, failed, unknown, stale}, `severity`,
  `evidence_ref` (local id + hash only), Ed25519 signature with a per-product key.
- Data minimisation by default: counts and states only; no images, raw logs, PII, IPs or hostnames.
- Separate sidecar process, own OS user, read-only DB role on one dedicated export view; not in
  `main.py`.
- Product-initiated HTTPS, no new inbound port; transactional outbox, bounded, ordered replay,
  de-duplication by `(instance_id, seq)`.
- PA shows `stale` after TTL and `unknown` when nothing was received; never infers `ok` from
  silence (Framework Evidence Model: unknown ≠ false). The heartbeat doubles as external dead-man
  switch (P1-4).
- No command channel in v1. Future actions only via Mission Platform ADR-0002 action requests
  under a separate ADR.
- Local GRC stays authoritative; PA holds a timestamped projection (OP-001 §7).
- Prerequisites: P1-2 and P1-4 first.

**Acceptance tests:** PA absent for 72 h without product impact; bounded outbox with ordered replay
and no duplicates; tampered envelope rejected; `stale` after TTL; contract test fails on PII/IP
fields; no change in external port scan; killing the adapter does not affect Headend health.
**Effort:** contract ADR 1–2 pd; TimeLapse adapter 4–8 pd; PA side unknown.

## 6. Cross-product and Framework impact
- Generic contract belongs upstream (proposed Mission Platform ADR-0003); TimeLapse is the first
  reference adapter.
- Framework Finding candidates: derived status projection and staleness semantics; "a remote change
  must not remove its last management channel" (recorded 2026-11-10, not yet upstreamed); open
  Framework PR #245.
- `mission-pa` and `mission-resilience` were not readable; impact there is unverified and should be
  registered with an owner.

## 7. Limitations
No live access; PR #327/#328 descriptions not read (assessed from commits/tests); no independent
second reviewer. Effort estimates are planning ranges, not commitments.
