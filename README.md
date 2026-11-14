# Goals 🎯

Yearly goals that track themselves. Sources (Strava, GitHub, PyPI, an RSS feed, Mastodon, or anything that can
POST to a webhook) are synced once a day (05:00) by a [potatoq](https://github.com/anze3db/potatoq) worker. Each goal picks
a metric from a source and a yearly target. Goals nothing can measure get a Log button instead.

- **Today** (`/`): pace charts per goal, what was captured recently, and the goals you log by hand
- **Year** (`/year/`): one square per day per goal, with streaks
- **Report** (`/u/<username>/<year>/`): a shareable year report, public once you turn it on in Settings
- **Sources** (`/sources/`): connect services, sync now, webhook URLs
- **Weekly email**: every Monday at 07:00, how last week went per goal, with what was captured. Turn it on in Settings
- **Archive** (`/archive/`): the old hand-filled monthly boards, read-only

## Dev set up

Install [uv](https://docs.astral.sh/uv/getting-started/installation/)

```
cp .env.example .env
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py collectstatic
uv run python manage.py runserver
uv run python manage.py potatoq worker   # syncs sources; the database is the broker
uv run ptw
```

## Sources

| Source | Setup | Metrics |
|---|---|---|
| Strava | OAuth; needs `STRAVA_CLIENT_ID`/`STRAVA_CLIENT_SECRET` | km run/ridden/swum/walked/hiked, surf sessions, ski days, strength workouts |
| GitHub | Username, optional token (needed for contributions) | releases, daily contributions |
| PyPI | Username and/or package names | releases |
| RSS / Atom | Feed URL, e.g. `https://blog.pecar.me/feed.xml` | posts |
| Mastodon | `@you@instance` | posts, likes/boosts/replies, followers |
| Webhook | Nothing; POST `type`, `value`, `date` | anything: Apple Health steps via iOS Shortcuts, surf sessions, ... |

### Backfilling Apple Health steps

Health app → profile picture → Export All Health Data gives you `export.zip`. Copy it to the server and run:

```
uv run python manage.py import_apple_health export.zip --source "Apple Health" --year 2026 --dry-run
uv run python manage.py import_apple_health export.zip --source "Apple Health" --year 2026
```

It stores one total per day on the webhook source, under the same ids the daily Shortcut post uses, so re-running it or
posting the same day later replaces the total instead of adding to it. iPhone and Watch both record the same steps; the
import keeps the larger device total per day, which comes close to what the Health app shows.

## Email

The weekly email goes out through `EMAIL_URL` (e.g. `smtp+tls://user:password@smtp.example.com:587`) from
`DEFAULT_FROM_EMAIL`, with links to `SITE_URL`. Without `EMAIL_URL` it is printed to the worker's console.
Settings → "Preview last week's email" shows it in the browser.

## Deploying

`.deploy/update.sh` pulls, syncs, migrates and restarts. The worker runs as its own service:

```
sudo cp .deploy/goals-worker.service /etc/systemd/system/
sudo systemctl enable --now goals-worker
```
