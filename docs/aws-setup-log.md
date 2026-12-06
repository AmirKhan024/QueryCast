# AWS setup log

A beginner-friendly record of every AWS step taken for QueryCast: **what** was done, **why**, the
exact command, what came back, and **where to see it yourself** in the AWS website.

Conventions:
- `<account-id>` stands for the 12-digit AWS account number. It isn't a secret, but it doesn't
  belong in a public repo.
- Commands run in PowerShell or Git Bash on the laptop, using the AWS CLI profile `querycast`
  (`--profile querycast`, or `AWS_PROFILE=querycast` for a whole session).
- Nothing costs money until a step says so. Every paid step lists its price and is approved first.

---

## Step 1 – Budget alerts (done by Amir in the AWS website, 2026-12-03)

**Why:** a budget emails you when spending passes a threshold, so a forgotten server can't
quietly eat the credit.

**What exists now** (read back with `aws budgets describe-budgets`):

| Budget | Limit | Alerts (actual spend) | Emails |
|---|---|---|---|
| `querycast` | $60 / month | at 10%, 30%, 50% of $60 = **$6, $18, $30** | 1 address per alert |
| `My Monthly Cost Budget` (from an AWS template) | $1,000 / month | 85%, 100%, forecast 100% | — |

> Note: the thresholds were entered as 10 / 30 / 50, and AWS reads them as **percentages** of the
> $60 limit, so the alerts fire at $6, $18 and $30. That's even safer than $10/$30/$50.

**See it yourself:** search bar → **Budgets**.

---

## Step 2 – Facts about this AWS account (checked 2026-12-03)

- **Console:** the new AWS "projects" console (project name: *Future Startup*).
- **Plan:** **Free plan**, $120 credits (most likely $100 at sign-up plus $20 for creating a budget), 183 days
  remaining (until about 2027-06-04 unless upgraded to a paid plan). Some services, and changing
  region, need the paid plan.
- **Region:** **Sydney (`ap-southeast-2`)**. The Free plan can't switch regions. From India that
  adds about 0.15 s per request, which is fine for a demo.
- **Who you are when logged in:** not the root user. The project login gives you a role called
  `AccountFullAccessRole` (full access to this account). Checked in **CloudShell**, the terminal
  icon `>_` in the top bar:
  ```
  aws sts get-caller-identity
  → "Arn": "arn:aws:sts::<account-id>:assumed-role/AccountFullAccessRole/…"
  ```
  The word `assumed-role` shows this is a role (a temporary identity), not root (which would end
  in `:root`). So **no separate IAM user was needed**.

---

## Step 3 – Give the AWS command-line tool (CLI) a temporary login (done by Amir, 2026-12-03)

**Why:** Claude works through commands, not by clicking. Instead of creating permanent "access
keys" (long-lived passwords that can leak), `aws login` borrows your normal website sign-in for
a few hours. The credentials stay on the laptop in `~/.aws/`, never in chat or in git. When they
expire, Claude can't touch AWS until you log in again.

1. **Updated the AWS CLI** from 2.28 to 2.43.2 (`aws login` is new) by installing
   `https://awscli.amazonaws.com/AWSCLIV2.msi`, then checking with `aws --version`.
2. **Logged in**, in a separate PowerShell window:
   ```
   aws login --profile querycast --region ap-southeast-2
   ```
   - A browser page **"AWS sign-ins"** opened, listing the project **Future Startup**. Clicking
     the project name approved the login.
   - The blue note *"you allow AWS CLI, SDKs, and local developer tools to use your credentials
     until your session expires"* is what we want: temporary access only.
   - PowerShell answered:
     `Updated profile querycast to use arn:aws:sts::<account-id>:assumed-role/AccountFullAccessRole/… credentials.`
3. **Small slip, fixed:** at the prompt `AWS Region [ap-southeast-2]:` a command was typed by
   accident, and it was saved as the region name. Claude fixed it:
   ```
   aws configure set region ap-southeast-2 --profile querycast
   aws configure get region --profile querycast   → ap-southeast-2
   ```
   Lesson: a line ending in `]:` or `[y/n]` is a question. Pressing Enter accepts the value in
   brackets.
4. **Declined the "AI coding agent" setup.** After login, the CLI offered to configure "AWS
   skills and the AWS MCP server" for five AI tools on the laptop (Claude Code, Cline, Codex,
   Cursor, Gemini CLI). We cancelled with **Ctrl + C**:
   - It would have given your AWS login to four tools that don't need it (least privilege: give
     each tool only the access it needs).
   - Claude uses the plain CLI, so every action is a visible command that can go in this log.
   - Verified afterwards: nothing was added to `~/.claude` (no AWS skills, no AWS MCP server).
