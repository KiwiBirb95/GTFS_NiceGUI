# GTFS Studio

Interactive web workspace for inspecting, comparing, editing, and validating **GTFS** transit feeds built with NiceGUI, Deck.gl, DuckDB, and MobilityData GTFS Validator.

## Features

- **Dual-Feed Spatial Map:** Interactive Deck.gl map comparing Feed A and Feed B routes/stops, plus a toggleable LA Metro rail reference overlay (`LA_Metro_System.geojson`).
- **Cross-Feed Diff:** Side-by-side table and text comparison between Feed A and Feed B.
- **AG-Grid Editors & History:** In-browser table editing with per-feed Undo/Redo history, column clearing, row add/delete, table reset, and modified ZIP export.
- **MobilityData GTFS Validator:** Integrated validation runner (`gtfs-validator-8.0.1-cli.jar`) with HTML report viewing and console logs.
- **STOPS Fares Editor:** Edit, import from loaded GTFS ZIP feeds (`stops.txt`, `fare_rules.txt`, `fare_attributes.txt`), view Table/Matrix zone fares with mirrored edits, and download `STOPS_fare_structure.ctl`, renumbered `stops.txt`, and `zone_mapping.csv`.
- **Resource Guardrails (`gtfs_app/guardrails.py`):** Container-aware RAM monitoring (`cgroup_v2`/`cgroup_v1`/`/proc/meminfo`), soft/hard memory pause thresholds, idle-session cleanup, upload size caps, and queued validator execution with live `/api/health` telemetry.

---

## Quick Start (Local Development)

```bash
pip install -r requirements.txt
python main.py
```

By default on local machines, `main.py` binds to `127.0.0.1`, picks a free port starting at `8080`, and opens your default browser automatically.

---

## Docker & OCI Cheat Sheet

Run these inside `~/gtfs-studio` on your Oracle Cloud VM (`161.153.23.69`):

| When you want to... | Command |
| :--- | :--- |
| **Deploy / apply code changes** | `git pull && sudo docker compose up -d --build` |
| **Check running containers & health** | `sudo docker compose ps` |
| **Stream live logs (all services)** | `sudo docker compose logs -f` |
| **Stream logs for one service** | `sudo docker compose logs -f gtfs-studio` *(or `caddy`)* |
| **Restart without rebuilding** | `sudo docker compose restart` |
| **Stop and remove containers** | `sudo docker compose down` *(keeps HTTPS certs in `caddy_data`)* |
| **Open a shell inside the app container** | `sudo docker exec -it gtfs-studio bash` |
| **Live CPU & RAM monitor** | `sudo docker stats` |
| **Clean up old unused Docker images** | `sudo docker image prune -f` |
| **Check app memory & queue health** | `sudo docker exec gtfs-studio python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/api/health').read().decode())"` |
| **Check bandwidth watchdog log** | `cat /var/log/gtfs-bandwidth-guard.log` |

---

## Architecture Overview

- `main.py`: Thin entry point (`create_app()`, `find_free_port()`, `ui.run()`).
- `gtfs_app/`:
  - `app.py` (NiceGUI setup, static files, CSS/JS head order, startup reaper, router/page registration inside `create_app()`), `api.py` (FastAPI `APIRouter` endpoints), `state.py`, `guardrails.py`, `paths.py` (project root & PyInstaller path resolution).
  - `core/`: Pure calculation modules with no UI imports (`common`, `feed_io`, `editing`, `diff`, `shapes`, `spatial`, `route_diff`, `schedule`, `validator`, `mobility_db`, `ctl_parser`, `gtfs_fare_import`).
  - `ui/`: NiceGUI panels and page assembly (`common`, `page`, `map_panel`, `route_diff_panel`, `schedule_panel`, `compare_panel`, `editor_panel`, `stops_fare_panel`, `catalog_panel`, `validator_panel`).
- `assets/`: Frontend CSS/JS (`map_common.js` loaded first, then `map.js`, `route_diff_map.js`, `schedule.js`, `app.js`).
- `Dockerfile` defines the **image** (Python 3.13 slim, Java JRE, `pip install`, `gtfs-validator-8.0.1-cli.jar`, `LA_Metro_System.geojson`, `main.py`, `gtfs_app/`, `assets/`, running as non-root `appuser`).
- `docker-compose.yml` wires and limits the **containers**:
  - `gtfs-studio`: capped at `9g` RAM (`mem_limit: 9g`) and `1.8` CPUs, port `8080` exposed only inside Docker's private network.
  - `caddy`: reverse proxy on host ports `80` / `443` with automatic Let's Encrypt HTTPS, WebSocket streaming, and `110MB` max request size (`Caddyfile`).

