# NAS-mount ved boot (uden login) — installation og drift v1

**Status:** Klar til installation på R&D-Headend (Mac mini). Peter installerer selv; ingen agent har eller får root på maskinen.
**Indført:** 2026-12-27 (Claude, PR `claude/nas-mount-at-boot-20261227`).
**Erstatter:** De to *login items* `timelapsePRO-DATA` og `TimelapsePRO-backup` (mountede kun efter login).

## 1. Hvorfor

Fund 2026-12-27:

- De to SMB-shares på LHF-NAS blev kun mountet af login items, dvs. først efter (automatisk) login som `peter`. Headend, PostgreSQL og natlige jobs kører som LaunchDaemons og venter ikke på login.
- Kl. 03:06 natten til 27/12 blev `/Volumes/TimelapsePRO-backup` oprettet som en tom mappe på **systemdisken** (`d--x--x--x peter:wheel`), mens sharet ikke var mountet. Ved næste mount endte sharet på `/Volumes/TimelapsePRO-backup-1`. Alt der skrev til den oprindelige sti ville være havnet på den interne disk (96 % fuld, ~9 GB fri).
- Headend-backuppen (`_run_backup_archive`) valgte mål med `os.path.isdir()` og faldt ellers tilbage til `/tmp` — begge ender på systemdisken.

## 2. Hvad ændringen gør

| Del | Fil | Effekt |
|---|---|---|
| Mount-daemon | `deploy/macos/timelapse-mount-nas` + `deploy/launchd/macos/dk.froekjaer.timelapse-mount-nas.plist` | Root-LaunchDaemon, kører ved boot og hvert 60. s. Mounter hvert share som `peter` med `mount_smbfs -o soft`. Idempotent. |
| Sikkerhedsregler i daemonen | samme | Mounter **aldrig** oven på en mappe med indhold (ville skjule data skrevet til systemdisken) · rapporterer et share mountet på `…-1` i stedet for at lave et mount mere · kræver root-ejet `600` konfig og password · password redigeres ud af al log. |
| Storage-guard | `headend/storage_registry.py` | `mount_problem()`: en sti under `/Volumes/<navn>` skal være et rigtigt mountpunkt; `smb`/`nfs`-bindinger skal desuden have rette filsystemtype. `resolve_storage()` springer umountede bindinger over; `require_mounted=True` fejler lukket. `binding_status()` viser fejlen i Storage-UI'et. |
| Backup fail-closed | `headend/main.py` (`_get_nas_path`, `_run_backup_archive`) | Backup bruger `require_mounted=True` og afbryder med fejl i stedet for at skrive til `/tmp` eller en efterladt mappe. |

Uafhængigt af NAS-størrelsen (119 GiB i dag, planlagt udvidet til flere TB) — ingen størrelser er kodet ind.

## 3. Installation (Peter, i Terminal på Headend)

Forudsætning: PR'en er merged, og deploy-checkout (`/Volumes/data-fast/peter-home/projects/timelapse-pro-deploy`) er opdateret til merge-SHA. Kør fra det checkout.

```
cd /Volumes/data-fast/peter-home/projects/timelapse-pro-deploy

# 1. Script og plist (root-ejet)
sudo install -o root -g wheel -m 755 deploy/macos/timelapse-mount-nas /usr/local/sbin/timelapse-mount-nas
sudo install -o root -g wheel -m 644 deploy/launchd/macos/dk.froekjaer.timelapse-mount-nas.plist /Library/LaunchDaemons/
sudo mkdir -p /Library/Logs/TimeLapsePro

# 2. Konfiguration (ret værdier efter behov)
sudo install -o root -g wheel -m 600 deploy/macos/nas-mounts.env.example /etc/timelapse/nas-mounts.env

# 3. Password til NAS-kontoen — skrives uden at havne i shell-historikken
sudo /bin/bash -c 'umask 077; read -rs -p "NAS-password: " p; echo; printf "%s\n" "$p" > /etc/timelapse/nas-mounts.password'
sudo chown root:wheel /etc/timelapse/nas-mounts.password; sudo chmod 600 /etc/timelapse/nas-mounts.password

# 4. Tørkørsel (sharene er allerede mountet af login items → forventet "OK: … er mountet")
sudo /bin/zsh /usr/local/sbin/timelapse-mount-nas

# 5. Aktivér daemonen
sudo launchctl bootstrap system /Library/LaunchDaemons/dk.froekjaer.timelapse-mount-nas.plist
sudo launchctl print system/dk.froekjaer.timelapse-mount-nas | grep -E "state|last exit"
tail -n 20 /Library/Logs/TimeLapsePro/timelapse-mount-nas.log
```

