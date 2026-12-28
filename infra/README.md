# Deployment

Design and reasons: `docs/DESIGN-M1-DEPLOY.md`. Nothing here holds account ids or credentials; keep it that way.

## Once

1. **AWS account:** turn on MFA for the root user. Then sign in on the Mac with short-lived credentials: AWS CLI 2.32 or newer, `aws login`. Don't create access keys. Install the [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html).
2. **Tailscale:** an account, the app on the Mac and the iPhone, and MagicDNS and HTTPS turned on in the admin console.
3. `cp infra/.env.example infra/.env` and fill it in. Git ignores it.
4. `infra/stack.sh diff account`, read it, then `infra/stack.sh deploy account`: the role GitHub Actions deploys with, the budget alert, and where logs and alarms go. Open the link in the email from AWS Notifications, or no alarm arrives.
5. On GitHub, make two environments, both for the branch `main` only: `production` with a secret `AWS_ACCOUNT_ID`, and `aws-changes` with yourself as required reviewer.
6. Merge to `main` and approve. The first one creates the server.
7. `infra/shell.sh`, then on the server `sudo reader-join` and open the link it prints. In the Tailscale admin console, disable key expiry for `reader`. Run the deployment again, so that the reader accepts its new name.

## Every release

Merge to `main`. CI runs the integration test (`integration_test.py`: the new version on a library made by the current one), publishes the image and releases it: AWS with CDK, then the server. If the new version does not start there, the server goes back to the previous one.

- **A failure** stops the release and opens an issue labelled `release-failed`, assigned to you. The next successful release closes it.
- **Changes to AWS resources, the data disk or the pipeline** (`needs-review.sh` has the list) wait for your approval under Actions, environment `aws-changes`.
- Logs are public, so the scripts hide account and resource ids.

To roll back at once: `infra/deploy.sh <older commit>` on the Mac.

## Logs and alarms

`server_watch.py` runs on the server every 5 minutes. CloudWatch in us-west-2 then has:

- **Logs:** log group `/tech-reader`, one stream a day for `web` and for `worker`, kept for 21 days. On the server: `journalctl CONTAINER_NAME=reader-web-1`.
- **Alarms by email,** and again when it is over: `tech-reader-down` (no answer for 15 minutes, or a silent server), `tech-reader-disk` (85% full), `tech-reader-machine` (AWS finds a fault).

All of it is inside the free allowance (10 alarms, 10 custom metrics, 5 GB of logs a month): 3 alarms, 2 metrics, and the script never sends more than 2 GB a month. To add something, check it against those numbers first.

`sudo reader-watch --dry-run` on the server shows what would be sent.

## Asking the AI on the server

`infra/chatgpt.sh` signs the server in to your ChatGPT plan: the browser opens on the Mac, and the result goes to the server over Tailscale. The server needs a sign-in of its own, because each renewal replaces the token. Run it again when the reader says that the sign-in has ended, or after replacing the server.

## Moving the library to the server

First let the empty server fetch every source, and compare with the Mac: `sudo docker compose -f /opt/reader/compose.yaml run --rm worker reader ingest --force`, then `reader stats`. A site may refuse cloud addresses.

```bash
# Mac, with the reader stopped
cd ~/.tech-reader/data && sqlite3 reader.db ".backup /tmp/reader.db"
tar -czf /tmp/library.tgz -C /tmp reader.db -C ~/.tech-reader/data blobs
tailscale file cp /tmp/library.tgz reader:

# Server
cd /opt/reader && sudo docker compose down
sudo tailscale file get /data/
sudo mv /data/reader /data/reader-empty && sudo install -d -o 1000 -g 1000 -m 700 /data/reader
sudo tar -xzf /data/library.tgz -C /data/reader && sudo chown -R 1000:1000 /data/reader
sudo sqlite3 /data/reader/reader.db "PRAGMA integrity_check"
sudo docker compose up -d --wait
```

Compare the counts of items, images, highlights and events on both sides before deleting `reader-empty` and `library.tgz`. From then on the server has the only library that counts.

## Restoring a backup

Snapshots are taken daily at 10:00 UTC and 14 are kept. In the EC2 console, create a volume from a snapshot in the server's availability zone, attach it, mount it read-only next to `/data`, check it with `PRAGMA integrity_check` on a copy, and copy it over with the containers stopped.

## Replacing the server

Changing `UBUNTU_AMI` or another property that replaces the instance fails while the old server holds the data disk. Stop the server and detach the disk `tech-reader-data` first, then deploy. The disk brings the library and the Tailscale identity along.
