# VFC Analyser on Azure for Students (free tier)

Written 12 Dec 2026, updated 19 Dec 2026. The whole server (website, sign-in, headset WebSocket link, CSV uploads) runs on one small
Linux VM, and the tables live in Azure Database for PostgreSQL. Both use the 12-month free amounts of Azure for
Students. **Made-up participant data only** until ethics and data-protection approval for a cloud server.

```
Quest Pro ──wss/https──► Caddy (HTTPS, port 443) ──► uvicorn app:app (127.0.0.1:3000) ──► PostgreSQL flexible server
                         on the VM (Ubuntu 24.04, B1s)       │
                                                              └── trial CSVs, session.json, reports: /var/lib/vfc on the VM disk
```

## Now (19 Dec 2026): the server in use

**https://vfc.lakshaysingh.com** (VM 172.128.34.14, its own PostgreSQL server `vfc-db`) follows GitHub `main`. Log in and update it, with no session open:
```bash
ssh -i ~/.ssh/vfc_key_lakshay.pem lakshay@vfc.lakshaysingh.com
```
```bash
cd ~/vfc && git pull && sudo bash deploy/azure/setup.sh vfc.lakshaysingh.com
```
Then reload the website with Cmd+Shift+R. The first VM (`vfc.ayushvishwakarma.live`, branch `azure-deploy`) did not answer on 19 Dec; the steps
below were written for it and still describe how to set up a VM. Use `main` instead of `azure-deploy` for a new one.

## The first VM: where things stood on 13 Dec 2026

Done:
- The code is on GitHub. Until the VM is switched over it follows branch `azure-deploy`; from 18 Dec 2026 `main` holds both
  clouds (Azure files here in `deploy/azure/`, Cloudflare in `deploy/cloudflare/`). To switch the VM: `git checkout main`
  in the checkout, then run `setup.sh` again (it now reads `deploy/azure/requirements-azure.txt`).
- The subscription only allows these regions: koreacentral, **indiasouthcentral** (used here), polandcentral,
  malaysiawest, indonesiacentral. Any other region fails with "policy violation".

Next, in order:
1. **Database:** create `vfc-db-test` again in **India South Central** (step 2). The first try failed because it
   was in Southeast Asia. If Standard_B1ms is not offered there, use Malaysia West or Korea Central for the database
   and the VM. Then add the database `vfc`.
2. **VM:** create `vfc-vm` (B1s, Ubuntu 24.04, 64 GiB Premium SSD, static IP) in the same region and set the DNS
   name label `vfc` (step 3; done: vfc.indiasouthcentral.cloudapp.azure.com).
3. **Firewall:** allow the VM's public IP on the database (step 4).
4. **Server:** SSH in, `git clone -b azure-deploy …`, run `setup.sh`, fill in `/etc/vfc.env`, run `setup.sh` again,
   check `/api/health` and sign in (step 5).
5. **Data (optional):** copy the made-up laptop data (step 6).
6. **Quest:** put the Azure address and upload token in RemoteConfig.json, build and install the APK, pair (step 7).
   Until then the Quest keeps using the Cloudflare server.
7. **Costs:** a day later, check Cost analysis. Only the public IP (~US$3.6/month) should show a charge.

### Own domain (done 13 Dec 2026)
`https://vfc.ayushvishwakarma.live` (name.com, A record `vfc` → 172.198.63.213) works too, with its own HTTPS
certificate. When you rerun setup.sh, give both addresses so neither is dropped:
```bash
cd ~/vfc && git pull && sudo bash deploy/azure/setup.sh vfc.indiasouthcentral.cloudapp.azure.com vfc.ayushvishwakarma.live
```

### Login user (13 Dec 2026)
Log in as **andrew** (same key, passwordless sudo; the code checkout is `/home/andrew/vfc`):
```bash
ssh -i ~/Downloads/vfc-vm-key.pem andrew@vfc.ayushvishwakarma.live
```
`azureuser` is the account Azure made when the VM was created (step 3); lock it once andrew works everywhere.

## What it costs

