# ⚡ OverFast API
[![Build Status](https://github.com/danielsogl/overfast-api/actions/workflows/build.yml/badge.svg?branch=main)](https://github.com/danielsogl/overfast-api/actions/workflows/build.yml)
[![Issues](https://img.shields.io/github/issues/danielsogl/overfast-api)](https://github.com/danielsogl/overfast-api/issues)
[![License: MIT](https://img.shields.io/github/license/danielsogl/overfast-api)](https://github.com/danielsogl/overfast-api/blob/main/LICENSE)
![OverFast API](static/logo.png)

> OverFast API provides comprehensive data on Overwatch heroes, game modes, maps, and player statistics by scraping Blizzard pages. Developed with the efficiency of **FastAPI** and **Selectolax**, it leverages **nginx (OpenResty)** as a reverse proxy and **Valkey** for caching. Its tailored caching mechanism significantly reduces calls to Blizzard pages, ensuring swift and precise data delivery to users.

## Table of contents
* [✨ Live instance](#-live-instance)
* [🐋 Run for production](#-run-for-production)
* [🌐 Deployment](#-deployment)
* [💽 Run as developer](#-run-as-developer)
* [👨‍💻 Technical details](#-technical-details)
* [🐍 Architecture](#-architecture)
* [🤝 Contributing](#-contributing)
* [🚀 Community projects](#-community-projects)
* [🙏 Credits](#-credits)
* [📝 License](#-license)


## ✨ [Live instance](https://api.mercy-stats.app)
The live instance operates with a rate limit applied per second, shared across all endpoints. You can view the current rate limit on the home page, and this limit may be adjusted as needed. For higher request throughput, consider hosting your own instance on a dedicated server 👍

Upstream's instance, which this fork diverged from, lives at https://overfast-api.tekrop.fr/

## 🐋 Run for production
Running the project is straightforward. Ensure you have `docker` and `docker compose` installed. Next, generate a `.env` file using the provided `.env.dist` template. Finally, if `just` is already installed on your machine, execute the following command :

```shell
just up
```

## 🌐 Deployment

Merging to `main` runs `.github/workflows/release.yaml`: semantic-release, the smoke test, then a zero-downtime
deploy over SSH. To redeploy the current `main` without a code change, start that workflow by hand from the Actions
tab. On the server itself, `/opt/deploy-overfast.sh` does the same.

> ⚠️ Do **not** deploy with `docker compose down && build && up -d`. Beyond the hard downtime, `down` removes the
> containers and drops the cache, and every response has to be rebuilt.

- `infra/README.md`: the server, its firewall and Cloudflare in front of it
- `scripts/vps/README.md`: what runs on the server outside Docker, including backups
- `CLAUDE.md`: how this fork relates to upstream and what to check before a merge

## 💽 Run as developer
Same as earlier, ensure you have `docker` and `docker compose` installed, and generate a `.env` file using the provided `.env.dist` template. You can customize the `.env` file according to your requirements to configure the volumes used by the OverFast API.

Then, execute the following commands to launch the dev server :

```shell
just build          # Build the images, needed for all further commands
just start          # Launch OverFast API (dev mode with autoreload)
```
The dev server will be running on the port `8000`. You can use the `just down` command to stop and remove the containers. Feel free to type `just` or `just help` to access a comprehensive list of all available commands for your reference.

### Generic settings
Should you wish to customize according to your specific requirements, here is a detailed list of available settings:

- `APP_VOLUME_PATH`: Folder for shared app data like logs, Valkey save file and dotenv file (app settings)
- `APP_PORT`: Port for the app container (default is `80`).
- `APP_BASE_URL` : Base URL for exposed links in endpoints like player search and maps listing.

You likely won't need to modify other generic settings, but if you're curious about their functionality, consult the docstrings within the `app/config.py` file for further details.

### Code Quality
The code quality is checked using `ruff` for linting and formatting, and `ty` for type checking. I'm also using `ruff format` for imports ordering and code formatting, enforcing PEP-8 convention on my code. To check the quality of the code, you just have to run the following commands :

```shell
just check     # Run ty type checker
just lint      # Run ruff linter
just format    # Run ruff formatter
```

### Testing
The code has been tested using unit testing, except some rare parts which are not relevant to test. There are tests on the parsers classes, the common classes, but also on the commands (run in CLI) and the API views (using FastAPI TestClient class).

Running tests with coverage (default)
```shell
just test
```

Running tests with given args (without coverage)
```shell
just test tests/common
```


### Pre-commit
The project is using [pre-commit](https://pre-commit.com/) framework to ensure code quality before making any commit on the repository. After installing the project dependencies, you can install the pre-commit by using the `pre-commit install` command.

The configuration can be found in the `.pre-commit-config.yaml` file. Before each commit it runs `ruff` (linting and formatting) and `ty` (types).

## 👨‍💻 Technical details

### Computed statistics values

In player career statistics, various conversions are applied for ease of use:
- **Duration values** are converted to **seconds** (integer)
- **Percent values** are represented as **integers**, omitting the percent symbol
- Integer and float string representations are converted to their respective types

### Caching

- **API cache** (Valkey): the finished JSON per URL. nginx answers from it without reaching the app.
- **Persistent storage** (PostgreSQL): Blizzard's pages and what was parsed from them. An expired API cache entry is
  rebuilt from here. Data past its staleness threshold is still served while the worker refreshes it.
- **History** (PostgreSQL): player and hero statistics snapshots. Blizzard publishes no history, so these cannot be
  fetched again.

How long each response is cached is stated per route in `/openapi.json`; the values are in `app/config.py`.

## 🐍 Architecture

### Default case

The default case is pretty straightforward. When a `User` makes an API request, `Nginx` first checks `Valkey` for cached data :
* If available, `Valkey` returns the data directly to `Nginx`, which forwards it to the `User` (cache hit).
* If the cache is empty (cache miss), `Nginx` sends the request to the `App` server, which reads it from PostgreSQL, or retrieves and parses it from `Blizzard`.

The `App` then stores this data in `Valkey` and returns it to `Nginx`, which sends the response to the `User`. This approach minimizes external requests and speeds up response times by prioritizing cached data.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Nginx
    participant Valkey
    participant App
    participant Blizzard
    User->>+Nginx: Make an API request
    Nginx->>+Valkey: Make an API Cache request
    alt API Cache is available
        Valkey-->>Nginx: Return API Cache data
        Nginx-->>User: Return API Cache data
    else
        Valkey-->>-Nginx: Return no result
        Nginx->>+App: Transmit the request to App server
        App->>+Blizzard: Retrieve data
        Blizzard-->>-App: Return data
        App->>App: Parse HTML page
        App->>Valkey: Store data into API Cache
        App-->>-Nginx: Return API data
        Nginx-->>-User: Return API data
    end
```

### Player profile case

If the profile is stored and less than a day old, the app answers from PostgreSQL without asking Blizzard, and has the
worker refresh it when it is older than half an hour. Otherwise it asks Blizzard's search for the player's `lastUpdated`
and downloads the profile page only if that value changed.

## 🤝 Contributing

Contributions, issues and feature requests are welcome ! Do you want to update the heroes data (health, armor, shields, etc.) or the maps list ? Don't hesitate to consult the dedicated [CONTRIBUTING file](./CONTRIBUTING.md).


## 🚀 Community projects
Projects using OverFast API as a data source are listed below. Using it in your project? Reach out via email with your project link, and I'll add it!

- Counterwatch, an Overwatch overlay and stat tracker (https://www.counterwatch.gg)
- Datastrike, analysis and results tracking tool (https://datastrike.cloud)
- Discord Bot OW2 for stats (https://github.com/polsojac/ow2discordbot)
- OverBot, the best Overwatch bot for Discord (https://github.com/davidetacchini/overbot)
- Overfast API client (https://github.com/Sipixer/overfast-api-client)
- Overwatch Career Profile (https://github.com/EliaRenov/ow-career-profile)
- OverwatchPy, a Python wrapper for the API (https://github.com/alexraskin/overwatchpy)
- OWCOUNTER, a tool to help players learn and improve their hero selection and team strategy (https://owcounter.com/)
- Watch Over, mobile app by @Backxtar (https://play.google.com/store/apps/details?id=de.backxtar.watchoveroverwatch)

## 🙏 Credits

All maps screenshots hosted by the API are owned by Blizzard. Sources :
- Blizzard Press Center (https://blizzard.gamespress.com)
- Overwatch Wiki (https://overwatch.fandom.com/wiki/)


## 📝 License

Copyright © 2021-2025 [Valentin PORCHET](https://github.com/TeKrop).

This project is [MIT](https://github.com/TeKrop/overfast-api/blob/master/LICENSE) licensed.
