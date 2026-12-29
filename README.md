# History Keeper 0.1.1

Keeps chosen Home Assistant readings forever and trims everything else after 30 days.
Built and tested against Home Assistant Core 2026.12.3 with the SQLite recorder.

## Install
1. Fresh backup.
2. `purge_keep_days: 36500` under `recorder:` in configuration.yaml. Leave `auto_purge` on.
3. In Home Assistant's Marketplace, add this repository from its link, install it, restart.
4. Settings > Devices & services > Add integration > History Keeper.
5. On its page: add the readings to keep, choose phones, send a test.
6. Press Practise now once, so there is a first good run.
7. Add `watchdog_automation.yaml` with the phone's device ID.
It starts in practice mode and deletes nothing until practice mode is turned off.

## Undo
Remove the integration in Settings: it only forgets its own settings, no history is touched.
Then delete the folder and set `purge_keep_days` back (a lower number deletes at the next 4:12 AM).

## How it decides
- A reading is followed by Home Assistant's hidden registry ID, then by its integration's
  unique ID, then by its entity ID. Friendly names only help to suggest replacements.
- Every name a kept reading ever had stays kept. If a name is shared, the longer time wins.
- Gone readings and devices keep their history and their setting. The same device coming back is
  recognised. A look-alike with a new unique ID is suggested, never linked by itself, unless it
  takes the same entity ID, then it simply continues.
- A setting shorter than the standard never passes on to a stranger.
- Anything kept forever that would suddenly be kept shorter waits 7 days, with a notice.

## What it does at 3:15 AM
States: Home Assistant's own `recorder.purge_entities`, 100 names at a time. Events and 5-minute
statistics: the recorder's own functions, on its own thread, a batch at a time. Hourly statistics
are never touched. 3:15 stays clear of Home Assistant's purge (4:12) and automatic backup
(4:45 to 5:45); if a backup runs anyway, it waits.
It counts the kept rows before, after every batch and against the night before. If any are missing
it stops all deleting until someone has looked.

## Tests
`pip install homeassistant==2026.12.3`, core's `packages/pytest-homeassistant`, `pytest-timeout`,
then `pytest tests`.

## Known limits
- Space freed by deleting stays in the file until Home Assistant's own monthly repack.
- A Home Assistant update that changes the recorder's database version pauses the deleting until
  it is allowed on the page. It then only grows.
- MySQL/PostgreSQL: size and disk alerts are off, and it was not tested there.

## Releasing a new version
1. Change the code, run the tests, raise `version` in `manifest.json`.
2. Push to `main`.
Home Assistant's Marketplace then offers it under Settings > Updates. It looks at start and every
48 hours, and only reads public repositories. Without GitHub releases it follows `main`; once there
is a release, it follows the releases instead.

## Changes
- 0.1.1: stopping Home Assistant waits for every query, also a preview nobody waits for. A query
  cut off by the recorder closing could crash Home Assistant while it was shutting down. The page
  no longer jumps after saving.
- 0.1.0: first version.

## Credits
History Keeper learned a lot from two projects that came first. Both are MIT licensed. The code here
was written for History Keeper, but the ideas below are theirs, and both are worth a look.

- [Storage Manager](https://github.com/johnnyh1975/ha_storage-manager) by johnnyh1975 showed the
  central trick: raise the global keep time, then trim everything else back every night. It also
  showed how to find readings that no longer exist by asking the database, and that events and
  5-minute statistics need trimming too. If you want to see and clean up everything that fills your
  disk, or keep readings for up to two years, use it instead: it does far more than this.
- [Recorder Tuning](https://github.com/bakerkj/ha-recorder-tuning) by Kenneth Baker (bakerkj) showed
  how to purge per entity through Home Assistant's own `recorder.purge_entities` in batches of 100,
  and that a dry run belongs on by default. If you prefer YAML and want to keep some readings
  shorter, it is small and tidy.
- The [Home Assistant](https://www.home-assistant.io/) recorder does all the actual deleting.

Thank you.
