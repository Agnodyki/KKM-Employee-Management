# Install KKM Salary on Ubuntu

The `.deb` package includes the application and its Python libraries. The database, uploaded files, backups, and secret settings are kept outside the application folder so upgrades do not replace them.

## Download the package

1. Open this project's **Actions** tab on GitHub.
2. Select a successful **Build Ubuntu deb** run.
3. Scroll to **Artifacts** and download `kkm-salary-deb`.
4. Extract the downloaded ZIP file. It contains the `.deb` package.

## Install

In a terminal, open the folder containing the downloaded package and run:

```sh
sudo apt install ./kkm-salary_*.deb
```

The install creates and starts the `kkm-salary` service, prepares its database, and creates a random secret key in `/etc/kkm-salary/settings.env`. It does not create an account or sample data.

It also creates the default **Admin**, **Officer**, **Viewer**, and **Employee**
groups after migrations. The Admin group can manage the full system. Officers
can enter employee and payroll data. Viewers cannot see employee records,
salary data, tax data, PAN, or bank details. The Employee group has no access
until employee self-service is implemented.

Create the first officer account:

```sh
sudo kkm-salary createsuperuser
```

Open [http://localhost:8000](http://localhost:8000) in a browser and sign in with that account. A desktop menu shortcut is also installed.

## Network access

By default, the service binds to all network interfaces on port 8000. To use it from another computer, edit `/etc/kkm-salary/settings.env` and set `DJANGO_ALLOWED_HOSTS` to the server's IP address or DNS name. `KKM_BIND_ADDRESS` controls the bind address; leave it as `0.0.0.0` to listen on the local network, or set it to `127.0.0.1` for local-only access. Restart after changing settings:

```sh
sudo systemctl restart kkm-salary
```

Allow port 8000 through the server firewall only for networks that should access the application.

The settings file is the only source for the secret key, allowed hosts, and
debug flag. `DJANGO_DEBUG=False` is the default. Do not enable debug on a live
system. New accounts must change their password when they first sign in.
Passwords must be at least 12 characters. Five failed logins lock an account
for 15 minutes by default; change `KKM_LOGIN_LOCKOUT_ATTEMPTS` or
`KKM_LOGIN_LOCKOUT_MINUTES` in the settings file if needed. Sessions expire
after 30 minutes without activity; change `KKM_SESSION_TIMEOUT_MINUTES` to
adjust this.

The installed service uses HTTP unless a TLS reverse proxy is configured.
For HTTPS behind a trusted proxy, set `KKM_BIND_ADDRESS=127.0.0.1` so the app
cannot be reached directly, set `DJANGO_HTTPS_ENABLED=True`, configure the
proxy to pass the HTTPS protocol header, and set `DJANGO_ALLOWED_HOSTS` to the
public server name. Do not enable the HTTPS flag unless the proxy is already
serving HTTPS. Run `sudo kkm-salary check --deploy` after configuration. An
HTTP-only local network setup will still receive Django's HTTPS-related
deployment warnings; use a trusted network and firewall until HTTPS is set up.

## Upgrade

Download the newer `.deb` and install it with the same `apt install` command. Before an upgrade migrates the database, it makes a timestamped backup automatically. The existing settings and data are retained.

The installed package runs an automatic daily systemd backup timer. To check
it, run:

```sh
sudo systemctl status kkm-salary-backup.timer
sudo journalctl -u kkm-salary-backup.service
```

Create a backup at any time from the Admin audit log screen or with:

```sh
sudo kkm-salary backup
```

The default backup folder is `/var/lib/kkm-salary/backups` and the default
retention is 30 copies. Set `KKM_BACKUP_DIR`,
`KKM_BACKUP_RETENTION_COUNT`, or the optional
`KKM_BACKUP_SECONDARY_DIR` in `/etc/kkm-salary/settings.env` to change the
folder, number of copies, or add a mounted second location. The backup service
account must be able to write to both destinations.

Restore a selected copy with:

```sh
sudo kkm-salary restore_database /var/lib/kkm-salary/backups/backup-file.sqlite3
```

The command asks you to type `RESTORE`. It creates a fresh backup of the
current database before replacing it. Stop the service first so no one can
change payroll data during the restore, then start it again afterward:

```sh
sudo systemctl stop kkm-salary
sudo kkm-salary restore_database /var/lib/kkm-salary/backups/backup-file.sqlite3
sudo systemctl start kkm-salary
```

To try the application with invented examples, use a separate development
database and run `python manage.py seed_demo`. It creates twelve employees and
rules labeled DEMO, refuses to run if any non-DEMO employee exists, and is
never run automatically by package installation. Do not seed a live database.

## Where files are kept

- Application: `/opt/kkm-salary`
- Settings and secret key: `/etc/kkm-salary/settings.env`
- Database and uploaded files: `/var/lib/kkm-salary`
- Backups: `/var/lib/kkm-salary/backups`

`sudo apt remove kkm-salary` keeps settings and data. `sudo apt purge kkm-salary` removes them too; make a separate backup before purging if you may need the data later.