5. **Checked** (both Amir and Claude):
   ```
   aws sts get-caller-identity --profile querycast
   → Account <account-id>, Arn …:assumed-role/AccountFullAccessRole/…
   ```

**When the login expires:** run step 2's `aws login` command again (about 30 seconds). This
log won't say "it expired" each time.

---

## Step 4 – Look around before building anything (Claude, read-only, 2026-12-03)

**Why:** know the starting state, so we never confuse our resources with anything that was already
there, and so we can later prove we cleaned up.

```
aws ec2 describe-instances          → (none)    no servers
aws ec2 describe-volumes            → (none)    no disks
aws ec2 describe-addresses          → (none)    no fixed IP addresses
aws ec2 describe-security-groups    → default   sg-0324f4d25de98b8d9 (AWS creates this one itself)
aws ec2 describe-availability-zones → ap-southeast-2a, ap-southeast-2b, ap-southeast-2c
```
- An **availability zone** is a separate data centre inside the region.
- A **security group** is a firewall around a server: which ports are open, and to whom.

**Which server sizes the Free plan allows here**
(`aws ec2 describe-instance-types --filters Name=free-tier-eligible,Values=true`):

| Type | vCPUs | Memory | CPU type |
|---|---|---|---|
| t3.micro / t8i.micro | 2 | 1 GB | Intel/AMD (x86) |
| t4g.micro / t9g.micro | 2 | 1 GB | ARM (Graviton) |
| t3.small / t8i.small | 2 | 2 GB | x86 |
| t4g.small / t9g.small | 2 | 2 GB | ARM |
| c7i-flex.large | 2 | 4 GB | x86 |
| **m7i-flex.large** | 2 | **8 GB** | x86 |

QueryCast runs Postgres with benchmark data plus the API, so 1–2 GB is too small. The likely
choice is `m7i-flex.large` (8 GB). Its price, and how it draws on the credits, will be checked
and approved before anything is created.

**See it yourself:** search bar → **EC2** → left menu **Instances** (empty) and **Security Groups**
(only `default`).

## Step 5 – Prices before choosing a server (Claude, read-only, 2026-12-03)

**What and why:** looked up which instance types the Free plan covers here, and their prices,
so the cost is known before anything is created. Both calls are read-only and free.

```
aws ec2 describe-instance-types --profile querycast --region ap-southeast-2 \
  --filters Name=free-tier-eligible,Values=true
aws pricing get-products --profile querycast --region us-east-1 --service-code AmazonEC2 \
  --filters regionCode=ap-southeast-2, instanceType=<type>, Linux, Shared tenancy   # (abridged)
```
(The Pricing API only lives in us-east-1, but it returns Sydney prices.)

Sydney on-demand prices (USD, from the Pricing API on 2026-12-03):

| Item | Price | If on 24/7 for a month (~720 h) |
|---|---|---|
| m7i-flex.large (2 vCPU, 8 GB, x86) | $0.1197 per hour | ~$86 |
| c7i-flex.large (2 vCPU, 4 GB, x86) | $0.1107 per hour | ~$80 |
| t3.small (2 vCPU, 2 GB, x86, burstable) | $0.0264 per hour | ~$19 |
| t9g.small (2 vCPU, 2 GB, ARM Graviton5, burstable) | $0.0263 per hour | ~$19 |
| t4g.small (2 vCPU, 2 GB, ARM, burstable) | $0.0212 per hour | ~$15 |
| t3.micro (2 vCPU, 1 GB, x86, burstable) | $0.0132 per hour | ~$10 |
| gp3 disk | $0.192 per GB-month | ~$6 for 30 GB |
| Public IPv4 address (in use or idle) | $0.005 per hour | ~$3.60 |

**What it means:** on the Free plan, usage is paid from the $120 credit. An `m7i-flex.large`
running all the time would use the credit up in about 5–6 weeks, so the hosting shape needs a
decision before anything is created (see STATUS.md, part 2).

