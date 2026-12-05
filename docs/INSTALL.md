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

## Upgrade

Download the newer `.deb` and install it with the same `apt install` command. Before an upgrade migrates the database, it makes a timestamped backup automatically. The existing settings and data are retained.

You can also create a backup at any time:

```sh
sudo kkm-salary backup
```

## Where files are kept

- Application: `/opt/kkm-salary`
- Settings and secret key: `/etc/kkm-salary/settings.env`
- Database and uploaded files: `/var/lib/kkm-salary`
- Backups: `/var/lib/kkm-salary/backups`

`sudo apt remove kkm-salary` keeps settings and data. `sudo apt purge kkm-salary` removes them too; make a separate backup before purging if you may need the data later.
