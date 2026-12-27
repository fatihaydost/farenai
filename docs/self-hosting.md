# Running FarenAI on a server

For one person. Checks run around the clock, and you open the interface from any of your devices.

## What you need

- A Linux server (x86-64) with Docker and the Compose plugin
- About 3 GB of free memory and 6 GB of disk
- On Ubuntu 23.10 or later, root access once, for an AppArmor profile

## Install

```bash
git clone https://github.com/fatihaydost/farenai.git
farenai/deploy/install.sh
```

The first start builds the images and takes several minutes. The script then prints the address and where the password is (`deploy/.env`).

FarenAI listens only on the server itself. From your computer, open a tunnel and go to http://localhost:8420:

```bash
ssh -N -L 8420:localhost:8420 you@your-server
```

Add your AI key in **Settings → AI**, or put `OPENROUTER_API_KEY=...` in `deploy/.env` and run the script again.

## Open it without a tunnel

Put a reverse proxy with HTTPS in front of `127.0.0.1:8420`, and list the address in `deploy/.env`:

```
FAREN_PUBLIC_URL=https://faren.example.com,http://localhost:8420
```

Run the script again. FarenAI refuses requests for any address that is not on this list. The proxy must pass the original `Host` header and must not buffer responses, because live updates use an open connection. In nginx: `proxy_set_header Host $host; proxy_buffering off;`

## How it is separated from the rest of the server

- Extractors written by the AI run in containers without network access, as on the desktop.
- Those containers belong to a second Docker engine that runs as an ordinary user inside its own container. FarenAI has no access to the server's Docker or to other containers.
- That engine cannot count memory and processes per container. An extractor process is limited to 512 MB, and all of the engine's containers together to 2 GB of memory and 2 CPUs (`FAREN_ENGINE_MEMORY`, `FAREN_ENGINE_CPUS`).
- To start containers without root, the engine's own container runs without Docker's default seccomp and AppArmor filters. A flaw in the kernel is therefore a larger risk than for an ordinary container.
- Anyone with root on the server can read the password, your AI key and the collected data.

## Day to day

| Task | Command, in `deploy/` |
| --- | --- |
| Update | `git pull && ./install.sh` |
| Change the password | edit `.env`, run `./install.sh`; every session ends |
| Logs | `docker compose logs -f app` |
| Stop | `docker compose down` |
| Back up | `docker compose stop app`, copy the `farenai_data` volume, `docker compose start app` |
| Remove everything, data included | `docker compose down -v` |

After a restart each overdue source is checked once. Changes that appeared and disappeared while the server was off are not seen.
