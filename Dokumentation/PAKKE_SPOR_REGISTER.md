# Pakke-/spor-register — åbne branches og PR'er på tværs af AI-sessioner

> **Fælles reviewrunde (historisk):** [Reviewpakke v1.0](PAKKE_GOVERNANCE_REVIEWPAKKE_2026-09.md) — fastlåst baseline, beslutningspunkter og fælles svarskabelon brugt frem til Peters accept af ADR-003 + §14 (2026-09-13). Se §Governance-afslutning nedenfor for den aktuelt gældende status.

**Formål:** supplement til `HANDOVER_LOG.md`. Handover-loggen er kronologisk og god til
"hvad skete der i denne opgave"; dette register er et **stående overblik** over hvilke
pakker (branches/PR'er) der er åbne *lige nu*, så ingen session — Claude, Codex, Kimi
eller Peter — starter et nyt spor uden at vide at et overlappende spor allerede findes,
og ingen glemt branch rådner uden at nogen bemærker det.

**Proces:** se `ADR/ADR-003-pakke-hygiejne-mod-legacy-branches.md` for reglen dette
register understøtter. Kort version: før du merger eller opdaterer en pakke, tjek denne
liste for overlap; efter merge, ret listen til.

**Sidst opdateret:** 2026-09-13 (Claude, efter Peters forespørgsel om #214/BEHIND-status; Kimi: tilføjet målt branch-sweep, se §Backlog; Claude igen: #159/#163/#214/#229 migreret til §14.6 fulde felter, rapporterede stashes/worktrees tilføjet, intern modsigelse om accept-status rettet; Claude igen (F2): stash-observation opdateret fra 3 til 5 efter Kimis nyere rapport; **Kimi senest (reconciliation-mandat 2026-09-13):** #229 lukket uden merge, #214 rebased til `bde560eb` (CLEAN, CI grøn), semantisk restanalyse af #163 og #159 udført — se de enkelte spor; **Claude (2026-09-14):** #239 (edge-terminal xterm.js) og #240 (Capability Register-forslag) registreret som fulde §14.6-spor efter et P1-fund i #240s egen adversarial review paapegede at de manglede)

---

## Åbne spor — fulde felter (§14.6)

Disse spor ændrer kode, sikkerhed eller den fælles governance-tekst og er derfor
**fulde spor** efter §14.6 — ikke lette spor. #229 er lukket 2026-09-13 (se nederst
i sektionen) og er ikke længere et åbent spor. Base/head-SHA'er er hentet frisk
2026-09-13T10:58Z; #214's SHA er opdateret efter rebase 2026-09-13T~15:10Z. SHA'er ældes med
tiden — se PR'en for den aktuelt gældende SHA, ikke kun tallet her.

### `chatgpt/fix-edge-manual-clock-20261226` — existing Edge local clock recovery repair (PR #269 follow-up, PR #332)

- **Mandate/session:** Peter, 2026-12-25/26, P0 repair of the existing iPhone/browser clock correction for technician login on Edge2; no new recovery capability. ChatGPT prepared the candidate (`df2f38b`, `ee58d83`); Claude completed it on the same branch 2026-12-26 on Peter's instruction (no new branch, no merge, no installation).
- **Scope/invariants:** Both existing clock setters use one helper. Temporarily stop only known running time daemons and verify automatic time is no longer active; set UTC, verify read-back, restart the original daemons and verify restoration. **New 2026-12-26:** the whole sequence runs under a cross-process `flock` on `/run/timelapse-time.lock`, shared with `edge/scripts/sync-time.sh`, so the 6-minute timer cannot step the clock, run `chronyd -q` or toggle chrony sources mid-correction. Busy/unusable lock → manual change refused before any mutation; busy lock → timer skips that run; symlinked lock path refused on both sides; missing `flock` binary keeps time sync available with a logged warning. `edge/utils/manual_clock.py` is registered as a root runtime file (root-owned after signed update; change restarts TOTP). Preserved: persistent boot/time-source configuration, GPS → optional NTP → Headend HTTPS order, MFA/TOTP login, anti-replay, rate limits and normal session handling.
- **Base/head:** `main@6bc476c8529be76a8aeccdc7d62578fe88dd8bc6`; head see PR #332 (code commit `eadc613`). Draft review only.
- **Reconciliation:** Original #269 merged and retained. 2026-12-26: all 210 remote heads listed; branches matching time/clock/TOTP/NTP/GPS plus #327/#328 checked for overlap on the touched files. Only #327/#328 touch `edge/agent.py`, in other regions; `git merge-tree` shows no conflict with either. Local interactive worktrees, live GRC records and deployment candidates were still not inspectable; reconcile before integration/installation.
- **Review/evidence (2026-12-26):** 30/30 targeted tests (12 existing command-model + 18 new lock/packaging tests), 3/3 repeat runs stable; 80/80 related suites as non-root; mutation check — removing the lock on either side fails 3 tests each. Full CI-equivalent suite: 1,818 passed, 11 skipped, 3 failed (the same three root-sandbox `bootstrap_cli_permission_fallback` failures as on main; not product defects). Actual Edge2 systemd/chrony/timedated behaviour, real iPhone clock recovery and subsequent normal login remain unverified.
- **Update 2026-12-26 12:00 (Peter GO, LAB only):** Live Edge2 revealed (a) `timedatectl` fails on the board's unreadable RTC → fixed with `busctl` + `date -u -s` (`c560cc0`); (b) root-executed code owned by `timelapse` → new first baseline step `code_ownership` (`91bdaf4`, `fddcfa2`); (c) Edge2 signing key `4adba2e0…` not enrolled at Headend (registered `1df8195a…` stale since 2026-08-06) → new finding, Peter accepted lab continuation. Signed tag `v2.9.1-lab.6` → artifact `TL-ART-20261226-fddcfa291722`; candidate #556 (Edge2) approved, #557 (Edge1) deliberately left pending.
- **Update 2026-12-26 12:25:** lab.6 rolled back on Edge2 (Python 3.10 vs `datetime.UTC`); fixed in `0120114` with a 3.10 CI guard. `v2.9.1-lab.7` → `TL-ART-20261226-012011400689`; #558 deployed on Edge2 (`post_restart_health_confirmed`); services, ownership, hashes and Headend time fallback verified live. #559 (Edge1) untouched.
- **Disposition:** Deployed in controlled Edge2 LAB test; not merged, not production. Runtime acceptance pending Peter's iPhone test.
- **Residual (not in scope, recorded):** `edge/totp_login_guard.py` and `edge/camera/service_stream.py` are also imported by the root TOTP service but are not in `management_runtime_paths` (same ownership/restart gap as fixed here for `manual_clock.py`). `set_manual_clock` runs synchronously and can block the TOTP request for up to ~30 s lock wait plus systemd/timedatectl timeouts.
- **Cross-repository/publication:** No additional impact identified; TimeLapse-specific Edge helper, callers, tests and this repo's register/handover only.
- **Next action / owner:** Peter/coordinator: independent review and CI on PR #332; then controlled Edge2 lab test under the existing gate (manual correction from iPhone while timer active, offline drift, re-sync, fresh normal login). No production GO.
- **Follow-up:** On actual test evidence, not polling alone.

### `claude/edge-dataloss-integrity-20261226` — konsolidering af #327 og #328 (Edge NO-GO/GO review 2026-12-13)

- **Mandat/session:** Peter, 2026-12-26 ("lad os få løst de fejl der er"). Claude samler de to parallelle Edge-spor til ét reviewbart spor. Ingen merge, ingen installation, Edge1 urørt.
- **Formål/scope:** Ingen ny kapabilitet. #327 (`1569100`, dataloss/kø) og #328 (`f43ff67`, image-integritet, provisionering, watchdog, holdbar rollback) flettes uændret ind på toppen af #332 (`7b5a9f0`), som Ubuntu 22.04-Edges kræver (Python 3.10). Begge kilde-PR'er bevares, indtil Peter beslutter disposition.
- **Konfliktløsning:** `edge/utils/database.py`: begge spor fjerner samme startup-UPDATE (fund 1). #327's `upload_retry_state` bevares, og de to noter flettes. `inject_edge_image.py` fletter rent med #333 (verificeret ved prøvefletning, 43/43 relaterede tests).
- **Testafstemning:** #327-testen stubber nu `mark_pending_app_update_awaiting_restart` og genskaber `sys.modules` efter indlæsning, fordi stubben `utils` uden pakke brød `utils.manual_clock`. Ordenskontrakten i `test_edge_release_contract.py` beskriver nu #328's holdbare rollback-rækkefølge; den gamle assertion fejlede også på #328 alene.
- **Evidens 2026-12-26:** fuld CI-ækvivalent suite 1.870 bestået / 11 skippet / 3 fejlet (de kendte root-sandbox-fejl i `bootstrap_cli_permission_fallback`, som består som non-root). Edge-suiterne bestod 78/78 på ægte CPython 3.10.20, og 3.10-import-smoke er OK. Head: `499e117` (se PR).
- **Mangler:** NO-GO review-dokumentet fra 2026-12-13 ligger ikke i repoet; fundnumrene (fund 1/10 m.fl.) er kun kendt fra kode og PR-tekst. Fuldt image-build og first-boot er ikke testet. Soak-test på Edge2 er ikke udført.
- **Soak-plan (Edge2, LAB, kræver Peters GO til signeret lab-tag):** 24–72 timer med kontinuerlig optagelse; 3 strømafbrydelser midt i upload; 2 genstarter af `timelapse-edge` under kø; mindst 2 timer offline til både Headend og kunde-SFTP; en strømafbrydelse under app-update (rollback-guard). Accept: billedoptælling Edge = Headend = SFTP-kvitteringer, 0 manglende, 0 dubletter, ingen sletning af ikke-leverede billeder, og rollback-guarden genstarter efter boot.
- **Disposition:** Draft. Erstatter #327/#328 først efter review og Peters beslutning. Merge-rækkefølge: #332 → #333 → dette spor.
- **Krydsrepo:** Ingen identificeret.

### `codex/headend-reboot-alert-integrity` — én planlagt reboot og sandfærdige SIEM-notifikationer

- **Mandat/session:** Codex, 2026-11-11, efter Peters konkrete reboot-relaterede CRITICAL/WARNING-alarmer og tidligere krav om alarmfri, annonceret Headend-reboot.
- **Formål/scope:** Fjern den konkurrerende macOS `pmset`-restart kl. 03:15, bevar det applikationsbevidste launchd-job kl. 03:00, installer den allerede udviklede 360-sekunders Headend→Edge-annonce, klassificér den præcise harmløse macOS `pre-reboot ... posix_spawn failed: 2`-signatur som audit-info i stedet for service-crash, og sikre at kun faktisk nyindsatte SIEM-events kan notificere. Ingen reboot udløses under leverancen.
- **Berørte domæner/kontrakter:** `headend/siem.py`, Headend maintenance-/post-boot-scripts og launchd-runtime. Availability-, alert-integrity- og operations-trust-boundaries.
- **Base/head:** PR #325 merged som `8a52f03b2c928dc52e0c8832e576da6db04a92e4`; deploy-checkout og kørende Headend er opdateret til denne revision.
- **Overlap/restdisposition:** Bygger på merged #318s Headend→Edge maintenance-annonce. PR #310 rører autoritativ connectivity-status i `headend/itim.py`, men ikke SIEM-ingest eller scripts; ingen kode her superseder dens statusmodel. Edge→Headend planlagt Edge-reboot/ack er fortsat et separat resthul og løses ikke med global suppression.
- **Live-evidens før rettelse:** `pmset -g sched` viste en separat daglig restart kl. 03:15 samtidig med launchd-jobbet kl. 03:00. `timelapse-post-reboot-verify` (RunAtLoad) startede 03:00:36 og 03:25:29 både 10. og 11. november, hvilket beviser to boots. Live maintenance-script fra 21. september manglede repoets 360-sekunders annonce-wait. SIEM-databasen havde kun én række for 03:00:05-eventen, mens Peter modtog samme hændelse flere gange; kodegennemgang viste at en enkelt ny event i en blandet batch gen-notificerede alle duplikater. Den gamle `pmset`-regel er fjernet live; `pmset -g sched` viser nu ingen planlagte pmset-genstarter.
- **Review/evidens:** 27 fokuserede SIEM/maintenance-tests samt shell-/Python-syntaks og diff-check består. Codex Security diff-scan `70c2c347-ec89-41d7-888e-2bb6d6826801` er completed med fuld scoped coverage og 0 fund; signaturmatch og DB-fejlklassifikation blev strammet under review.
- **Deployment/live-evidens:** Den gamle pmset-regel er væk; deploy-checkout er clean på merge-SHA; begge scripts matcher repoets hashes og er `root:wheel 755`; plists matcher repoet; kun Headend-servicen blev genstartet. Lokal/proxied health, separat tunnel-sshd, Edge1 heartbeat og reverse-tunnelport 2201 er grønne. Den eksakte støjklassifikation og negativ real-crash-kontrol består mod live deploy-koden.
- **Disposition:** Implementeret, merged og deployet. Ingen konkurrerende branch skal videreføre samme løsning. Kun den tidsbundne runtime-accept ved næste naturlige 03:00-kørsel står åben; der må ikke udløses et ekstra OS-reboot for at fremskynde den.
- **Næste handling:** Observer næste planlagte natlige reboot end-to-end: præcis én boot, 360-sekunders Edge-annonce, tunnel-retur, post-reboot PASS og ingen falske/replayede alarmer. Det separate Edge→Headend reboot-ack-spor forbliver åbent.
- **Blokeringsansvarlig:** Ingen for implementation/deployment; Codex/Peter for observation efter næste naturlige 03:00-vindue.
- **Opfølgning:** Efter næste 03:00-vindue.

### PR #321 — required Python runtime-reparation (`qrcode` + `websockets`)

- **Mandat/session:** ChatGPT diagnosticerede sporet 2026-11-10; Codex fortsætter 2026-11-11 efter Peters eksplicitte “Fiks det gerne”.
- **Formål/scope:** Genopret Edge1-serviceteknikerterminalen ved at isolere deklarerede, men manglende runtimepakker fra 20 almindelige Python-opgraderinger. Kandidat, signeret offline wheel-bundle og manuel godkendelse bevares som den eksisterende update-mekanisme; ingen løs online `pip install`.
- **Base/head:** PR #321 er merged 2026-11-11 som `8dcea572d19870fb6718b67faaccfd9a0622b1fe` efter rebase og grøn CI.
- **Overlap/restdisposition:** Genbruger det mergede required-missing-flow fra `claude/python-required-missing-20261004`, dependency-artifact-kæden og #314–#319s supersession/fresh-authorization. Docs-only `chatgpt/edge1-websocket-dependency-drift-20261110` er evidensinput og skal reconcileres efter integration, ikke blive en konkurrerende løsning. PR #239 vedrører terminalrendering og er ikke årsagen til den aktuelle WebSocket-upgrade-fejl.
- **Live-evidens:** Før fix havde Edge1 `uvicorn 0.52.4`/`fastapi 0.141.1`, men manglede `websockets`, `wsproto` og `qrcode`, selv om installeret `edge/requirements.txt` krævede `websockets>=12.0` og `qrcode>=7.4.0`. De brede #364/#374 blev superseded. #376 installerede kun `qrcode==8.2` + `websockets==17.4` fra signeret artifact `TL-PY-20261111-6c5f9174ce14`; begge importerer live. Efter separat TOTP-servicegenstart bestod en autentificeret TOTP → WebSocket → PTY/bash-session med markøroutput. Port 8443 lytter på `0.0.0.0`; agent, watchdog, TOTP-service og tunnel forblev aktive.
- **Test/security:** PR-review isolerer required-missing før rutineopgraderinger og gør partielle reparationsbundles fail-closed. Codex Security scan `a7abac12-b05e-4d04-baf7-983a90ba26be` fandt ét lavt exact-pin-identitetsfund i første version; rettet ved normaliseret pakkenavn og regressionsdækket. 71 fokuserede update/artifact/architecture-tests består med eksplicit isoleret SQLite.
- **Cross-repo/publication:** (2) ingen yderligere påvirkning fundet, evidensbaseret: mekanikken og den konkrete terminalcapability er TimeLapse-specifik. Den generiske capability-health-lære er allerede dækket af Mission Frameworks krav om observeret runtime-health og kræver ingen konkurrerende lokal regel.
- **Disposition:** Akut spor leveret og runtime-verificeret 2026-11-11. Docs-only driftsporet er absorberet som evidens; ingen konkurrerende løsning skal fortsætte. Edge2 og øvrige rutineopgraderinger var uden for installationen og er urørte.
- **Næste handling:** Separat opfølgning: requirements-completeness/capability-health efter app-release samt konvergens mellem terminal update-status og `resolution_reason` (#376 står `deployed`, men forklaringen er stale). Ingen af delene blokerer den reparerede terminal.
- **Blokeringsansvarlig:** Ingen for den akutte terminalreparation.
- **Opfølgning:** Lukket 2026-11-11; opfølgninger skal registreres som egne spor før implementation.

### `codex/edge-post-rollout-hardening` — permanent tidssync, root-ejerskab og stale update-autorisation

- **Mandat/session:** Codex, 2026-11-10, direkte fortsættelse af Peters "go" til den kontrollerede Edge1-release og krav om en rigtig, permanent løsning.
- **Formål/scope:** Luk tre live-fund fra rollout af #318: (1) timesync-timeren kørte, men kendte ikke den allerede provisionerede Headend-URL og kunne derfor ikke korrigere et driftet ur uden GPS; (2) det signerede artifact blev kopieret som `orangepi`, så root-watchdog-scriptet var skrivbart af en ikke-root bruger; (3) en inline sync-policy kunne stadig forsøges efter at den autoritative update-status var ændret, hvilket gav unødig backup/preflight på #361. Ingen reboot eller ny OS-installation indgår.
- **Berørte domæner/kontrakter:** `edge/scripts/sync-time.sh`, Edge artifact-installation/filrettigheder, update-policy freshness/authorization mellem `headend/edge_sync.py`, `headend/main.py` og `edge/agent.py`, image/release-kontrakter og tests. Security-, availability- og change-authorization trust boundaries.
- **Base/head:** `origin/main@a794fb51`; branch `codex/edge-post-rollout-hardening`, merged via PR #319 som `795a7c6d5a618746a7d963f296b457ef53d1cc32`; signeret tag `v2.9.1-lab.3`.
- **Overlap/restdisposition:** Bygger på merged #318. Åben #298 overlapper update-approval/authorization-domænet og skal rebaseres/genvalidere mod freshness-gaten. #253/#274 bevares som tunnel-/SSH-spor. Ingen af deres rester erstattes. Historisk timesync-arbejde og image-builder-kontrakter genbruges frem for et nyt parallelt subsystem.
- **Live-evidens:** Først blev #358 VERIFIED/deployed på Edge1 og afdækkede de tre fund. Den permanente release er derefter installeret som update #367/artifact `TL-ART-20261110-795a7c6d5a61` og rapporteret `VERIFIED efter komplet startup`; agent, watchdog og reverse-tunnel er aktive med 0 restarts, og inventory/update-report/sync returnerer HTTP 200. Første post-release capture fra Nikon Z30 bestod quality (`blur=725.0`, `brightness=102.4`) og uploadede som capture `59729` med HTTP 200. Fordi lab.2-installeren installerede sin egen afløser, blev scripts-træet én gang normaliseret live; read-back viser parent og alle filer root-ejede. Bootstrap-baseret Headend-tid bestod en isoleret root-test uden GPS/chrony (`forskel: 0s`), den midlertidige Cloudflare-kilde er fjernet, og næste automatiske timerkørsel gennemførte/genplanlagde korrekt. #361 nåede tidligere backup/preflight fra stale policy, men installerede intet; #361/#362/#364 er ikke godkendt af dette spor. Produktions-defaults er eksplicit `manual` for alle seks update-kategorier.
- **Evidens:** 77 målrettede tests består. Bred suite: 1770 passed, 5 miljø-skips; architecture-ratchet-fejlen blev rettet uden baseline-løft, og de fire GPG-fejl skyldtes macOS' lange tempsti og består 5/5 med `TMPDIR=/tmp`. Endelig gate på 51/51 (architecture, GPG, freshness, policy, release) består. Codex Security scan `9bfa43f4-9e48-400c-98d6-02a5608aad15` gennemgik trust boundaries; én parent-directory-risiko blev fundet og lukket under review, ingen resterende reportable fund.
- **Disposition:** integreret og runtime-verificeret på Edge1. Edge2-kandidat #366 forbliver urørt/pending og er ikke implicit autoriseret af Edge1-resultatet. Åben #298 skal fortsat rebaseres/genvalidere mod den nu mergede freshness-/policy-kontrakt; #253/#274 bevares.
- **Cross-repo/publication:** (2) ingen yderligere påvirkning fundet, evidensbaseret: implementeringen er TimeLapse-specifik Edge/Headend release- og tidsmekanik. Den generiske sidste-management-kanal-invariant forbliver registreret i det separate recovery-spor nedenfor til upstream-disposition.
- **Næste handling:** Planlæg en eventuel Edge1-reboot som en separat, eksplicit autoriseret handling med preflight og observeret management-recovery; godkend ikke #366 automatisk.
- **Blokeringsansvarlig:** Ingen for #319; Peter/Codex for separat reboot- og Edge2-beslutning.
- **Opfølgning:** Før Edge1 reboot eller Edge2-release.

### `codex/edge-management-recovery` — fail-safe genopretning af Edge-agent og management-tunnel

- **Mandat/session:** Codex, 2026-11-10, efter Peters eksplicitte krav om en permanent løsning på tabet af Edge1-adgang, da `timelapse-edge.service` blev stoppet via den eneste aktive management-kanal.
- **Formål/scope:** Gør den uafhængige Edge-watchdog ansvarlig for at genstarte en manuelt stoppet/inaktiv agent; tillad kun bevidst stop via et kort, udløbende maintenance-hold; hold watchdoggens systemd-livscyklus uafhængig af agenten. Headend annoncerer desuden sit planlagte reboot-vindue gennem den autentificerede sync, så Edge hverken genererer connectivity-alarmstøj eller power-cycler modemmet under den forventede afbrydelse. Verificér recovery, tunnel-retur og automatisk udløb før levering/deploy.
- **Reboot-reconciliation 2026-11-11:** Headend→Edge-annonce er leveret. Edge→Headend er et verificeret resthul: `timelapse_nightly_reboot.py` rebooter efter lokale gates uden først at annoncere et device-scoped, udløbende maintenance-vindue og modtage Headend-ack. Headend kan derfor stadig alarmere på et planlagt Edge-reboot. Resten må implementeres som et separat, autentificeret availability-spor og reconcileres med PR #310 (`fix/headend-connectivity-freshness`), som etablerer den autoritative connectivity-status; ingen global alarm-suppression og ingen tavs ændring i viewport-sporet.
- **Berørte domæner/kontrakter:** `edge/scripts/watchdog.sh`, `edge/scripts/timelapse-watchdog.service`, nyt tidsbegrænset maintenance-control-script, `headend/maintenance_window.py`, `headend/edge_sync.py`, Edge sync/connection-monitorering, natligt reboot-script, Edge image/release-kontrakter og relevante tests. Availability- og management trust boundary.
- **Base/head:** `origin/main@33fde472`; PR #318, head `3bac54bc`; branch `codex/edge-management-recovery`; isoleret worktree. PR er mergebar og CI-grøn.
- **Overlap/restdisposition:** PR #253 (`codex/edge-network-tunnel-health`) har nyttig, umerget tunnel-health/stale-tunnel-funktionalitet og bevares som separat spor; denne leverance erstatter ikke dens UI/Headend-verifikation. PR #274 er et docs-only SSH-adgangsdesign og ændres ikke. Historisk PR #163 rører watchdog/update-health, men dens rester er stabilitetsvindue + Headend-sweeper, ikke manuel-stop recovery; de bevares i registeret.
- **Evidens:** Edge1 port 2201 svarer igen; `timelapse-edge.service` er `active/enabled` med `Restart=always`; `timelapse-watchdog.service` er `enabled` og kører med `Restart=always`. Før ændringen loggede `watchdog.sh` kun “systemd will handle restart” og kaldte aldrig `systemctl start`. Kandidaten kører den rigtige shell-recovery mod fake systemctl og verificerer aktiv service; 116 målrettede + 56 bredere kontrakt/arkitektur-tests samt den fulde lokale CI-suite (1769 passed, 5 miljøbetinget skipped) består. GitHub CI run `42835757918` er grøn. Codex Security diff-scan `0ed96274-8a1a-4739-aca3-d1c6f2a5f7b3`: complete, 0 resterende fund.
- **Cross-repo/publication:** TimeLapse-mekanikken er lokal. Den generiske invariant “fjernændring må ikke fjerne sidste management/control-kanal uden uafhængig, tidsbegrænset, observerbar recovery” blev ikke fundet i cached OP-001 og er en upstream Mission Framework/Platform Finding-kandidat. Holdes eksplicit åben i dette spor til live-bevis og Peters disposition; ejer Codex/Peter.
- **Næste handling:** Merge PR #318 og byg en signeret release. Første kontrollerede runtime-test må først udføres efter read-back af installeret watchdog/script/unit; observer agent + tunnel-retur, capture/upload og derefter kort maintenance-hold/udløb.
- **Blokeringsansvarlig:** Codex aktivt spor.
- **Opfølgning:** Efter PR/CI og efter observeret Edge1 runtime-recovery.

### `codex/fix-update-terminal-and-apt-cache` — terminal update-status + Edge offline-APT cache

- **Mandat/session:** Codex, 2026-11-10, som fortsættelse af Peters ønske om at få update-flowet sikkert end-to-end før præsentationen.
- **Formål/scope:** Lukke to live-fund efter merged/deployet #316: APT 2.8 gav stadig dpkg et relativt percent-encoded cache-navn, og en sen Edge-rapport kunne genåbne en superseded kandidat og udløse et nyt forsøg.
- **Berørte domæner/kontrakter:** `headend/tools/fetch_os_bundle.py`, `headend/main.py`, generator-/livscyklustests samt update-flowets offline- og change-ticket trust boundaries.
- **Base/head:** `origin/main@5d2092ae`; branch `codex/fix-update-terminal-and-apt-cache`; PR oprettes efter test/review.
- **Overlap/restdisposition:** Bygger direkte oven på merged #314/#315/#316. #351, #353 og #354 er fejlede/superseded historiske forsøg og må ikke genbruges; #352 er en separat manuel funktionel OS-kandidat og forbliver urørt. Åben #298 rører det tilstødende update-approval-domæne samt `main.py`/livscyklustests, men ikke de ændrede `get_update_policy`/`report_update`/bundle-generatorfunktioner; dens fremtidige integration skal rebaseres og genvalidere de fælles authorization-tests mod denne leverance.
- **Evidens:** Generatoren forudfylder nu den isolerede APT-cache med APTs kanoniske `package_version_arch.deb`-navn efter validering af metadata. Edge-policy kræver seneste godkendte, artifact-bundne change ticket; sene rapporter kan ikke ændre `superseded`/`rejected`. 24 generator/validator-tests (1 valgfri fixture skipped) og 33 isolerede Headend-livscyklustests består; ingen pakker installeret i denne validering.
- **Næste handling:** Sikkerhedsreview, PR/CI/merge og Headend-deploy; start derefter Edge1-agenten lokalt, verificér at de gamle kandidater forbliver terminale, og opret først da et frisk artifact/kandidat med fuld runtime-observation.
- **Blokeringsansvarlig:** Codex aktivt spor.
- **Opfølgning:** Efter merge og efter live postflight.

### #214 — `claude/globalconfig-parallel-load`

- **Mandat/session:** Claude (oprindelig forfatter). Rebase udført af Kimi 2026-09-13 under Peters mandat.
- **Formål/scope:** Fjern unødig sekventiel netværkstur i `GlobalConfigPage.tsx::loadBase()` — samme waterfall-mønster som #213 (UsersPage).
- **Berørte domæner/kontrakter:** `timelapse-ui/src/pages/GlobalConfigPage.tsx` (frontend). Ingen kendt overlap med andre åbne spor.
- **Base/head:** PR #214, head **`bde560eb0c0922e631d997edfb8284f6af4464e1`** (rebased af Kimi 2026-09-13T~15:10Z på main `ebd98fff`, force-with-lease), base `main`. Efter rebase: `mergeStateStatus=CLEAN`, `mergeable=MERGEABLE`.
- **Overlap/restdisposition:** Ingen overlappende pakke rører samme fil (verificeret ved diff mod main). Intet restkrav udestår.
- **Seneste verificerede aktivitet/evidens:** Rebase 2026-09-13 uden konflikter; lokal `npm run build` (tsc + vite) bestået efter rebase; CI efter push: Python Syntax Check SUCCESS, Web UI Build Check SUCCESS. Ændringen verificeret læst: `api('/api/admin/users')` flyttet ind i det eksisterende `Promise.all` med bevaret `.catch(() => [])` — samme fejlsemantik, blot parallel.
- **Næste handling:** Klar til Peters merge-beslutning. Ingen yderligere teknisk blokering.
- **Blokeringsansvarlig:** Ingen aktiv blokering — afventer Peters merge-godkendelse.
- **Opfølgning:** Ved merge.

### #163 — `codex/edge-post-restart-health-handshake`

- **Mandat/session:** Ingen aktiv udfører bekræftet. Oprindeligt Codex (branch oprettet 2026-08-30). Claude har leveret en PR-kommentar med konfliktanalyse, ikke kodeintegration.
- **Formål/scope:** Post-restart health-stabilitetsvindue for app-updates + Headend-sweeper der markerer hængende post-restart-handshakes som `failed`/`blocked`.
- **Berørte domæner/kontrakter:** `edge/agent.py`, `edge/update_lifecycle.py`, `edge/scripts/watchdog.sh`, `headend/main.py`, `headend/services/post_restart_health.py`.
- **Base/head:** PR #163, head `4c0cfba268da35af3b213a1a628ffb5d40cfdfa3`, base `main`. Ved hentning 2026-09-13T10:58Z: `mergeStateStatus=DIRTY`, `mergeable=CONFLICTING`.
- **Overlap/restdisposition:** Main har selvstændigt videreudviklet samme kodeområde under andre navne (`mark_pending_app_update_health_confirmed`/`awaiting_restart_health` i `edge/update_lifecycle.py`, verificeret ved `git merge-tree`). **Semantisk restanalyse udført af Kimi 2026-09-13** (i eksisterende clean worktree `timelapse-pro-edge-health-handshake`, head `4c0cfba2`): Branchens kerne er (a) **stabilitetsvindue** — `record_pending_app_update_health_probe(stability_s)` kræver at edge rapporterer sundhed *kontinuerligt i et konfigurerbart antal sekunder* efter restart, ikke kun én bekræftelse; (b) **Headend-sweeper** `sweep_stale_post_restart_update_handshakes()` i ny fil `headend/services/post_restart_health.py` der markerer hængende handshakes `failed`/`blocked` efter timeout (1800s). **Ingen af delene findes på main** (verificeret: filen findes ikke; `grep` efter `stability_s`/`consecutive`/sweep-logik i main's `edge/update_lifecycle.py` og `headend/` giver intet). Main's eksisterende `mark_pending_app_update_health_confirmed` er et engangs-flag, ikke et stabilitetsvindue. **Reelt konfliktområde ved integration:** `edge/agent.py` (main refaktoreret), `headend/main.py` (main modulariseret), `headend/tests/test_update_lifecycle.py`, HANDOVER_LOG. **Korrekt integration kræver:** genimplementering af stabilitetsvindue + sweeper mod aktuel main-struktur (ikke blot rebase), herunder at sweeperen registreres i main's nuværende service-/routeropbygning, samt gentest.
- **Seneste verificerede aktivitet/evidens:** PR-kommentar med konfliktanalyse, 2026-09-13. Kimi semantisk restanalyse 2026-09-13 (se Overlap/restdisposition). Ingen ny commit på branchen siden 2026-08-30.
- **Næste handling:** Peters beslutning om ønsket funktionalitet; derefter genimplementering (ikke blot rebase) mod aktuel main + gentest, før merge/deploy. Sporet som R03 i `Pakke_Governance_Review_2026-09/DISPOSITION.md`.
- **Blokeringsansvarlig:** Udfører ikke bekræftet — afventer eksplicit overdragelse (§14.5). Ingen automatisk tildeling til seneste forfatter.
- **Opfølgning:** Før første merge/deploy fra sporet.

### #159 — `codex/fix-capture-time-and-edge2-evidence`

- **Mandat/session:** Ingen aktiv udfører bekræftet. Oprindeligt Codex (branch oprettet 2026-08-29). Claude har leveret en PR-kommentar med konfliktanalyse, ikke kodeintegration.
- **Formål/scope:** Eksplicitte lokal-/UTC-/tidszonefelter fra capture-liste- og timeline-API'et, så thumbnail-tidsstempler ikke afhænger af browserens tidszonegæt.
- **Berørte domæner/kontrakter:** `headend/main.py`, `headend/capture_api_helpers.py` (ny, ren tilføjelse — ingen konflikt), `timelapse-ui/src/pages/DevicePage.tsx`, `timelapse-ui/src/components/CaptureThumbnailCard.tsx`, `timelapse-ui/src/lib/captureTime.ts`, `timelapse-ui/src/types/index.ts`.
- **Base/head:** PR #159, head `eaa0289267f67edd734a7aa28ea18380d4afd0e8`, base `main`. Ved hentning 2026-09-13T10:58Z: `mergeStateStatus=DIRTY`, `mergeable=CONFLICTING`.
- **Overlap/restdisposition:** `DevicePage.tsx`/`CaptureThumbnailCard.tsx` er ændret uafhængigt på main af senere lightbox-/prefetch-arbejde. **Semantisk restanalyse udført af Kimi 2026-09-13:** Branchens kerne — felterne `captured_at_local` / `captured_at_utc` / `captured_at_timezone` i capture-liste- og timeline-API'et — findes **ikke** i main's API-svar (verificeret: 0 forekomster i `headend/main.py` på main; kun `headend/importer.py:229` har en lignende `_to_local`-linje i import-stien, ikke i API-svaret). `headend/capture_api_helpers.py` og `timelapse-ui/src/lib/captureTime.ts` findes ikke på main. Merge-test mod main: auto-merge lykkes for `requirements.txt`, `CaptureThumbnailCard.tsx`, `DevicePage.tsx`, `types/index.ts`; **konflikt kun i `headend/main.py`** (modularisering) og HANDOVER_LOG (kronologisk, triviel). **Korrekt integration kræver:** genplacering af API-felterne i main's modulariserede struktur (formentlig capture-relateret modul), ikke blot konfliktløsning, plus gentest af kontrakttesten `test_capture_time_metadata_contract.py` mod main.
- **Seneste verificerede aktivitet/evidens:** PR-kommentar med konfliktanalyse, 2026-09-13. Kimi semantisk restanalyse 2026-09-13 (se Overlap/restdisposition). Ingen ny commit på branchen siden 2026-08-29.
- **Næste handling:** Peters beslutning om ønsket funktionalitet; derefter genimplementering mod main's modulariserede struktur + gentest, før merge/deploy. Sporet som R03 i `Pakke_Governance_Review_2026-09/DISPOSITION.md`.
- **Blokeringsansvarlig:** Udfører ikke bekræftet — afventer eksplicit overdragelse (§14.5).
- **Opfølgning:** Før første merge/deploy fra sporet.

### #229 — `claude/pakke-hygiejne-adr` — **LUKKET 2026-09-13**

- **Status:** Lukket uden merge af Kimi 2026-09-13 under Peters mandat, efter verifikation mod aktuel main (`ebd98fff`): PR'ens 4 filer (00_START_HER, ADR-003, ADR/README, register) findes alle på main i videreudviklet form via #230→#231→#232. Kerneindhold spot-tjekket til stede (pakke-hygiejne, overhalet-og-arkiveret, Åbne spor; ADR-003 Accepted). Lukkekommentar på PR'en refererer #232 som erstatning.
- **Rest:** Ingen. Branchen `claude/pakke-hygiejne-adr` **slettes ikke** her — oprydning følger den samlede R04-triage (§14.4). PR-lukningen bevarer GitHub's `refs/pull/229/head` som recovery-reference.

### Rapporterede, ikke-verificerede lokale tilstande

Disse er reconciliation-input fra andre sessioner, **ikke** verificeret af denne leverance,
og ikke inspiceret eller ændret her (jf. scope-grænsen "ingen branch-/worktree-/stash-sletning
eller -undersøgelse i denne opgave):

- **Kimi rapporterer 5 delte, lokale stashes** i det fælles repository (nyere observation,
  afløser den tidligere rapport om 3 — ikke undersøgt her, og GitHub kan ikke verificere
  lokal stash-state):
  `stash@{0}` "codex preserve generated source inventory", `stash@{1}` "PR #92 edge
  image-deletion rebuild", `stash@{2}` "pre-headend-deploy-cmdb-main-duplicate-20260824",
  `stash@{3}` "edge-terminal-renderer safety backup", `stash@{4}` "wp4-in-progress".
  Status: **Kimi-reported / local verification pending** — fremstilles ikke som verificeret
  repository-state. `stash@{3}` er nu read-only inspiceret (ikke poppet/droppet) i forbindelse
  med shell-endpoint-assessmenten nedenfor: dens eneste berøring af `edge/scripts/totp-service.py`
  er en urelateret kosmetisk UI-tekstændring, ikke relevant for shell-sikkerhedsspørgsmålet.
- **Claude rapporterer yderligere lokale worktrees** på maskinen ud over dem der er i aktivt
  brug i denne governance-leverance (fx flere `timelapse-pro-*`-mapper knyttet til ældre
  Codex-spor). Deres clean/uncommitted-tilstand er ikke undersøgt. Status: **reported /
  local verification pending**.

Ingen af disse må antages tomme, forældede eller sikre at fjerne, før en session med
mandat til det faktisk har inspiceret dem.

## Reserverede/planlagte spor (ikke startet endnu — nævnt i eksisterende dokumentation)

| Emne | Reference | Status |
|---|---|---|
| ADR-002 — payload-pakkeformat, signering, proces-sandbox, control/data-plane-kontrakter | Nævnt i `ADR-001` §Afgrænsning, `Claude_QA_Review_2026-07-17.md`, `HANDOVER_LOG.md` (flere entries) | Uskrevet. Start ikke en branch under navnet "ADR-002" uden at have læst disse referencer først. |

## Backlog — historisk oprydning (ikke del af denne ADR's proces, men samme bekymring)

Ved den oprindelige forespørgsel blev **127 remote branches** rapporteret uden en bevaret, frosset population. Det er en historisk kontekst-observation, ikke et verificeret beslutningsgrundlag. De senere bevarede populationer er 122 og 123 reelle branches; deres indbyrdes forskel er dokumenteret nedenfor. Forskellen til 127 kan ikke rekonstrueres præcist uden den oprindelige råliste og må ikke tilskrives bestemte mutationer som bevist. De tre oprindelige PR'er blev kun indledningsvist screenet.

### Branchscreening med bevaret population

Aktuelt evidenssæt: [BRANCH_SCREENING.json](Pakke_Governance_Review_2026-09/BRANCH_SCREENING.json) og [rå remote-refs](Pakke_Governance_Review_2026-09/BRANCH_REFS_FROSSET.tsv). Metode og reproduktion findes i [dispositionspakken](Pakke_Governance_Review_2026-09/DISPOSITION.md).

Codex-observation `2026-09-13T08:45:40.420260+00:00`, base `13a0d3b3af67a36adf9115d0911aaf2a687bca15`: **123** remote branches ekskl. main = **13** ancestry-merged + **110** ikke-ancestry-merged; de 110 = **51** uden plus-markerede patches + **59** med plus-markerede patches. Alle summer kontrolleret. Hver post indeholder head/base-SHA og rå git-cherry-output. Ingen af kategorierne er sletteautorisation eller semantisk triage.

Historisk korrektion: de tidligere 127/112/57/56-tal er trukket tilbage som uafklaret population. [Kimis originale evidensbilag fra 499d266d](Pakke_Governance_Review_2026-09/KIMI_EVIDENS_ORIGINAL.md) er nu bevaret uændret med checksum. Dets 124 refs omfatter main og et HEAD-alias `origin`. Når begge udelades, er den reelle population **122 = 13 ancestry-merged + 109 øvrige; 109 = 51 plusfri + 58 med restpatches**. Refantal, klassifikationsantal, SHA-sammenhæng og summer er kontrolleret mod bilaget; den historiske kommandokørsel er ikke rekonstrueret ud fra hukommelse.

Sammenligning af de to bevarede populationer viser præcis én tilføjelse i Codex' senere måling: `origin/kimi/review-pakke-governance-20260913`. Ingen fælles head-SHA'er har ændret sig, og ingen refs fra Kimis reelle population mangler. Dermed er forskellen 122/123 og 58/59 forklaret ved konkrete data. Det er populations-/konsistenskontrol, ikke semantisk triage eller sikker sletning.

`git cherry` sammenligner individuelle patch-ID'er. Aggregate squash-merges, merge-commits og semantisk ækvivalens kræver særskilt review. Ved gentagelse klassificeres de gemte SHA'er, ikke levende branchnavne. En ny remote-liste er en ny observation.

Kimi har rapporteret syv remote-branchsletninger; originalrapporten bevares. Ingen branch er slettet i denne review-/slutkandidatrunde.

### Resterende oprydning

- [ ] Genoptæl og triagér branches med uabsorberede patches én for én (ADR-003-processen:
      overhalet-med-begrundelse / rebase-og-merge / afventer Peter). Prioritér nyeste først.
- [ ] Revurder kandidater med patch-ækvivalens. Før eventuel oprydning: afklar restindhold, aktive ejere/worktrees, uncommitted/untracked data, release/rollback-afhængigheder og holdbar recovery-reference. Ingen automatisk sletning.
- [ ] Efter sweep: opdatér denne sektion med resultat, eller fjern den hvis sweepen er
      udført og ikke fandt yderligere glemt arbejde.

## Hvordan du bruger dette register

**Før du starter en ny pakke:** tjek om noget i "Åbne spor" allerede rører de filer/det
domæne du er ved at gå i gang med. Hvis ja — læs den PR/branch, afgør om dit arbejde
supplerer, erstatter eller er redundant med det, og sig det til Peter hvis det er uklart.

**Før du merger eller opdaterer en pakke til at følge main:** tjek at intet i "Åbne spor"
bliver overskrevet af din merge uden at være taget stilling til. Se `ADR-003` for den
fulde proces.

**Efter en merge:** flyt den mergede pakke ud af "Åbne spor". Hvis dit arbejde gør et
andet åbent spor helt eller delvist overflødigt, noter det i sporets række (ikke bare
tavshed) og giv besked i `HANDOVER_LOG.md`.


## Fælles drift af registeret

Følg [samarbejdsmodellen §14](SAMARBEJDSMODEL_PETER_CLAUDE_CODEX_v1.md#14-bindende-regel-for-pakker-spor-og-reconciliation). Registeret er et dateret koordineringsindeks, ikke en distribueret lås eller erstatning for Git/GitHub, GRC og CMDB. Skriv altid PR # eller update #; numrene er forskellige identiteter.

Hver aktiv post kræver session/ejer, formål/domæne, base/head-SHA, relationer/overlap, restkrav og disposition, test-/runtimebevis, næste handling, blokeringens ansvarlige og dateret opfølgning. Status skelner registreret, aktiv, afventer reconciliation, blokeret, integreret, verificeret og overhalet-og-arkiveret. Ukendt ejerskab er en afklaringsopgave, ikke accepteret permanent tilstand. En forældet dato giver ikke ret til at overtage en andens arbejdsmappe.

**Tilføjet 2026-09-16 (Governance Propagation-integration, jf. §16.10 og OP-001 Step 7):** et fuldt spor (§14.6) for en consequential ændring kræver desuden et **cross-repo/website-paavirkning**-felt, med præcis ét af tre reviewbare svar (ingen bar afkrydsning):
1. **Identificeret + propageret** — berørte mål (repo/artefakt/publikation) navngivet, og opdateringen dér udført/verificeret; henvis til den konkrete ændring.
2. **Ingen paavirkning fundet, evidensbaseret** — den negative konklusion er understøttet (jf. OP-001 Step 7's evidensstandard: Verified/Derived, ikke Assumed), ikke en antagelse; angiv hvad der blev tjekket.
3. **Uafklaret gab** — henvis til en Mission Framework Finding (fx `FF-TLP-0001`) eller et navngivet opfølgningspunkt i dette register, med ejer og disposition.

Feltet gælder fremadrettet fra denne dato og ved næste substantielle review ELLER HANDLING paa et
eksisterende spor — **"handling" inkluderer eksplicit merge, lukning, genoptagelse af implementering,
eller enhver anden disposition af sporet, ikke kun en formel skriftlig gennemgang.** Et spor der blot
staar og venter paa Peters merge-beslutning (fx #214, som pt. ikke har feltet) skal faa feltet udfyldt
**som en del af** den handling der merger/afslutter det — merge alene, uden at udfylde feltet foerst,
er en bypass af denne regel, ikke en undtagelse fra den. Eksisterende åbne spor (#214/#163/#159
nedenfor) er **ikke** baglæns udfyldt med dette felt alene for fuldstændighedens skyld; det tilføjes
naar sporet alligevel revideres ELLER der handles paa det.

| Spor | Koordinationsansvar | Næste handling / blokering | Opfølgning |
|---|---|---|---|
| `codex/edge2-focus-retest-20261014` — Edge2 Z30 manuel fokus: LAB + lokal servicetekniker-CLI/GUI | **Ejer:** Codex, 2026-10-14; Peters mandat: "fikse, og prøve igen" på fysisk Edge2. **Base:** `origin/main` `04d0a524df249cb26e5b8fd64f6b57e025943fff`; Edge2 rapporterede tidligere `650f954…`. **Scope/kontrakter:** bevar Z30 fokuslås (`liveviewaffocus` MF, `d0cd=1`) og ServicePlatform-audit/least-privilege; ret kun (a) ikke-interaktiv root-CLI, der ikke startede sin eksisterende auditerede lokale session, og (b) Z30-manualfokussekvensen til MF → live view → drive → live view off i ét gphoto2-kald. **Overlap/reconciliation:** genbruger, erstatter ikke, historiske `claude/z30-focus-lock-20261002` (`5a86ba83`), `claude/edge-cli-relay-menu-20261003` og den mergete LAB-start-progression; `git log --all` og åbne PR'er kontrolleret 2026-10-14 — ingen aktiv PR rører disse filer. Urelaterede dirty docs bevares. **Disposition:** aktiv lokal rettelse, endnu ikke merget/released/installeret. **Bevis:** reproduceret Edge2: LAB-autofokus OK, `focus_drive=500` fejlede; 88 målrettede tests grønne (en separat LAB-starttest blokeres af eksisterende lokal manglende `headend.ai.model_results`, ikke af rettelsen). **Cross-repo/website-påvirkning:** (2) ingen påvirkning fundet, evidensbaseret: ændringen er Edge-gphoto/ServicePlatform/tekniker-CLI; `rg` i lokal Mission Framework-cache og TimeLapse UI fandt ingen eksternt/publiceret kontrakt, der beskriver disse interne kommandoer. | Byg/godkend den kontrollerede Edge-update fra det verificerede commit og observer Edge2 runtime; derefter retest LAB-manualfokus samt lokal TOTP-GUI og `sudo`-CLI. **Blokering:** release-/installationsautoritet og signeret artifact; ingen direkte kopiering til Edge2. | 2026-10-14 |
| `codex/fix-os-offline-absolute` — APT 2.8 absolutte lokale `.deb`-stier | **Ejer:** Codex, 2026-11-10; Peters mandat: få update-flowet til at virke sikkert end-to-end før præsentation. **Base:** `origin/main` `b56a61f6` (PR #314 merged). **Scope/kontrakter:** OS-bundle-generator og regressionstest; ingen ændring af godkendelses-, signatur- eller `--no-download`-gates. **Overlap/reconciliation:** åbne PR'er og `git log --all -- headend/tools/fetch_os_bundle.py edge/agent.py` kontrolleret; ingen åben PR rører generatoren. Fejlen blev observeret live på Edge1 update #351: APT afviste det midlertidige file-index' relative `Filename` før pakkeinstallation. **Restdisposition:** erstat kun det skrøbelige midlertidige index med absolutte stier til alle signerede bundle-filer; bevar atomisk APT-transaktion, versionsverifikation og fail-closed offlinekrav. **Cross-repo/website-påvirkning:** (2) ingen påvirkning fundet, evidensbaseret: rettelsen er TimeLapse-specifik artifact-installation; lokal Mission Framework-cache og åbne spor indeholder ingen generisk/publiceret kontrakt for APT-kommandoen. | Målrettede tests, security review, PR/merge, deploy Headend-generatoren, generér nyt artifact og observer én kontrolleret Edge1-runtime. #352 forbliver pending. | 2026-11-10 |
| `codex/update-blocked-queue-reconciliation` / PR #314 — update-køens kandidat/artifact-livscyklus og frisk Headend-inventory | **Ejer:** Codex, 2026-11-10; Peters mandat: forklar og løs de mange gentagne “blokeret”-poster. **Base:** `origin/main` `1e8b4bbc`; merged som `b56a61f6`. **Scope/kontrakter:** `headend/main.py`, update-governance-tests, macOS node-agent-installation og update-statussemantik. **Overlap/reconciliation:** PR #298 blev analyseret og skal rebaseres mod #314; gamle signerede artifacts/tickets bevares som auditspor, men ændrede kandidater genbruger dem ikke. **Runtime:** Headend kører fra ren deploy-checkout på merged commit; Mac node-agent er repareret og frisk inventory modtaget. Reconciliation skabte aktuelle kandidater #346–#352. #351 nåede sikkert frem til installation, men APT 2.8 afviste relative lokale filstier før pakkeinstallation; opfølgning er sporet ovenfor. **Cross-repo/website-påvirkning:** (2) ingen påvirkning fundet: TimeLapse-specifik update-runtime; Mission Frameworks runtime-verifikationsprincip genbruges. | Integreret, men samlet capability-change er endnu ikke runtime-lukket; afslut via `codex/fix-os-offline-absolute`, og dokumentér endelig status. | 2026-11-10 |
| Sammenlægning af de tre input | Codex, denne session | Verificér dokumenter og lever samlet PR | Denne session |
| Historisk branchtriage (R04) | **Overdraget til Claude 2026-09-13** (Peter, eksplicit mandat — Kimi utilgængelig et par uger). Kimi pilot 1 (8 branches) + Claude batch 2 (9 branches, 1 stop-gate) udført. Se `R04_BRANCHTRIAGE_PILOT_1_2026-09-13.md` (Kimi, bevaret uændret) og `R04_BRANCHTRIAGE_BATCH_2_2026-09-13_CLAUDE.md` (Claude, ny). | 17 af ~59 branches triageret. `codex/edge-terminal-renderer` er et åbent stop-gate-fund (aktivt shell-endpoint, konflikt med `agent/core-design-principles`, tilknyttet stash@{3}) — afventer Peters beslutning før videre batches. | Efter Peters beslutning om stop-gate-fundet |
| `agent/core-design-principles` (R04-fund) | Claude, semantisk analyse 2026-09-13 — se `Arkitektur/CORE_DESIGN_PRINCIPLES_ANALYSE_2026-09-13_CLAUDE.md` | Reelt arkitektonisk divergens fundet mellem dokumentets Del II (Bluetooth Local Service Gateway) og mains faktiske, simplere BLE-teknikerløsning. Peter skal beslutte retning (arkivér/udvid/ny ADR) | Peters beslutning |
| PR #163 og #159 | Codex for næste vurdering | Frisk restanalyse/rebase i isoleret worktree; dette dokumentarbejde udfører ikke kodeintegrationen | Næste integrationssession, senest ønsket 2026-09-14 |
| PR #214 | Codex for koordinationsafklaring; oprindeligt Claude | Genbekræft ejer, main/head og CI før disposition | Næste integrationssession, senest ønsket 2026-09-14 |
| PR #229 | Codex for reconciliation | Undersøg restdiff mod #230/fælles resultat før lukning; ingen tavs kassation | Ved fælles PR-afslutning |
| Codex-forslag dc171e42 / 1a26103e | Codex | Procedure og Framework/Platform-input overført; historisk 333-ref/27-worktree-snapshot bevares i original commit som recovery-indeks, ikke aktuel status | Ved fælles PR-afslutning |
| Updates #273/#298/#272/#275–#280 | Codex for næste kontrol, Peter for nødvendige driftsbeslutninger | Frisk CMDB/pakkesæt og kompatibilitet/recovery før installation. Ingen installation som del af governance-merge | Før genoptagelse af update-opgaven |
| `claude/webauthn-safari-hang-20260925` (passkey-hæng, opfølgning på #254) | Claude, 2026-09-25 | Kode + tests klar i PR. Deploy kræver Peters go: v39-migration SKAL køres på live-DB FØR ny Headend-kode startes; derefter UI-rebuild + Headend-genstart + login-test fra MacBook Safari. Ingen overlap med åbne PR'er (tjekket #214–#259) | Ved deploy |
| `claude/ports-below-10000-20261001` → PR #267 (SFTP 22222→9022, offentlige porte <10000) | **Ejer:** Claude (session 2026-10-01), mandat Peter 2026-10-01. **Formål/domæne:** offentlige TimeLapse-porte <10000; SFTP-defaults, generator/installer-validering, Site-/SystemAdmin-UI, migrationsplan og Edge-hjælpescript. **Base/head:** base `origin/main` f47be614; head = PR-HEAD ved merge (sidst reviewet 8246a1e1+). **Relationer/overlap:** #268 (samme plan, `PORTS.md`, hjælpescript, identiske filer synkroniseret); #259 ejer tunnel-ingress-koden. **Disposition:** aktiv, merge efter Codex-review er afsluttet; ingen superseding. **Test-/runtimebevis:** pytest 14+50 grønne (bootstrap-/generator-contracts, ratchet, openwebui), tsc/lint-gate/build grønne, `sshd -t`/`-T` for Match-blokke, hjælpescript testet (match/idempotens/mismatch/revoked/live-nøgleskift). Live: H0–H2 + NAT verificeret, E1 Edge1 udført 2026-10-01. **Cross-repo/website-påvirkning:** (2) ingen påvirkning fundet, evidensbaseret: port-/SFTP-ændringerne er TimeLapse-lokale (deploy/, headend/, UI, Dokumentation/); `rg 22222|22022` i mission-framework ikke relevant (framework indeholder ingen TimeLapse-porte) — website/publicering berøres ikke. | **Næste:** Peter: `base_url`→backend.timelapse-pro.dk:8443 + Edge-headend_url (netværksskift 2026-10-01), derefter E2–E4. **Blokering ansvarlig:** Peter (sudo/System Administration/Edge2 lokal adgang). | **Opfølgning:** 2026-10-02 (Edge2-status + E2 Edge1); oprydning R først efter Peters beslutning (han beholder 22022/22222 indtil videre). |
| `claude/edge-login-clock-totp-replay-20261001` — Edge lokal login: ur + stil-ur-ved-login + engangs-TOTP | **Ejer:** Claude 2026-10-01, mandat Peter. **Base:** `origin/main` f47be614; head = PR-HEAD ved merge. **Overlap:** #239 rører `totp-service.py`, men kun CLI/terminal (ikke login/`/verify`), så ingen konflikt forventet. **Disposition:** aktiv, nyt spor. **Bevis:** 11 nye + 104 eksisterende tests grønne, visuel kontrol af login-siden. **Cross-repo/website:** (2) ingen påvirkning fundet: Edge-lokal login-tjeneste, intet framework-/website-artefakt beskriver den. | **Næste:** review + merge, derefter Edge-opdatering. **Blokering ansvarlig:** Peter (merge/deploy). | **Opfølgning:** 2026-10-02 |
| `claude/headend-admin-ssh-password-totp-20261001` — PR #270: remote admin-SSH 9122 (adgangskode + TOTP via PAM, kun tunnel til 5900) | **Ejer:** Claude 2026-10-01, mandat Peter. **Base:** #269-branch `claude/edge-login-clock-totp-replay-20261001` (7d9b946e); ingen kodeafhængighed af #269 (gate-eksperiment droppet). Head = PR-HEAD ved merge. **Overlap:** #259/#268 (tunnel-sshd-mønster genbrugt, ingen fælles filer); #267 (`deploy/PORTS.md` 9122-række) skal afstemmes ved merge; live `/etc/pam.d/sshd` deles af alle sshd-instanser. **Disposition:** aktiv. **Bevis:** kontrakttest 5/5, fail-closed vagt testet (lukker ved manglende TOTP-nøgle/PAM-linje, ikke ellers), live: trin 1–5, 7, 8 udført og verificeret (MacBook udefra: adgangskode + TOTP → shell + skærmdeling). **Cross-repo/website:** (2) ingen påvirkning fundet: Headend-lokal driftsadgang, intet framework-/website-artefakt beskriver den. | **Næste:** Peter kører installeren igen (vagt + IPv4-only), derefter trin 9: luk password-login på 9022/22222, fjern NAT 2222/22022/22222, slå routerens WAN-SSH fra. **Blokering ansvarlig:** Peter (sudo/router). | **Opfølgning:** 2026-10-02 |
| `claude/edge-gphoto2-2534-20261001` — PR #271: gphoto2/libgphoto2 kildekode-byg (2.5.34/2.5.32) på Edges + generator — **MIDLERTIDIG UNDTAGELSE** | **Ejer:** Claude 2026-10-01, mandat Peter ("A nu og B senere"). **Base:** `origin/main` 7a884c9b. **Overlap:** #257 låser `gphoto2=2.5.27-1` i samme `Dockerfile.edge`-linje → erstattes af dette ved #257-merge. **Runtime (udført 2026-10-01):** Edge2 (22.04) og Edge1 (24.04) kører libgphoto2 2.5.34 / gphoto2 2.5.32, `Nikon Z30` genkendt, uploads OK efter skiftet (handover 23:00). Edge1 beholder distro-`libgphoto2-6t64` (krævet af gvfs/opencv/sane). **Generator:** `Dockerfile.edge` + flashbart image (`inject_edge_image.py`, kun targets med gphoto2 i baseline) verificeret med rigtigt byg + simuleret vendor-base. Felt-installation kræver signatur fra pinned release-signer. **Disposition:** aktiv; **udløber** ved Ubuntu 24.04-baseline (spor B). **Risiko under undtagelsen:** ingen Ubuntu-sikkerhedsrettelser for den kildekode-byggede libgphoto2, og CMDB/apt ser ikke opdateringer. Upstream (github.com/gphoto) og CVE'er følges manuelt. **Bevis:** 15+ tests, container- og image-test. **Cross-repo/website:** (2) ingen påvirkning fundet: Edge-lokal pakkeændring. | **Næste:** (1) merge #271; (2) upstream/CVE-tjek for libgphoto2/gphoto2; (3) spor B: beslutning om fælles Ubuntu 24.04-baseline; (4) Z30 AF/MF via `liveviewaffocus` (særskilt spor). **Blokering ansvarlig:** Peter (merge, B-beslutning). | **Opfølgning:** 2026-10-15 (upstream-tjek) |
| `claude/z30-focus-lock-20261002` — Edge-kamera fokuslås + konfigurerbar autofokus fra DB/UI (Edge2 Nikon Z30 uskarpe billeder) + LAB fokus −/+ og slet preview-billeder | **Ejer:** Claude 2026-10-02, mandat Peter. **Base:** `origin/main` f47be614; head = PR-HEAD ved merge. **Overlap:** #163/#246/#253/#259 rører `edge/agent.py` andre steder (opdatering, single-capture, lab-tick) — ingen fælles hunks; #214 rører `GlobalConfigPage.tsx` (load-logik, ikke feltlisten). Genbrug: eksisterende config-hierarki, `CAMERA_PARAMS`/Global Config-felter, driverens `run_autofocus`; ingen parallel mekanisme. **Disposition:** aktiv, nyt spor; første hardkodede profil-udkast forkastet før commit (Peter: alle variable i DB/UI). **Bevis:** 8 nye + 104 eksisterende tests, tsc grøn, fuld suite uden nye fejl. **Cross-repo/website:** (2) ingen påvirkning fundet: Edge-kameradriver og TimeLapse-UI, intet framework-/website-artefakt beskriver fokusstyring. | **Næste:** review + merge, Edge2-opdatering, Peter udfylder felterne for Edge2 og verificerer skarpt rigtigt billede. **Blokering ansvarlig:** Peter (merge/deploy/Edge2). | **Opfølgning:** 2026-10-03 |
| `claude/updates-visible-ids-and-latest-tag-20261004` — opdateringssiden: altid #id + enhedsnavn; "Registrer" vælger nyeste tag | **Ejer:** Claude 2026-10-04, mandat Peter. **Base:** `origin/main` cf88b67b. **Overlap:** genbruger tag-pollerens tag-sortering og eksisterende `getDevices`/flow-status; ingen ny release-mekanisme. **Disposition:** aktiv. **Bevis:** 4 nye tests + ratchet, UI build/lint. **Cross-repo/website:** (2) ingen påvirkning fundet: Headend-UI/release-registrering. | **Næste:** review + merge, Headend-genstart + UI-build. **Blokering ansvarlig:** Peter. | **Opfølgning:** 2026-10-05 |
| `claude/headend-console-passkey-sso-20261003` — Headend-konsol: frisk passkey → kortlivet SSH-certifikat (kun 127.0.0.1) | **Ejer:** Claude 2026-10-03, mandat Peter (valgte passkey + kortlivet certifikat). **Base:** `origin/main` fcb66155 (efter #276). **Overlap:** udvider #276 og #270 (admin-sshd + installer + kontrakt-test); genbruger WebAuthn (`services/webauthn_origin`) og `@simplewebauthn/browser`; ingen anden SSH-CA i repoet. **Disposition:** aktiv. **Bevis:** 24 tests, `sshd -T` lokal vs. ekstern politik. **Cross-repo/website:** (2) ingen påvirkning fundet: Headend-lokal adgang. | **Næste:** merge, deploy, Peter kører installer med sudo, test login. **Blokering ansvarlig:** Peter (sudo). | **Opfølgning:** 2026-10-04 |
| `claude/headend-console-via-admin-ssh-20261003` — Headend-konsol i UI (SSH Tunnels) via admin-SSH 9122 med adgangskode + TOTP | **Ejer:** Claude 2026-10-03, mandat Peter (valgte: via admin-SSH, i SSH Tunnels-menuen). **Base:** `origin/main` 55e9051a. **Overlap:** genbruger #270's admin-sshd (ingen sshd-ændring) og Edge-terminalens `SshTerminalModal`/auth-mønster; ingen parallel login-vej. **Disposition:** aktiv, nyt spor. **Bevis:** 7 nye tests (rolle/MFA, fastlåst værtsnøgle, engangs-ws, SIEM), route-auth-coverage, ratchet, UI-build. **Cross-repo/website:** (2) ingen påvirkning fundet: Headend-lokal driftsadgang. | **Næste:** review + merge, Headend-genstart + UI-build, Peter tester login. **Blokering ansvarlig:** Peter. | **Opfølgning:** 2026-10-04 |
| `claude/edge-tunnel-loopback-bind-20261003` — cherry-pick af `9b8c1d2a` (reverse-SSH `-R 127.0.0.1:…`) til main efter Edge1-regression med lab.56 | **Ejer:** Claude 2026-10-03, mandat Peter (Edge1/Edge2 opdatering). **Base:** `origin/main` 06efb3c8. **Overlap:** samme commit findes på #259 (`chatgpt/api-mtls-runtime-closure-20260925`) og `claude/tunnel-port-9222-into-259-20261001` — identisk ændring, så #259 merger rent bagefter; #259's øvrige Edge-indhold (api_mtls, headend_client, service-unit) er IKKE afstemt og skal vurderes før lab.57. **Disposition:** aktiv, nyt spor. **Bevis:** regressionstest fejler uden fix, grøn med; stderr-drain-tests grønne. **Cross-repo/website:** (2) ingen påvirkning fundet: Edge-tunnelklient, intet framework-/website-artefakt. | **Næste:** Edge1-journal i morgen → beslut lab.57-indhold. **Blokering ansvarlig:** Peter (lokal Edge1-adgang, merge, tag). | **Opfølgning:** 2026-10-04 |
| `claude/edge-cli-relay-menu-20261003` — tekniker-CLI relæ-menu + kamera-strøm via Service Operations; modemrelæ slukkes aldrig implicit | **Ejer:** Claude 2026-10-03, mandat Peter. **Base:** `origin/main` 06efb3c8. **Overlap:** #273 (tunnel) rører ikke disse filer; #259 rører `edge/agent.py`/`timelapse-edge.service` andre steder; WP-3-kontrakten genbrugt (ServicePlatform, leases, capabilities) — ingen parallel mekanisme; `_run_camera_maintenance_callback` (død kode) ikke fjernet her. **Disposition:** aktiv, nyt spor; første direkte-GPIO-udkast forkastet før commit (WP-3). **Bevis:** 16 nye tests, WP3/service-platform/CLI-kontrakter grønne, CI-trin lokalt grønt. **Cross-repo/website:** (2) ingen påvirkning fundet: Edge-tekniker-CLI/relæer, intet framework-/website-artefakt. | **Næste:** (ConnectivityMonitor beholdes — Peter) review + merge efter lab.57; test på Edge1/Edge2 i felten. **Blokering ansvarlig:** Peter. | **Opfølgning:** 2026-10-04 |
| Framework/Platform-feedback | Codex | Samlet input §15 findes; upstream-review/disposition udestår | Efter fælles dokumentreview |

Datoer er opfølgningskrav, ikke bevis for kørende baggrundsarbejde. Ingen scheduler er oprettet. Udføreren skal ved næste session gennemgå forfaldne/uejede opgaver og udføre næste skridt eller synliggøre prioriteringsbeslutningen. Påstå ikke at alle opgaver allerede er under udførelse.

### Disposition af de tre forslag

- Claude: ADR-003, oprindeligt register, indekshenvisninger og konfliktanalyse bevares fra #230.
- Kimi: historisk sweep og fokus på squash/patch-ækvivalens bevares; tal og slettekonklusion korrigeres ovenfor, ingen sikker slettepopulation erklæret.
- Codex: §14/§15, agentloadere, opfølgning og rest-/recoverykrav integreres. Den lange historiske inventarliste kopieres ikke ind som et andet aktivt register; den er stadig genskabelig fra `dc171e42` på den bevarede forslagsbranch.
- Fravalgt: automatisk sletning ud fra alder/0 patches; implicit ADR-accept ved merge; udokumenteret påstand om fuld triage. Selve indholdet og historikken bevares med begrundelse.


## Ejerskab og aktivitet — præcisering efter review

Koordinationstabellens tidligere "Codex"-rækker er forslag til næste koordinering, ikke permanent mandat eller bevis for aktivitet. Bekræftet mandat i denne runde (historisk, forud for accept): **Codex / session med PR #232, udpeget af Peter til reviewsammenlægning**; senest verificeret aktivitet ved den tid: kandidatens commit og handover. **Opdateret 2026-09-13:** Peter har siden registreret formel accept af ADR-003 + §14 (se ADR-003 Accept-linje og §Governance-afslutning nedenfor); "før endelig ADR-accept" beskriver derfor ikke længere den aktuelle tilstand. Mandatet for de resterende konsistensrettelser på #232 blev efterfølgende midlertidigt overdraget til Claude, mens Codex-sessionen var utilgængelig (se HANDOVER_LOG.md, denne dato).

For branchtriage, PR-rebases, scheduler og Platform-implementering er aktiv udfører **ikke bekræftet**; blokering: prioritering/overdragelse skal afklares. Peter er beslutningsejer, Codex samler de konkrete næste leverancer i dispositionspakken. Ved næste session skal de tidligere opfølgningsdatoer kontrolleres, og aktivitet markeres uverificeret, hvis der ikke foreligger nyt bevis. Ingen automatisk overtagelse eller stille fristforlængelse.

Let spor og fuldt spor følger §14.6; kontrakt-/governanceændringer er fulde spor. Git/PR leverer revisioner og commits, så de ikke skal kopieres manuelt i alle felter. Oprindeligt reviewmateriale og alle fund/dispositioner findes i [reviewdispositionen](Pakke_Governance_Review_2026-09/DISPOSITION.md).

## Partner- og kompetenceudvidelse 2026-09-13

PR #232 udvides efter Peters instruktion med faste deltagere Kimi/Z.ai samt ad hoc-onboarding og [kompetence-/routingforslag](AI_KOMPETENCER_OG_OPGAVEROUTING.md). Udfører: Codex i samme isolerede reviewspor. Næste handling: dokumentreview af udvidelsen og budgetafklaring før eventuel pilot. Tidligere genreviews gælder den tidligere kandidat, ikke dette nye scope. Ingen runtime- eller upstream-ændring.

### Cross-repo placeringsoplæg

Peter autoriserede 2026-09-13 undersøgelse og forslag til CI/Framework/Platform. Codex har leveret konkret destinations- og pilotoplæg i kompetencedokumentets §8, inklusive fundet uoverensstemmelse i CI-programkortet. Aktiv leverance: dette oplæg i PR #232. Upstream-ændringer/pilot er ikke udført; næste handling er review og afgrænsede upstream-forslag med frisk overlapkontrol. Den eksisterende §14-procedure kan anvendes uafhængigt af routingforslaget.

## Edge lokal shell-endpoint — sikkerhedsassessment 2026-09-13

Peter mandaterede en read-only arkitektur-/sikkerhedsassessment af main's eksisterende
`/mgmt/cli/bash/*` (Bluetooth TOTP-portal, `edge/scripts/totp-service.py`), affødt af
R04-stop-gate-fundet om `codex/edge-terminal-renderer`. Se
[EDGE_LOCAL_SHELL_ENDPOINT_ASSESSMENT_2026-09-13_CLAUDE.md](EDGE_LOCAL_SHELL_ENDPOINT_ASSESSMENT_2026-09-13_CLAUDE.md)
for fuld evidens. Kernefund: endpointet giver en uaudited, fuldt privilegeret (root)
interaktiv shell, uden den samme session-audit main allerede har for den sammenlignelige
break-glass SSH-mekanisme. Eksplicit markeret som en sikkerhedsrisiko til Peters beslutning
— ingen ændring af endpointet foretaget. R04 batch 3 afventer denne beslutning.

## Lifecycle-beslutning: edge shell-adgang (ADR-004, Proposed) — 2026-09-13

Efter R04-stop-gate-fundet om `codex/edge-terminal-renderer` (se PR #235) og en read-only
sikkerhedsassessment af `/mgmt/cli/bash/*` (se PR #236) har Peter truffet en eksplicit
lifecycle-beslutning: general-purpose/root shell-adgang på edge er en **bevidst accepteret
development/stabilization-capability** i denne fase — den fjernes, begrænses eller erstattes
IKKE af typed operations før et fremtidigt, evidens-udløst review (ikke en dato). Se
[ADR-004](ADR/ADR-004-development-and-recovery-shell-access.md) (Proposed).

To opfølgende anbefalinger (ingen implementering udført endnu):
- [SHELL_SECURITY_IMPROVEMENTS_2026-09-13_CLAUDE.md](SHELL_SECURITY_IMPROVEMENTS_2026-09-13_CLAUDE.md) — additive audit-/session-logging der genbruger det eksisterende break-glass-mønster, uden ny Headend/netværksafhængighed.
- [R04_EDGE_TERMINAL_RENDERER_ANBEFALING_2026-09-13_CLAUDE.md](R04_EDGE_TERMINAL_RENDERER_ANBEFALING_2026-09-13_CLAUDE.md) — `codex/edge-terminal-renderer` omklassificeret fra "stop-gate/uønsket" til "indeholder reelle, genbrugelige robusthedsforbedringer" (multi-IP session-tracking, aktiv shell-oprydning ved session-udløb, polling-transport, xterm.js). Anbefaling: scoped reimplementering, ikke direkte merge af hele branchen. Stash/provenance urørt.

`agent/core-design-principles`s "No General-purpose Shell"-princip er **ikke** kasseret — det
forbliver et muligt fremtidigt målprincip, som ADR-004 midlertidigt fraviger i denne fase.

## Edge shell-robusthed — scoped implementering 2026-09-13 (afventer fysisk-edge-test)

Peter godkendte retningen i ADR-004 (Proposed, afventer afprøvning på rigtig edge før
formel accept) og gav mandat til scoped implementering af multi-IP session-tracking,
shell-session-cleanup ved expiry/logout, og local-first audit-logging (genbrug af
break-glass-mønstret). Implementeret mod `origin/main` = `d04798e4`, se
[SHELL_ROBUSTNESS_IMPLEMENTATION_2026-09-13_CLAUDE.md](SHELL_ROBUSTNESS_IMPLEMENTATION_2026-09-13_CLAUDE.md)
for fuld detalje, tests og kendte rests. Polling-transport og xterm.js er bevidst
udskudt — kræver fysisk-edge/live-browser-verifikation. Ingen merge udført; separat PR
fra #235/#236/#237.

## Edge-terminal xterm.js-genbrug — #239 (genoptaget 2026-11-11)

- **Mandat/session:** Claude, 2026-09-13, efter Peters fysiske test viste at #238s direct-Edge-terminal havde en daarlig emulator (Ctrl-C/Tab/pil-taster/Home-End fejlede).
- **Formaal/scope:** Erstat den haandrullede ANSI-strippende textarea-renderer med xterm.js (samme bibliotek/version som Headends "Aabn terminal"), vendoret lokalt. Behold #238s websocket-transport, multi-IP-robusthed, session-cleanup og local-first audit uaendret. Ny dynamisk resize.
- **Berørte domæner/kontrakter:** `edge/scripts/totp-service.py`, nye vendorede filer under `edge/scripts/static/xterm/`, `tests/test_edge_technician_terminal_runtime.py`.
- **Base/head:** PR #239 er merged som `17e9d9d8589ed2002878103dc4a9a3cd923ebf66`; den historiske head `e6e69058` blev kun brugt som kilde og er ikke deploykandidat.
- **Overlap/restdisposition:** Reconcileret mod #238s shell-robusthed, senere TOTP-login/network/camera-ændringer og PR #321s WebSocket-runtime-reparation. Assets er byte-identiske med Headendens installerede `@xterm/xterm 6.0.0` + `@xterm/addon-fit 0.11.0`; ingen parallel terminalrenderer introduceres. Se `EDGE_TERMINAL_CAPABILITY_REGRESSION_2026-09-13_CLAUDE.md` for genbrugsarkitekturen.
- **Seneste verificerede aktivitet/evidens:** `v2.9.1-lab.4` bestod signeret Edge1-rollout og maskinel ANSI/history/resize-test, men Peters fysiske browsertest fandt en beskåret nederste terminalrække. Sporet er derfor korrekt genåbnet. Kandidaten adskiller nu ydre border/padding fra xtermens 100% indre viewport, observerer containeren og fitter efter to paints; output scroller først efter xterm-parserens callback. 74/74 terminal-, release- og ISO/image-builder-contract-tests PASS; ISO-kontrakten er uændret og medtager rettelsen gennem hele `edge/`-træet. Edge2-kandidat #377 er fortsat urørt/pending.
- **Naeste handling:** Review/CI, merge og ny signeret Edge1-only release; fysisk browseraccept skal specifikt bekræfte at prompt/cursor og bogstavernes underkant er fuldt synlige ved terminalens bund. Ingen Edge2-rollout.
- **Blokeringsansvarlig:** Codex aktivt spor; Peter for endelig visuel bekræftelse efter kontrolleret Edge1-release.
- **Opfoelgning:** Ved fysisk-test-resultat.

## Capability Register-governance-forslag — #240 (review-klart forslag, IKKE implementeret)

- **Mandat/session:** Claude, 2026-09-13/14, efter en uafhaengig arkaeologi-review fandt at Capability Register-forslaget oversaa `UI_USECASE_CATALOG_2026-08-26.md`; videreudviklet efter en automatiseret adversarial review (`chatgpt-codex-connector[bot]`, 11 punkter) og en parallel revision af z.ai (GLM-5.3, v4, Edge1/pydantic out-of-sample-test).
- **Formaal/scope:** Foreslaa (ikke implementere) et Capability Register (GRC `item_type='capability'`) der forbinder capability -> usecase (`UI_USECASE_CATALOG`) -> autoritativ+historisk implementering -> automatisk verifikation -> runtime-/fysisk observation. Foreslaar en ny §16-governance-regel. Ren dokumentation, ingen kode-/skemaaendring.
- **Berørte domæner/kontrakter:** `Dokumentation/CAPABILITY_REGISTER_FINAL_PROPOSAL_2026-09-13_CLAUDE.md` (v1-v4+), `UI_USECASE_CATALOG_DISCOVERY_AND_SEARCH_FAILURE_2026-09-13_CLAUDE.md`, denne registerpost. Ingen kodefiler.
- **Base/head:** PR #240, head opdateres ved naeste push (se PR'en for aktuel SHA — flere sessioner (Claude + z.ai) skriver til samme branch, saa SHA'et her aeldes hurtigt).
- **Overlap/restdisposition:** Ingen kendt overlap med andre kodeaendrende spor (rent dokumentationsforslag). Bemaerk selv-reference: denne registerpost eksisterede ikke foer PR #240s egen adversarial review paapegede det (P1-fund) — et konkret eksempel paa det forslaget selv adresserer.
- **Seneste verificerede aktivitet/evidens:** Historisk selvtest mod 6 kendte haendelser + et out-of-sample-crash-test mod Edge1/pydantic-incidenten (klassificeret NOT PREVENTED af den frosne v3, se §5 i final-proposal-dokumentet). En uafklaret modsigelse mellem to sessioners Pi-hole/Edge1-fund er eksplicit flaget (§5a), ikke harmoniseret.
- **Naeste handling:** En fuld arkitektur-/impact-analyse af 16 Peter-godkendte governance-principper er udfoert 2026-09-14 (`16_PRINCIPLES_GOVERNANCE_ARCHITECTURE_IMPACT_ANALYSIS_2026-09-14_CLAUDE.md`, analyse alene, intet implementeret) — afventer nu Peters OG ChatGPTs gennemgang af analysen foer nogen implementering autoriseres.
- **Blokeringsansvarlig:** Peter (governance-beslutning).
- **Opfoelgning:** Ved Peters §16-stilling.

## Governance-afslutning 2026-09-13

Peter har accepteret ADR-003/§14 og autoriseret afslutning af PR #232. Review/syntese er afsluttet; de åbne implementeringsspor forbliver synlige i dispositionslisten. Routing og upstream-placering er Proposed; Solar Eclipse er udskudt efter Peters instruktion og blokerer ikke disse spor.
