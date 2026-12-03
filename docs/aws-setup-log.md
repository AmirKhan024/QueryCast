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