**See it yourself:** console search bar → **EC2** → **Instance types** (filter "Free tier
eligible"); prices at https://aws.amazon.com/ec2/pricing/on-demand/ (region Asia Pacific (Sydney)).

---

## Step 6 – Hosting decision (Amir, 2026-12-03)

**Option A, "measure big, serve small"**, done as one server that changes size:
1. Launch an `m7i-flex.large` (2 vCPU, 8 GB, steady CPU). Generate the data, measure the
   workload and train the model on it (a few hours, about $1).
2. Stop it, change its type to `t3.small` (2 vCPU, 2 GB, $0.0264/h) and start it again. The disk
   stays the same, so the data, its statistics and the database settings are identical, and the
   model's predictions ("latency on the m7i-flex.large") stay valid.

Approved cost: about **$28/month** always on (t3.small ~$19 + 30 GB disk ~$5.76 + public IP
~$3.60), so the $120 credit lasts about 4 months.

---

## Step 7 – A role so the server can be managed without SSH (Claude, 2026-12-03, free)

**What:** an IAM **role** is an identity that a machine (not a person) can use. This one lets
**AWS Systems Manager (SSM)** run commands on the server. It has one AWS-managed policy,
`AmazonSSMManagedInstanceCore`, and nothing else (it can't read S3, create servers, etc.).
An **instance profile** is the wrapper that attaches a role to an EC2 server.

**Why not SSH?** SSH needs port 22 open to the internet and a private key file to look after.
With SSM, the server's agent connects *out* to AWS, so no inbound port is open at all, and every
command is authorised by your AWS login and recorded by AWS.

```
aws iam create-role --role-name querycast-ec2 --assume-role-policy-document file://ec2-trust.json
    # trust policy: only the EC2 service may use this role
    → arn:aws:iam::<account-id>:role/querycast-ec2
aws iam attach-role-policy --role-name querycast-ec2 \
    --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
aws iam create-instance-profile --instance-profile-name querycast-ec2
aws iam add-role-to-instance-profile --instance-profile-name querycast-ec2 --role-name querycast-ec2
```

**See it yourself:** search bar → **IAM** → **Roles** → `querycast-ec2` → *Permissions* tab.

---

## Step 8 – Firewall (security group) (Claude, 2026-12-03, free)

**What:** security group `querycast-web` (`sg-09dd9af4ac53730d8`) in the default network (VPC
`vpc-00f1d00ca7d0af824`). Inbound: **only TCP 80 and 443** from anywhere. No SSH (22), and the
database port is never published (it's bound to the server's localhost inside Docker).
Port 80 is needed for the free certificate (Let's Encrypt checks it) and to redirect to HTTPS.

```
aws ec2 create-security-group --group-name querycast-web --vpc-id vpc-00f1d00ca7d0af824 \
    --description "QueryCast: HTTP/HTTPS from anywhere; no SSH"      → sg-09dd9af4ac53730d8
aws ec2 authorize-security-group-ingress --group-id sg-09dd9af4ac53730d8 \
    --ip-permissions tcp 80 from 0.0.0.0/0, tcp 443 from 0.0.0.0/0   # (abridged)
```

**See it yourself:** **EC2** → left menu **Security Groups** → `querycast-web` → *Inbound rules*.

---

## Step 9 – Launch the measuring server (Claude, 2026-12-03, **paid: $0.1197/h**)

**What:** one EC2 instance, `querycast` (`i-06532610c18901528`), in `ap-southeast-2a`:

| Setting | Value | Why |
|---|---|---|
| Type | `m7i-flex.large` (2 vCPU, 8 GB) | Steady (non-burstable) CPU, so the measured latencies are stable |
| Image | `ami-06f2a517161a81b87`, Ubuntu 24.04 LTS (owner `099720109477` = Canonical) | Supported until 2029; the SSM agent is preinstalled |
| Disk | 30 GB gp3, **encrypted**, deleted with the instance | Data ~6 GB + Docker images |
| Role | `querycast-ec2` (Step 7) | SSM access, no SSH |
| Firewall | `querycast-web` (Step 8) | Only 80/443 |
| Metadata | IMDSv2 required | Blocks a classic attack where a bug in a web app tricks the server into leaking its role credentials |
| User data | `deploy/ec2-bootstrap.sh` (in the repo) | First-boot script: installs Docker, clones the repo, generates the database passwords **on the server** |

```
aws ec2 describe-images --owners 099720109477 \
    --filters 'Name=name,Values=ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*'
    → newest: ami-06f2a517161a81b87 (ubuntu-noble-24.04-amd64-server-20261203)
aws ec2 run-instances --image-id ami-06f2a517161a81b87 --instance-type m7i-flex.large \
    --subnet-id subnet-0a786bb4da1990fea --security-group-ids sg-09dd9af4ac53730d8 \
    --iam-instance-profile Name=querycast-ec2 --metadata-options HttpTokens=required \
    --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=30,VolumeType=gp3,Encrypted=true}' \
    --user-data file://deploy/ec2-bootstrap.sh --tag-specifications ...   # (abridged)
    → i-06532610c18901528  pending
```
> Git Bash note: it rewrote `/dev/sda1` into a Windows path (`C:/Program Files/Git/dev/sda1`)
> and AWS refused it. Fix: `export MSYS_NO_PATHCONV=1` before AWS commands that contain `/paths`.

**Fixed public address (Elastic IP):** `16.179.62.229` (`eipalloc-0fc81769aadb5d284`). A normal
public IP changes every time the server stops and starts. We will stop it to change its size, and
HTTPS certificates are tied to the name, so we need an address that stays. Same price as any
public IPv4 ($0.005/h).
```
aws ec2 allocate-address --domain vpc           → eipalloc-0fc81769aadb5d284  16.179.62.229
aws ec2 associate-address --instance-id i-06532610c18901528 --allocation-id eipalloc-0fc81769aadb5d284
```

**Talking to the server (SSM Run Command):** every server command below was sent like this:
```
aws ssm send-command --instance-ids i-06532610c18901528 --document-name AWS-RunShellScript \
    --parameters '{"commands":["<shell commands>"]}'
aws ssm get-command-invocation --command-id <id> --instance-id i-06532610c18901528   # output
```
Checked after boot: SSM `Online`; `/var/log/querycast-bootstrap.log` ends with `BOOTSTRAP-DONE`;
Docker 29.10.1, Compose v5.8.1, 7.6 GiB RAM, 2 CPUs, 24 GB free disk; repo at commit `fbf789e`;
`.env` has 3 values, mode `600`, owner root.

**See it yourself:** **EC2** → **Instances** → `querycast`. **Systems Manager** → **Run Command**
→ *Command history* shows every command that was sent. **EC2** → **Elastic IPs**.

---

## Step 10 – Generate the data and measure on the server (Claude, 2026-12-03)

Everything runs inside the project's own Docker image (the `tools` service), so the server
needs no Python:
```
cd /opt/querycast && docker compose up -d --build --wait     # db + api (base file: no memory caps)
docker compose stop api                                       # nothing else touching the db
docker compose --profile tools run -d --name qc-generate tools \
    querycast-data generate --scales xs,s,m,l
```
| Schema | Size | Time on m7i-flex.large |
|---|---|---|
| bench_xs | 21 MB | 0.8 s |
| bench_s | 408 MB | 10.2 s |
| bench_m | 1,626 MB | 89.2 s |
| bench_l | 4,063 MB | 226.9 s |

Then a `CHECKPOINT`, 2 minutes' wait and a check that no autovacuum was running (fresh tables
make the database busy in the background, which would distort timings), and the measurement run
started at 13:15 UTC:
```
docker compose --profile tools run -d --name qc-collect tools \
    querycast-data collect --scales xs,s,m,l --generated 200 --per-generated 4
```

The run finished at 17:21 UTC: **13,392 rows** (13,384 measured, 8 timeouts kept as censored),
4 h 5 min (the laptop took 1 h 48 min with 24 CPUs). The server was on commit `fbf789e`.

---

## Step 11 – Train on the server's measurements (Claude, 2026-12-03)

```
docker compose --profile tools run --rm tools querycast-model train \
    data/datasets/20261203T131532Z --reference-label "AWS m7i-flex.large"
→ Gate: PASSED: q_error_p50_ratio 0.815 CI [0.748, 0.87]; q_error_p90_ratio 0.418 CI [0.29, 0.614]
→ promoted gbm_20261203T172340Z to champion
```
Headline (train on generated templates, test on hand-written): median error 1.23× (baseline
1.50×), p90 2.21× (baseline 5.29×). Result files were copied to the repo through SSM (gzip +
base64 in the command output, SHA-256 checked on both sides) into `reports/stage-3-results/aws-*`.
The model and the dataset stay on the server (git-ignored, as on the laptop).

---

## Step 12 – Resize to the cheap serving size (Claude, 2026-12-03, **now $0.0264/h**)

```
docker compose down                                          # on the server: clean database shutdown
aws ec2 stop-instances --instance-ids i-06532610c18901528
aws ec2 wait instance-stopped --instance-ids i-06532610c18901528
aws ec2 modify-instance-attribute --instance-id i-06532610c18901528 --instance-type '{"Value":"t3.small"}'
aws ec2 start-instances --instance-ids i-06532610c18901528
aws ec2 modify-instance-credit-specification \
    --instance-credit-specifications "InstanceId=i-06532610c18901528,CpuCredits=standard"
→ t3.small  running  16.179.62.229   credits: standard
```
- The type can only change while the server is stopped. The disk (data, statistics, models) and
  the Elastic IP stay.
- **CPU credits:** a `t3` runs at a 20% baseline and saves credits while idle to burst later.
  In `unlimited` mode (the default) it can keep bursting and you pay extra; `standard` means it
  just slows down when credits run out. No surprise charges.
- After the resize: 1.9 GiB RAM + 2 GiB swap, 2 vCPUs.

**See it yourself:** **EC2** → **Instances** → `querycast` → *Instance type* `t3.small`;
*Actions → Instance settings → Change credit specification* shows `standard`.

---

## Step 13 – HTTPS and go live (Claude, 2026-12-03)

```
echo "QC_DOMAIN=16-179-62-229.sslip.io" >> /opt/querycast/.env
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --wait
caddy log → "certificate obtained successfully" (issuer Let's Encrypt)
```
- `sslip.io` turns the name `16-179-62-229.sslip.io` into the IP `16.179.62.229`, so no domain
  purchase was needed. Let's Encrypt connected to port 443 from several places in the world
  (`tls-alpn-01` challenge) to check that we control the name, then issued the certificate
  (valid until 2027-03-03; Caddy renews it automatically).

Checks from the laptop:
| Check | Result |
|---|---|
| `GET /ready` | `{"status":"ready","database":"ok","model":"loaded","data":"ok"}` |
| `GET /api/info` | model `gbm_20261203T172340Z`, reference "AWS m7i-flex.large", **`plans_match_reference: true`** |
| predict (point lookup, scale l) | 200, 0.030 ms (range 0.012–0.073), fast |
| `DROP TABLE plans` / `SELECT pg_sleep(60)` | 422 / 422 (refused) |
| `http://` | 308 redirect to `https://` |

**Live: https://16-179-62-229.sslip.io**

---

## Step 14 – Load test against the live site (Claude, 2026-12-03)

The rate limit (30/min per IP) was raised for 90 seconds, because all test traffic comes from one
IP, then set back to 30 (checked).
```
docker run --rm -v .../evals/load:/scripts:ro -v .../reports/stage-3-results:/out \
    -e BASE_URL=https://16-179-62-229.sslip.io -e OUT=/out/load-live-t3small-from-laptop.json \
    grafana/k6 run --quiet /scripts/predict.js
→ 2,379 predictions, 0 failures; median 398 ms, p95 440 ms, p99 684 ms
```
To see where the time goes:
- `evals/load/server_latency.py` run **on the server** (24 keep-alive requests through Caddy and
  TLS): median **5.8 ms**, max 8.0 ms.
- One TCP round trip from the laptop (India) to Sydney: median **402 ms** (10 tries).

So ~98% of what a user in India waits for is distance. Saved in
`reports/stage-3-results/live-latency-breakdown.json`.

---

## What exists now, and what it costs

| Resource | ID | Cost |
|---|---|---|
| EC2 `t3.small` (standard credits) | `i-06532610c18901528` | $0.0264/h ≈ $19/month |
| 30 GB gp3 disk, encrypted | tagged `querycast-disk` | ≈ $5.76/month |
| Elastic IP `16.179.62.229` | `eipalloc-0fc81769aadb5d284` | $0.005/h ≈ $3.60/month |
| Security group `querycast-web` | `sg-09dd9af4ac53730d8` | free |
| IAM role + instance profile `querycast-ec2` | | free |

About **$28/month**. The measuring phase ran ~4.4 h on `m7i-flex.large` ≈ $0.53.

**To pause spending** (the demo goes offline): `aws ec2 stop-instances --instance-ids
i-06532610c18901528` stops the $19/month part; disk and IP still cost ~$9/month while stopped.
**To remove everything:** terminate the instance (deletes the disk), release the Elastic IP,
then delete the security group and the role.

---

## Step 15 – Stop overnight (Claude, 2026-12-03, at the user's request)

```
aws ec2 stop-instances --instance-ids i-06532610c18901528   → running → stopping → stopped
```
While stopped only the disk and the Elastic IP cost money (~$0.013/h instead of ~$0.04/h). The site
is offline. **Start again:**
```
aws ec2 start-instances --instance-ids i-06532610c18901528
aws ec2 wait instance-running --instance-ids i-06532610c18901528
curl https://16-179-62-229.sslip.io/ready      # containers restart on their own (restart: unless-stopped)
```
Or in the console: **EC2 → Instances → `querycast` → Instance state → Start**.

---

## Step 16 – Start again after the overnight stop (Claude, 2026-12-04, back to ~$0.04/h)

The user refreshed the CLI login (`aws login --profile querycast --region ap-southeast-2`) first.
```
05:31:12Z  aws ec2 start-instances --instance-ids i-06532610c18901528      → stopped → pending
05:31:31Z  aws ec2 wait instance-running                                    → running, t3.small, 16.179.62.229
05:31:35Z  curl https://16-179-62-229.sslip.io/ready                        → {"status":"ready","database":"ok","model":"loaded","data":"ok"}
```
**The first restart since the resize needed no manual step:** about 23 s from "start" to a ready
API. Docker starts on boot (systemd), the containers come back on their own
(`restart: unless-stopped`), and Caddy reuses the certificate saved in its volume. The Elastic IP
kept the address, so the sslip.io name and the certificate still match.

Checks after the start:
| Check | Result |
|---|---|
| `GET /api/info` | model `gbm_20261203T172340Z`, reference "AWS m7i-flex.large", `plans_match_reference: true` |
| predict (point lookup on `subscribers`, scale l) | 200, 0.015 ms (range 0.006–0.035), fast |
| `DROP TABLE subscribers` | 422 (refused) |
| `http://` | 308 redirect to `https://` |

Running costs ~$0.04/h again (~$28/month). Stop it with Step 15's command when not demoing.

---

## Step 17 – Deploy the index advisor (Claude, 2026-12-04, no new cost)

The user approved the push and the deploy ("push it … you are the brain"). Same instance, same
price. Everything ran over SSM Run Command (scripts wrapped in `bash <<'EOF'`, because SSM runs
them with `sh`, which has no `set -o pipefail`).
```
08:52:54Z  git pull --ff-only                                   → 3373510
           QC_ADVISOR_PASSWORD generated on the server (openssl rand -hex 24), appended to .env
           .env: mode 600, owner root; keys POSTGRES_PASSWORD QC_READER_PASSWORD QC_API_PASSWORD
                 QC_DOMAIN QC_ADVISOR_PASSWORD (values never printed)
           docker compose -f docker-compose.yml -f docker-compose.prod.yml build   (~60 s)
08:53:58Z  … up -d --wait                                       → db, api, caddy healthy
           docker compose exec -T db bash -s < docker/postgres/initdb/40-advisor-role.sh
           querycast-data indexes --scales xs,s,m,l --config fk  → bench_m: tuned → fk (others were fk)
```
Checks:
| Check | Result |
|---|---|
| role `querycast_advisor` | exists, connection limit 5 |
| may call `hypopg_create_index` | advisor **yes**; API role **no**; reader **no** (revoked from PUBLIC) |
| `GET /api/info` | `"advisor": true`, `"llm_explanations": false` (no `COFFEE` on the server yet) |
| `POST /api/advise`, 3 queries at scale s | 200 in 1.5 s from India (server-side screening 0.14 s, 21 EXPLAINs): `call_records(started_at)` and `data_sessions(started_at)`; primary-key lookup needs nothing |
| `hypopg_create_index(...)` sent as a query | 422 `function_not_allowed` |
| Memory | db 1 GiB cap, api 122 MiB of 512 MiB, 1.2 GB available on the host |

**Mistake and fix.** `docker compose --profile tools run` with only the base file made Compose
recreate the `db` container *without* the production overlay (no 1 GB memory cap) and the site
answered `/ready` → `unreachable` for ~1 minute. Rerunning `up -d --wait` with both `-f` files
restored it; the API reconnected by itself (no restart needed). **On the server, always pass both
files, also to `run`:**
`docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile tools run --rm -T tools …`
(and add `</dev/null` inside SSM scripts: `run` reads stdin and swallows the rest of the script).

**To turn on LLM explanations (the user does this, so the key never passes through chat or SSM
history):** EC2 → Instances → `querycast` → **Connect** → **Session Manager** → Connect, then
```
sudo sh -c 'printf "Groq key: "; read -r K; echo "COFFEE=$K" >> /opt/querycast/.env'
cd /opt/querycast && sudo docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --wait
```
`/api/info` then shows `"llm_explanations": true`. The advise endpoint is limited to 6 requests
per minute per IP and explanations are cached, which bounds Groq usage.

## Step 18 – Stop for a few weeks (Claude, 2026-12-04, at the user's request)

```
17:15Z  aws ec2 stop-instances --instance-ids i-06532610c18901528   → running → stopping → stopped
```
Before stopping: everything pushed (HEAD `cb0c24b`), CI green, the server running that commit.
Checked what else could cost money: one 30 GB gp3 disk (`vol-09a006351504f204c`), the Elastic IP,
no snapshots, no other instances. While stopped, only the disk (~$5.76/month) and the Elastic IP
(~$3.60/month) cost money: **about $9/month instead of ~$28**. The site is offline. Start again
with Step 15's commands (the address, sslip.io name and certificate stay the same).

## Step 19 – Automatic deployment from GitHub, and the Groq key (Claude, 2026-12-05, no new cost)

The user signed in (`aws login --profile querycast --region ap-southeast-2`) and approved the
changes below. Started the server (Step 15) first.

**1. Let GitHub Actions log in to AWS without stored keys (OIDC).**
```
aws iam create-open-id-connect-provider --url https://token.actions.githubusercontent.com --client-id-list sts.amazonaws.com
aws iam create-role --role-name querycast-github-deploy --assume-role-policy-document file://github-deploy-trust.json
aws iam put-role-policy --role-name querycast-github-deploy --policy-name deploy-over-ssm --policy-document file://github-deploy-policy.json
```
The files are `deploy/aws/*.json` (with the account id filled in). The role:
- can be used only by a GitHub job of this repository running in its `production` environment.
  GitHub now puts immutable ids in the token (`repo:AmirKhan024@163306591/QueryCast@1480878933:
  environment:production`): the first try used the plain name and AWS refused it, so the trust
  policy uses the ids. A renamed or re-created repository with the same name can't use the role.
- can send a shell command to this one instance (`AWS-RunShellScript`) and read the result.
  Commands sent this way run as root, which is why only the `production` environment is trusted.

GitHub side: environment `production` (deployments only from branch `main`) and the repository
variable `AWS_DEPLOY_ROLE_ARN`. Console: **IAM → Identity providers** and **IAM → Roles →
querycast-github-deploy**; GitHub: **Settings → Environments → production**.

**2. How a deploy works** (`.github/workflows/ci.yml`, job `deploy`): after lint, unit,
integration and security jobs pass on `main`, it gets 1-hour credentials, and
`deploy/ci-deploy.sh` checks the server: if it is stopped it skips with a notice (not a failure).
Otherwise it sends `deploy/server-deploy.sh <sha>` over SSM, which fast-forwards to that commit
(never backwards), builds, starts with both compose files and checks `/ready`; if the new version
isn't ready it resets to the previous commit and starts that again.

| Deploy | Result |
|---|---|
| 1st run | refused by AWS (trust policy expected the old token format) → fixed |
| `ca41ddb` | deployed (was `8add7a3`), ready |
| `6d87e68` | deployed (was `ca41ddb`), ready |

**3. The Groq key, without anyone typing or seeing it.**
```
uv run python deploy/put_groq_key.py        # local .env → SSM Parameter Store /querycast/COFFEE (SecureString)
aws iam put-role-policy --role-name querycast-ec2 --policy-name read-groq-key --policy-document file://instance-read-groq-key.json
# over SSM: cd /opt/querycast && bash deploy/server-secrets.sh
```
The key goes to AWS through a temporary file (not a command line), is encrypted with the AWS-managed
key (free), and the server's own role may read only that one parameter. The server has no AWS CLI,
so `server-secrets.sh` uses AWS's `amazon/aws-cli` image. Output shows names only:
`POSTGRES_PASSWORD QC_READER_PASSWORD QC_API_PASSWORD QC_DOMAIN QC_ADVISOR_PASSWORD COFFEE`;
`.env` stays mode 600, owned by root. `/api/info` → `llm_explanations: true`.

The first live LLM answer was rejected by the fact checker: the model wrote "4 790 000" with
thin spaces, and the checker read "4", "790" and "000" as numbers not in the facts. Fixed in the
checker (`6d87e68`, deployed automatically); the same request now returns `source: llm` with every
number checked. Console: **Systems Manager → Parameter Store → /querycast/COFFEE**.

**Cost:** none (IAM, OIDC, standard parameters and the AWS-managed KMS key are free; the
instance ran ~1 h). Then the server was stopped again (Step 15's command).

## Step 20 – Monitoring: Prometheus, Grafana, email alerts (Claude, 2026-12-05, no new cost)

**What runs** (added to `docker-compose.prod.yml`, nothing publishes a port):

| Service | Job | Memory cap / measured |
|---|---|---|
| Prometheus 3.16 | collects metrics every 30 s, keeps 15 days (max 1 GB), evaluates the alert rules | 256 MB / 48 MB |
| Alertmanager 0.35 | turns firing rules into emails through AWS SNS | 64 MB / 18 MB |
| Grafana 13.3 | the public, read-only dashboard at `/grafana/` | 384 MB / 325 MB |
| node-exporter | server CPU, memory, disk | 48 MB / 8 MB |
| postgres-exporter | database up, connections, cache hits (role `querycast_monitor`, `pg_monitor` only) | 64 MB / 13 MB |
| blackbox-exporter | checks `https://<domain>/ready` from outside the API: DNS, certificate, Caddy, API | 32 MB / 14 MB |

Server memory after the deploy: 870 MB of 1,905 MB still available.

**AWS (free: SNS email has 1,000 free notifications a month):**
```
aws sns create-topic --name querycast-alerts
aws sns subscribe --topic-arn arn:aws:sns:ap-southeast-2:<account>:querycast-alerts --protocol email --notification-endpoint <the user's address>
aws iam put-role-policy --role-name querycast-ec2 --policy-name publish-alerts --policy-document file://instance-publish-alerts.json
```
The email address is only in AWS (a subscription), not in the repository. Alertmanager signs its
SNS calls with the server's own role (no stored keys). Console: **SNS → Topics → querycast-alerts**.

**Server `.env`** (over SSM, values generated on the server, never printed): `QC_MONITOR_PASSWORD`,
`QC_GRAFANA_ADMIN_PASSWORD`, `QC_ALERT_TOPIC_ARN`. Then the push deployed `fcac1d8` automatically,
and the monitor role was created with `50-monitor-role.sh`.

**Checks:** all 6 Prometheus targets up; outside HTTPS check succeeds; certificate valid 88 days;
disk 26% free; `pg_up` 1; no alerts firing. Public: `/grafana/` 200, `/metrics` 404.

**Three problems found and fixed:**
1. The first push failed CI: the new database init script ended with `exit 0` when no monitor
   password is set. The postgres image *sources* non-executable init scripts, so the `exit` ended
   its whole setup. Fixed (`fcac1d8`); nothing reached the server (deploys run only after CI passes).
2. **`/metrics` was publicly reachable for about 10 minutes** after the deploy, and `/grafana/`
   returned 404: Caddy was still running the old Caddyfile. `docker compose up` recreates a
   container only when its compose settings change, not when a file it mounts changes. Recreated
   Caddy at once; the metrics hold counts, timings and the model name, no secrets or user input.
   `deploy/server-deploy.sh` now recreates every service whose config file changed (tested).
3. Grafana 13 needs ~250–330 MB; at a 192 MB cap it hit its memory limit. Cap raised to 384 MB,
   with `GOMEMLIMIT` and bundled-plugin downloads disabled.

**Email test (15:40Z):** the user confirmed the SNS subscription; a test alert was sent from
inside Alertmanager (`amtool alert add QueryCastTest …`, command in CLAUDE.md). Alertmanager's
counters: `alertmanager_notifications_total{integration="sns"} 1`, every
`notifications_failed_total` reason 0. Then the server was stopped again (Step 15's command).

## Step 21 – Deploy Stage 5 and take live screenshots (Claude, 2026-12-06, ~$0.04/h while running)

1. The user signed in (`aws login --profile querycast --region ap-southeast-2`). Claude started
   the instance (`aws ec2 start-instances ... i-06532610c18901528`, then `aws ec2 wait
   instance-running`). `/ready` answered `ready` within a minute.
2. Pushed `ff2b70f` (Stage 5 collector + illustrated README). CI run 47637038536: all four jobs
   passed, and the deploy job logged `deploying ff2b70f (was d8be4ee)` → `deployed ff2b70f`.
   `/api/info` afterwards: model `gbm_20261203T172340Z`, `plans_match_reference: true`,
   LLM explanations on.
3. Six minutes of light demo traffic (52 requests, 10 a minute, below the 30-a-minute limit),
   then `python assets/screenshots/take_screenshots.py https://16-179-62-229.sslip.io` saved the
   README screenshots from the live site and the Grafana dashboard. The site's strict CSP
   (`script-src 'self'`) blocked Playwright's own helper scripts, so the screenshot browser uses
   `bypass_csp=True`. That setting is only in the test browser; the site is unchanged.
4. The instance was stopped again after the README deploy (Step 15's command).