## 4. Skift fra login items (efter trin 3 er grønt)

1. Systemindstillinger → Generelt → Login-emner → fjern `timelapsePRO-DATA` og `TimelapsePRO-backup`.
2. Genstart Mac'en (eller vent til næste planlagte 03:00-reboot).
3. **Før** du logger ind (fx via SSH): `mount | grep -i smbfs` skal vise begge shares på de rigtige stier, og loggen skal vise `OK: … mountet`.

## 5. Verifikation efter boot

```
df -h -T smbfs                                   # begge shares, ingen "-1"
ls -ld /Volumes/TimelapsePRO-backup*             # kun én sti
tail -n 30 /Library/Logs/TimeLapsePro/timelapse-mount-nas.log
```

Storage-siden i UI'et skal vise bindinger på `/Volumes/…` som sunde. En binding på et umountet volume vises nu som usund med teksten "… er ikke mountet (kun en mappe på systemdisken)".

## 6. Fejlsituationer

| Log-linje | Betydning | Handling |
|---|---|---|
| `… er mountet på /Volumes/X-1 i stedet for /Volumes/X` | En efterladt mappe blokerede stien | `diskutil unmount /Volumes/X-1` → `sudo ls -la /Volumes/X` → er den tom: `sudo rmdir /Volumes/X`. Daemonen mounter selv igen inden for 60 s. |
| `… er ikke mountet men indeholder N filer/mapper på systemdisken` | Noget har skrevet til stien mens sharet manglede | **Slet ikke.** Se indholdet, flyt det til sharet manuelt når det er mountet, fjern derefter den tomme mappe. Find og ret afsenderen. |
| `… skal være ejet af root med mode 600` | Konfig/password har forkerte rettigheder | `sudo chown root:wheel <fil>; sudo chmod 600 <fil>` |
| `mount af … fejlede (exit N)` | NAS nede, forkert password, netværk | Prøves igen hvert 60. s; tjek NAS og password-filen. |
| Backup-status: `Backup-mål (backup_nas_path) er ikke mountet/tilgængeligt` | Fail-closed virker: målet manglede | Ret mountet; kør backup igen. Ingen data er skrevet til systemdisken. |

## 7. Rollback

```
sudo launchctl bootout system/dk.froekjaer.timelapse-mount-nas
sudo rm /Library/LaunchDaemons/dk.froekjaer.timelapse-mount-nas.plist /usr/local/sbin/timelapse-mount-nas
```
Tilføj login items igen hvis nødvendigt. Kode-delen (storage-guard/backup fail-closed) rulles tilbage ved revert af PR'en.

## 8. Restrisici og opfølgning (ikke løst i denne PR)

- **Password i procesliste:** `mount_smbfs` får passwordet i URL'en; det er kortvarigt synligt for lokale brugere via `ps`. Accepteret på en single-user Headend. Afbødes af en NAS-konto med mindst mulige rettigheder (se næste punkt).
- **Least privilege på NAS:** `TIMELAPSE-PRO` bør kun have adgang til de to shares. Anbefalet: særskilt konto/rettighed til backup-sharet og snapshots på NAS'en, så en kompromitteret Headend ikke kan slette backup (ransomware).
- **Fælles fejlpunkt:** Data og backup på samme NAS er ikke en uafhængig backup (3-2-1). Bevar en offline/ekstern kopi.
- **Automatisk login + FileVault:** Mac'en logger automatisk ind som `peter`; det udelukker FileVault. Efter skiftet til daemonen er login ikke længere nødvendigt for mounts — overvej at slå automatisk login fra og FileVault til (afvej mod uovervåget genstart).
- **Edge-backup-upload** (`main.py` ~l. 14822 og ~14870) har stadig fallback til `/home/peter/backup` hhv. `/tmp`. Ikke ændret pga. ratchet-loft (17550 linjer); bør ekstraheres og gøres fail-closed i et separat spor.
- **Retention på Headend-backup:** `/Volumes/data-fast/backup` indeholder 597 daglige `timelapse-backup-headend-*.tar.gz` (~133 GB) uden oprydning; `deploy/scripts/backup.sh`' retention matcher et andet filnavnsmønster (`timelapse-headend-*`) og rammer dem ikke. Separat spor.
- **SMB-signering/kryptering:** Overvej `signing_required=yes` i `/etc/nsmb.conf` og SMB3-kryptering på NAS'en.