---

## Custom Domain Setup

`Caddyfile` and `docker-compose.yml` default to `161-153-23-69.sslip.io` via `${SITE_ADDRESS}`. To switch to your own domain:

1. Point an `A` DNS record for your domain or subdomain (e.g. `gtfs.yourdomain.com`) to `161.153.23.69`.
   - If using Cloudflare DNS, keep the proxy toggle **grey (DNS only)** so Caddy handles TLS certificates and WebSockets directly.
2. Create `~/gtfs-studio/.env` on the VM (outside Git):
   ```bash
   echo "SITE_ADDRESS=gtfs.yourdomain.com" > ~/gtfs-studio/.env
   cd ~/gtfs-studio && sudo docker compose up -d
   ```

Caddy automatically obtains and renews the TLS certificate on first HTTPS request.

---

## Environment Variables

Configure these in `.env` on the VM (all optional; defaults shown):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `SITE_ADDRESS` | `161-153-23-69.sslip.io` | Domain served by Caddy for auto-HTTPS |
| `HOST` | `127.0.0.1` (`0.0.0.0` in Docker) | Server bind address |
| `PORT` | `8080` | Server HTTP port |
| `SHOW_BROWSER` | `true` (`false` in Docker) | Auto-open browser tab on startup |
| `GTFS_MAX_UPLOAD_MB` | `100` | Max GTFS `.zip` upload size (MB) |
| `GTFS_MAX_UNZIPPED_MB` | `1500` | Max total uncompressed `.txt` size per GTFS `.zip` (MB) |
| `GTFS_RAM_SOFT_PCT` | `75` | Memory % threshold to pause new uploads/validations |
| `GTFS_RAM_HARD_PCT` | `88` | Memory % threshold to evict oldest idle sessions |
| `GTFS_IDLE_TIMEOUT_SEC` | `1800` | Seconds before idle session feeds are cleared (30 min) |
| `GTFS_MAX_LOADED_SESSIONS` | `20` | Max concurrent sessions with loaded feeds |
| `GTFS_MAX_VALIDATORS` | `1` | Max concurrent GTFS Validator Java runs |
| `GTFS_JAVA_XMX` | `2g` | JVM `-Xmx` heap cap for GTFS Validator |
| `GTFS_VALIDATOR_JAR` | *(bundled JAR)* | Optional operator-only absolute path to a GTFS Validator CLI JAR |

---

## Bandwidth Watchdog (OCI Free Tier Protection)

`deploy/oci-bandwidth-guard.sh` checks monthly outbound traffic (`tx`) using `vnstat --json m` and stops the `gtfs-studio` container if monthly egress reaches `8000` GiB (`MAX_TX_GB`), safely below Oracle Cloud's 10 TB Always Free monthly limit.

```bash
# Test without stopping anything
sudo /home/ubuntu/gtfs-studio/deploy/oci-bandwidth-guard.sh --dry-run

# Verify the 15-minute cron schedule is active
sudo crontab -l
# Expected line:
# */15 * * * * /home/ubuntu/gtfs-studio/deploy/oci-bandwidth-guard.sh
```

---

## OCI Cloud Shell Tarball Fallback (When Port 22 Is Blocked)

If your local network blocks outbound SSH port `22`, bundle the app from PowerShell and upload via **OCI Cloud Shell**:

```powershell
$files = @("main.py","gtfs_app","LA_Metro_System.geojson","requirements.txt","Dockerfile",".dockerignore","Caddyfile","docker-compose.yml","assets","deploy")
tar -czf gtfs-deploy.tar.gz $files
```

Upload `gtfs-deploy.tar.gz` (and your `.key`) in OCI Cloud Shell, then deploy to the VM:

```bash
scp -i ~/ssh-key-2026-12-08.key ~/gtfs-deploy.tar.gz ubuntu@161.153.23.69:~/
ssh -i ~/ssh-key-2026-12-08.key ubuntu@161.153.23.69 "mkdir -p ~/gtfs-studio && tar -xzf ~/gtfs-deploy.tar.gz -C ~/gtfs-studio && chmod +x ~/gtfs-studio/deploy/oci-bandwidth-guard.sh && cd ~/gtfs-studio && sudo docker compose up -d --build"
```