| Piece | Choice | Cost |
|---|---|---|
| VM | **B1s** Linux (1 vCPU, 1 GB) | Free: 750 h/month for 12 months, enough for one VM running all month |
| VM disk | **Premium SSD, 64 GiB (P6)** | Free for 12 months (the free account lists 2 × P6 64 GiB disks). Pick 64 GiB exactly |
| Database | PostgreSQL flexible server **Burstable B1ms**, 32 GiB storage, 7-day backups | Free: 750 h/month + 32 GB storage + 32 GB backup for 12 months |
| Public IP | Standard, static (needed so the Quest can reach the VM) | **Not on the free list.** About US$3.6/month (≈US$44 a year) from the $100 credit. Check Cost analysis after a day |
| Web address + HTTPS | `<name>.indiasouthcentral.cloudapp.azure.com` + Let's Encrypt (Caddy) | Free |
| Data out | A few MB per session | Free (the first 100 GB/month are free) |

So: everything is free except the public IP, which comes out of the $100 credit (roughly 45% of it over a year).
Azure for Students has a spending limit and no card: when the credit or the 12 months run out, the resources are
stopped, not billed. After 12 months the VM (~US$8/month) and database (~US$13–15/month) would also need credit.

Keep it free: one B1s only, one B1ms only, no high availability, no geo-redundant backup, storage autogrow off, and
do not add a load balancer, Bastion, NAT gateway or App Service plan. Set a budget alert (step 1).

## Steps (portal)

### 1. Check the subscription and add a budget alert (5 min)
1. https://portal.azure.com → **Subscriptions**: you should see **Azure for Students**.
2. **Cost Management → Budgets → + Add**: amount US$5/month, alert at 50% and 100% to your email.
3. Pick one region for everything. India South Central is closest on the Students list (koreacentral, indiasouthcentral, polandcentral, malaysiawest, indonesiacentral); if B1ms or B1s is "not available" there, use the region
   the portal offers (Students subscriptions only allow some regions) and replace `indiasouthcentral` below.

### 2. Make the database (10 min, then ~5 min to deploy)
**Azure Database for PostgreSQL flexible servers → + Create** (choose the flexible server, not "Cosmos DB").
- Resource group: **New: vfc-rg**. Server name: e.g. **vfc-db-test** (must be unique). Region: as in step 1.
- PostgreSQL version: **16**. Workload type: **Development**.
- **Configure server**: Compute tier **Burstable**, size **Standard_B1ms**, Storage **32 GiB**, Performance tier
  default, **Storage autogrow off**. High availability **off**. Backup: 7 days, **geo-redundancy off**.
  The page should say the server is covered by the free offer; if it shows a monthly price, recheck these.
