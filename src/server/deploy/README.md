# Server deployment

Not tried on a real server yet. Steps marked (check) depend on Azure and are confirmed during the first installation.

## 1. Create the server (me, in the Azure portal)
- Debian 13, 1 GB of memory, one of the sizes that are free for students (check), European region.
- SSH with a key, no password. DNS name label: gives `<name>.<region>.cloudapp.azure.com` (check).
- Open ports: 80 and 443 TCP, 3478 TCP and UDP, 49160-49259 UDP. Port 22 only from my address.
- No disk snapshots: they would keep clips longer than 7 days.
- Set a budget alert, so that the credit is not used up unnoticed.

## 2. Install or update
```
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/RobertUrs144/Licenta-2026-2027.git && cd Licenta-2026-2027
sudo src/server/deploy/install.sh HOSTNAME PUBLIC_IP
```
Update: `git pull`, then the same script. The previous version stays in `/opt/fall-server/app.old`.

## 3. Add the device at home
```
cd /opt/fall-server/app && sudo -u fall ../venv/bin/python admin.py add-device "Home"
```
It prints the device key and the owner code once. On the Pi: store the key in `~/.config/fall-edge/device.key`, `chmod 600`, set `url` in `config.toml`. Never paste the key into a chat or the repository.

## 4. Backup and restore
Every night, 7 copies in `/var/lib/fall-backup`, without clips. Test the restore once before real use:
```
sudo -u fall createdb fall_test    # needs: sudo -u postgres psql -c "ALTER ROLE fall CREATEDB"
sudo -u fall sh -c 'pg_restore --dbname=fall_test "$(ls /var/lib/fall-backup/*.dump | tail -1)"'
sudo -u fall psql fall_test -c "SELECT count(*) FROM incidents" && sudo -u fall dropdb fall_test
```

## 5. During a measurement series
`sudo systemctl stop unattended-upgrades apt-daily.timer apt-daily-upgrade.timer`, and start them again afterwards.
