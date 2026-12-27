# To do later

Put off on purpose (Ye, 2026-12-27): this is a small demo for one user, so use it first and harden it later. Look at this list again around **2027-01-10**. Nothing here blocks reading.

## Has a date

- [ ] Turn off key expiry for the server in the Tailscale admin console, before **2027-06-25**. After that the reader can't be reached until someone signs the server in again. (Ye)

## Operations

- [ ] Restart the server once and see the reader come back by itself.
- [ ] Restore a backup: volume from a snapshot, mount read-only, `PRAGMA integrity_check`, delete the volume. Until then the backups are untested.
- [ ] Rollback and the `release-failed` issue have never run for real. Check them at the first failed release.
- [ ] Delete the old library on the Mac once the server has the Netflix and Murat Demirbas posts it is missing.
- [ ] Costs, about $11.4 a month: look for account credits, then consider a 1-year Reserved Instance (no upfront, saves about $27 a year). (Ye)

## Features

1. [ ] Source health alerts (PRD S-4, F-5): say so when a source stops giving articles. On the server's first run Netflix gave none, and the source still counted as healthy. Write a short design first.
2. [ ] Reason when archiving (E-3). This data can't be collected afterwards.
3. [ ] Remember the reading position across devices (R-6).
4. [ ] UI problems: collect them while reading, fix them in one go.
5. [ ] Export to Obsidian (N-4), once there are highlights.

## Housekeeping

- [ ] GitHub: "Keep my email addresses private", so merges on the website don't publish an address. (Ye)
- [ ] `scripts/check_secrets.py`: also check the author addresses of commits.
- [ ] Copy the changed decisions of PRD section 16 to the Google Doc. (Ye)
- [ ] Decide on an MIT LICENSE. (Ye)