- Authentication: **PostgreSQL authentication only**. Admin: **vfcadmin**, a long password without `@ : / ? #`.
- Networking: **Public access**. Leave the firewall list empty for now (the VM's address is added in step 4).
- **Review + create**. When it is done: open the server → **Databases → + Add → name `vfc`**.

### 3. Make the VM (10 min)
**Virtual machines → + Create → Azure virtual machine**.
- Resource group **vfc-rg**, name **vfc-vm**, same region, availability: **No infrastructure redundancy**.
- Image **Ubuntu Server 24.04 LTS - x64 Gen2**. Size **B1s** (look for the "free services eligible" tag).
- Authentication **SSH public key**, user **azureuser**, new key pair **vfc-vm-key** (download the .pem when asked).
- Inbound ports: **SSH (22), HTTP (80), HTTPS (443)**.
- Disks: OS disk type **Premium SSD**, size **64 GiB**. Delete with VM: on.
- Networking: new public IP, **SKU Standard, assignment Static**. Leave the rest.
- **Review + create**. Then open the VM's **Public IP address → Configuration → DNS name label: `vfc`** →
  Save. Your address is now `vfc.indiasouthcentral.cloudapp.azure.com`.

  *Optional, from the GitHub Student Pack:* a free one-year domain (Namecheap or Name.com). If you take one, add an
  **A record** pointing at the VM's public IP and use that name instead in steps 5 and 7.

### 4. Let the VM reach the database (2 min)
Database server → **Networking → + Add firewall rule**: name `vfc-vm`, start and end IP = the VM's public IP → Save.

### 5. Get the code onto the VM from GitHub and start it (10 min)
The code is on the public GitHub repo, branch `main`. Log in to the VM from Terminal on the Mac (the VM's
Azure page → **Connect** → SSH shows this command; use the .pem key you downloaded):
```bash
chmod 600 ~/Downloads/vfc-vm-key.pem
```
```bash
ssh -i ~/Downloads/vfc-vm-key.pem andrew@vfc.ayushvishwakarma.live
```
Then on the VM:
```bash
git clone https://github.com/thelakshaysingh/eye_tracking_client_app.git vfc
```
```bash
cd ~/vfc && sudo bash deploy/azure/setup.sh vfc.indiasouthcentral.cloudapp.azure.com
```
The first run installs everything and stops, asking you to fill in `/etc/vfc.env`:
```bash
sudo nano /etc/vfc.env
```
- `DATABASE_URL`: `postgresql://vfcadmin:YOUR-DB-PASSWORD@vfc-db-test.postgres.database.azure.com:5432/vfc?sslmode=require`
- `VFC_ADMIN_USERNAME` / `VFC_ADMIN_PASSWORD`: the website sign-in (long password; it is on the internet now).
- `VFC_UPLOAD_TOKEN`: make one with `python3 -c "import secrets; print(secrets.token_urlsafe(24))"`.

Save (Ctrl+O, Enter, Ctrl+X) and run the same `setup.sh` line again. It ends with the address. Check:
```bash
curl -s https://vfc.indiasouthcentral.cloudapp.azure.com/api/health
```
should print `{"ok":true}`. Open the address in a browser and sign in.

### 6. (Optional) bring over the made-up data from the laptop
Copy the laptop's files and run the copy tool on the VM (it reads a copy of `vfc.db`, writes to PostgreSQL):
```bash
rsync -av -e "ssh -i ~/Downloads/vfc-vm-key.pem" data/vfc.db data/uploads data/reports data/doctors andrew@vfc.ayushvishwakarma.live:~/vfc-data/
```
(`data/doctors` holds the recordings and reports once doctor accounts are in use; leave out a folder you don't have.)
On the VM:
```bash
sudo rsync -a --exclude vfc.db ~/vfc-data/ /var/lib/vfc/ && sudo chown -R vfc:vfc /var/lib/vfc
```
```bash
sudo bash -c 'set -a; . /etc/vfc.env; cd /opt/vfc && .venv/bin/python deploy/azure/copy_to_postgres.py ~andrew/vfc-data/vfc.db' && sudo systemctl restart vfc
```
Rows SQLite kept without a matching participant (e.g. `T-seed` for P004) are listed as refused; that is expected.

### 7. Point the Quest at Azure
In Unity, `~/Login_Screen/Assets/Resources/RemoteConfig.json`:
```json
{ "enabled": true,
  "serverUrls": ["https://vfc.lakshaysingh.com"],
  "uploadToken": "<the same VFC_UPLOAD_TOKEN>",
  "timeoutSeconds": 30 }
```
RemoteLink turns `https` into `wss://…/ws` by itself. Then **Tools → VR Vision → Quest: Build APK (test)** and
**Install & Launch**. The Quest no longer needs to be on the laptop's Wi-Fi; any internet connection works.
Pair it from the website as before.

## Later

- **New code:** push it to `main`, then on the VM, with no session open,
  `cd ~/vfc && git pull && sudo bash deploy/azure/setup.sh <address>` (it reinstalls and restarts).
- **Live status:** `monitor` (sessions, traffic, health, recordings, activity; `r` lists every request with its IP address, `q` quits). View only.
- **Logs:** `journalctl -u vfc -f` (server), `journalctl -u caddy -f` (HTTPS).
- **Change the admin's sign-in:** edit `/etc/vfc.env`, then `sudo systemctl restart vfc`. An earlier admin account is disabled.
- **Doctors:** the admin makes their accounts at `/admin`. Participants from before accounts go to `VFC_OLD_DATA_DOCTOR`
  (default `doctor1`) when that account is made; their files then move to `/var/lib/vfc/doctors/doctor1/<ID>/`.
  Back up `/var/lib/vfc` before the first start of this version: the older version can't find files after the move.
- **Where the data is:** PostgreSQL holds the tables (accounts, participants, sessions, attempts, log, the list of files). The CSVs, session.json
  and reports are files in `/var/lib/vfc/doctors/<username>/<ID>/` on the VM disk; they are not in PostgreSQL.
  Each new recording also gives a CSV with only the tested eye's gaze on the screen (x, y in cm), for the model, under the same names in
  `/var/lib/vfc/model_input/`.
- **A full backup by hand** (on the VM; keep both files private, they hold participant data):
```bash
mkdir -p -m 700 ~/vfc-backup && sudo tar czf - -C /var/lib/vfc . > ~/vfc-backup/files-$(date +%F_%H%M).tgz && sudo bash -c 'set -a; . /etc/vfc.env; pg_dump -Fc --no-owner "$DATABASE_URL"' > ~/vfc-backup/db-$(date +%F_%H%M).dump
```
- **Old `_a2` files:** since 19 Dec a repeat overwrites the earlier recording. Sessions from before keep both until this is run. Preview (changes nothing):
```bash
sudo bash -c 'set -a; . /etc/vfc.env; cd /opt/vfc && runuser -u vfc -- .venv/bin/python tools/discard_old_attempts.py'
```
  Make a full backup, then run the same line with `--apply` after `discard_old_attempts.py`. It deletes the earlier recordings for good.
- **Backups:** the database is backed up by Azure (7 days). The CSVs are only on the VM disk: copy them back now
  and then with `rsync -av -e "ssh -i …" andrew@…:/var/lib/vfc/doctors data-azure/`,
  and the same for `/var/lib/vfc/uploads` and `/var/lib/vfc/reports` (files from before accounts). Keep them out of the laptop's own `data/`.
- **Pausing:** stopping (deallocating) the VM keeps the static IP billed. Stopping the database pauses compute
  only and Azure restarts it after 7 days. With the free hours there is no reason to stop either.
- **Laptop still works:** without `DATABASE_URL` the server uses `data/vfc.db` as before (`serve.py`).

## Same thing with the Azure CLI (instead of steps 2–4)

`brew install azure-cli`, `az login`, then (change the names and passwords):
```bash
az group create -n vfc-rg -l indiasouthcentral
```
```bash
az postgres flexible-server create -g vfc-rg -n vfc-db-test -l indiasouthcentral --tier Burstable --sku-name Standard_B1ms --storage-size 32 --storage-auto-grow Disabled --version 16 --high-availability Disabled --geo-redundant-backup Disabled --backup-retention 7 --admin-user vfcadmin --admin-password 'LONG-PASSWORD' --public-access None
```
```bash
az postgres flexible-server db create -g vfc-rg -s vfc-db-test -d vfc
```
```bash
az vm create -g vfc-rg -n vfc-vm --image Ubuntu2404 --size Standard_B1s --admin-username azureuser --generate-ssh-keys --public-ip-sku Standard --public-ip-address-allocation static --public-ip-address-dns-name vfc --os-disk-size-gb 64 --storage-sku Premium_LRS
```
```bash
az vm open-port -g vfc-rg -n vfc-vm --port 80,443 --priority 900
```
```bash
az postgres flexible-server firewall-rule create -g vfc-rg -n vfc-db-test -r vfc-vm --start-ip-address VM-IP --end-ip-address VM-IP
```
(`az vm create` prints the VM's `publicIpAddress`; with `--generate-ssh-keys` use `ssh andrew@…` without `-i`.)

## How the code supports this

- `db.py`: with `DATABASE_URL` set, `storage.get_connection()` returns a PostgreSQL connection (psycopg 3, pooled)
  that accepts the existing SQLite-style SQL (`?`, `INSERT OR REPLACE`, `PRAGMA table_info`) and returns
  sqlite3.Row-like rows. Without it, nothing changes on the laptop.
- `storage.py`: sign-in from `VFC_ADMIN_USERNAME` / `VFC_ADMIN_PASSWORD`; with PostgreSQL it refuses to start
  rather than create `admin/admin`.
- `deploy/azure/requirements-azure.txt`, `deploy/azure/` (setup.sh, vfc.service, Caddyfile, vfc.env.example),
  `deploy/azure/copy_to_postgres.py`.
- Tests: 96 pass on SQLite, and the same 96 on PostgreSQL with `DATABASE_URL` pointing at a throwaway database (and
  `VFC_ADMIN_USERNAME` / `VFC_ADMIN_PASSWORD` set to admin / admin).
- Since 18 Dec 2026 both clouds live on one branch: Azure's files in `deploy/azure/`, Cloudflare's in `deploy/cloudflare/`;
  the server and website at the repo top are shared.
