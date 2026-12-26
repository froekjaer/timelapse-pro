# Handover 2026-12-26 — Claude → ChatGPT

**Formål:** Giv ChatGPT det, der skal til for at fortsætte TimeLapse Pro-arbejdet uden at genopdage dagens fund.
**Autoritativ status:** `Dokumentation/HANDOVER_LOG.md` (posten "STATUS 2026-12-26 23:15") og den lokale PostgreSQL-GRC. Denne fil er et resumé og ikke en konkurrerende kilde.
**Governance:** Følg `AGENTS.md`, OP-001 og ADR-003 §14. Commit ikke direkte til main. Merge kun efter Peters godkendelse. Edge1 må ikke ændres, og der må ikke udrulles til produktion uden udtrykkelig GO.

---

## 1. Hvad der skete i dag (Edge2, LAB)

| Problem | Årsag | Rettelse | Status |
|---|---|---|---|
| Tidsrettelse fra iPhone blev afvist ("automatisk tidssynkronisering aktiveret") | Første version af PR #332 brugte `timedatectl`. På Edge2 kan RTC'en ikke læses, så `timedatectl show --property=NTP` giver rc=1 | Læs NTP-tilstand med `busctl get-property … NTP` og sæt tid med `date -u -s @epoch`. Ny fælles `flock`-lås `/run/timelapse-time.lock` deles med `sync-time.sh` | **Testet af Peter på iPhone. Virker.** |
| Edge2's ur stod 42 dage bagud | lab.68's `sync-time.sh` havde ingen Headend-fallback, der var intet GPS-fix og ingen chrony-kilde, og `fake-hwclock` gendannede den forkerte tid ved hver boot | Manuel `date -u -s` (Peter tastede selv sudo) og derefter ny `sync-time.sh` med Headend-tid via HTTPS | Ur korrekt, `Result=success` |
| Kode, som root kører, var ejet af `timelapse` (uid 1001) | Image-injektoren kører `chown -R 1001:1001 /opt/timelapse /etc/timelapse` | Runtime: baseline-trinnet `code_ownership` (PR #332). Image: PR #333 | 2.927 elementer rettet på Edge2. 0 tilbage |
| `v2.9.1-lab.6` blev rullet tilbage (`post_restart_health_timeout`) | `edge/headend_maintenance.py` brugte `datetime.UTC` (Python 3.11+). Edge2 kører Ubuntu 22.04 med Python 3.10 | `timezone.utc` plus CI-guard `tests/test_edge_python310_compat.py`, verificeret med rigtig CPython 3.10 | `v2.9.1-lab.7` deployet (#558) |
| Målekort (INA219) viste intet på Edge2 | Image fra før `boot_overlays: [i2c0]` (2026-11-04), og ingen `power_monitor`-konfiguration i Headend | `overlays=i2c0` i `/boot/orangepiEnv.txt` og genstart. Edge1's `diagnostics.power_monitor` kopieret til Edge2 | `ok`, 12,30 V / 0,32 A |

Edge2's identitet er verificeret via `config.yaml`, CMDB (værtsnavn og version), tunnelport 2204 og nøglekommentaren. **Undtagelse:** enhedens signeringsnøgle `4adba2e0…` er ikke tilmeldt Headend. Headend kender kun `1df8195a…`, som er stale siden 2026-08-06. Peter accepterede at fortsætte labtesten. Gentilmelding er et åbent fund.

## 2. Åbne PR'er og anbefalet rækkefølge

1. **#332** `chatgpt/fix-edge-manual-clock-20261226`: tidsrettelse, tidslås, `code_ownership` og Python 3.10-rettelsen. **Haster:** main crasher på Ubuntu 22.04-Edges, indtil den er merget. CI er grøn.
2. **#333** `claude/fix-image-code-ownership-20261226`: image-injektorens ejerskab. Fuldt image-build og first-boot er ikke testet.
3. **#330**: offentligt readiness-review (2026-12-20). Den fulde private udgave ligger på Peters Drive (link i #330's handover-post).

## 3. Næste opgave: saml #327 og #328 (Peter GO 2026-12-26)

- **#327** `fix/edge-phase1-dataloss-queue` (1569100): genstart markerer ikke SFTP som leveret, backoff pr. modtager uden permanent loft, HOL-isolation, SFTP uafhængig af API-tidsvinduet, størrelsesverificeret kvittering, oprydning bevarer ikke-leverede billeder. 16 tests.
- **#328** `fix/edge-image-integrity-go-2026-12-13` (f43ff67): manifest og SBOM bundet til det flashbare image, ingen tillid til cache, HTTPS-tilmelding, hærdning mod klonede kort, watchdog baseret på fremdrift, holdbar rollback-guard. 17 tests.
- **Konflikter:**
  - #327 og #328 konflikter i `edge/utils/database.py` og har hver sin genstart-SFTP-rettelse.
  - #328 konflikter med #333 i `inject_edge_image.py`.
  - Ingen af dem konflikter med #332.
- **Forudsætning:** *Edge NO-GO review 2026-12-13*, som begge PR'er svarer på, ligger ikke i repoet. **Hvis ChatGPT har skrevet eller har dokumentet, så læg det i repoet først.**
- **Plan:**
  1. Brug #327 som grundlag for upload og kø.
  2. Tilføj de dele af #328, der ikke overlapper.
  3. Løs `inject_edge_image.py` sammen med #333.
  4. Ét samlet PR.
  5. Soak-test på Edge2 i 24–72 timer med strømsvigt, genstart og offline. Billedoptællingen skal vise 0 manglende og 0 dubletter.

## 4. Åbne fund (registreret, ikke rettet)

- Edge2-signeringsnøglen er ikke tilmeldt Headend (se §1).
- Commissioning-nøglerne er stadig aktive. Edge1 kan deaktiveres. Edge2 kræver først ét personligt servicetekniker-login.
- Agenten genopbygger ikke `DiagnosticsCollector` ved konfigurationsændring, så `timelapse-edge` skal genstartes.
- `_systemd_ntp_active` i `totp-service.py` bruger `timedatectl` og giver altid "ikke synkroniseret" på Edge2. Det fejler i den sikre retning.
- `totp_login_guard.py` og `camera/service_stream.py` mangler i `management_runtime_paths`.
- Orange Pi 4 Pro-enheder fra før 2026-11-04 mangler `overlays=i2c0`, og der er ingen runtime-mekanisme til at tilføje den.
- Edge1-kandidat #559 (lab.7) afventer Peter. OS- og Python-opdateringer #552–#555 afventer.
- P0'erne fra readiness-reviewet er ikke ændret i dag (P0-0 til P0-7, se HANDOVER_LOG).

## 5. Praktiske erfaringer

- **Adgang til Edge2:** Headend → SSH Tunnels → "Åbn terminal i browser" (bruger `orangepi`). sudo kræver Peters adgangskode. **Tidsspring ugyldiggør sudo-cachen.**
- **Signerede lab-tags:**
  - Laves på Mac Mini'en over admin-SSH. `~/projects` er blokeret af TCC, så brug en `/tmp`-klon.
  - GPG-passphrasen tastes via loopback: en wrapper, der kører `gpg --pinentry-mode loopback "$@"`, samt `GPG_TTY=$(tty)`.
  - Nøglen er `F8DEEDDDC2A03552`, og der pushes via `git@github.com:froekjaer/timelapse-pro.git`.
- **Katalogisering:**
  - Brug "Registrer seneste signerede tag" i Opdateringer.
  - Begge Edges er markeret `lab` og får hver sin kandidat. Godkend kun den målrettede enhed.
  - Edge'en poller hvert 5. minut.
- **Python-mål:** Edge2 kører Python 3.10, Edge1 kører 3.12. Test Edge-kode med 3.10 (`uv python install 3.10`).
- **Testmiljø:** `TIMELAPSE_TEST_DATABASE_URL=sqlite:///… PYTHONPATH=$PWD:$PWD/headend:$PWD/edge pytest tests headend/tests edge/ai/tests --import-mode=importlib -m "not integration"`. Tre `bootstrap_cli_permission_fallback`-tests fejler kun, når testene kører som root.
