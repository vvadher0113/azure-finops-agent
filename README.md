# Azure FinOps Agent

A read-only FinOps agent for Azure **and** the developer tools that now sit on the same bill: GitHub Enterprise, GitHub Copilot, Claude, and Replit. It answers questions like *"what is this cost?"*, *"why did it go up?"*, and *"how do I reduce it?"* with numbers taken from queries, never from the model.

> Status: milestones 1 to 5 done (data, analytics, savings rules, AI agent, portal and deployment). See [Roadmap](#roadmap).

![Portal overview](docs/images/portal-overview.png)

## Design principles

1. **The AI explains, the data decides.** Every number comes from a parameterized query over FOCUS data. The model never writes SQL.
2. **Read-only by design.** The agent finds savings and writes recommendations. People approve and make changes.
3. **One standard format.** All sources are normalized to [FOCUS](https://focus.finops.org/) so Azure and SaaS costs can be compared side by side.
4. **Enterprise-ready.** Runs on Azure AI Foundry with Entra ID and private networking; the model (GPT or Claude) is a setting.

## Architecture

```text
Sources                          Store                    Logic                 Interface
Azure Cost exports (FOCUS) ──┐
Azure Advisor, Resource Graph├──> Parquet + DuckDB ──>  Savings rules ──┐
GitHub and Copilot billing   │    (Azure Data Explorer   Forecasts      ├──> Agent (read-only tools)
Claude and Replit usage   ───┘     at scale)                            │     ├─ Streamlit portal + chat
                                                                        │     ├─ CLI
                                                                        └──── └─ MCP server (Claude Code, Copilot)
```

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

finops generate --out data/demo          # synthetic FOCUS data with planted waste
finops summary --data data/demo --by provider
finops summary --data data/demo --by service --days 30
finops trends --data data/demo --by service --days 14     # this period vs the one before
finops anomalies --data data/demo                          # recent cost spikes
finops forecast --data data/demo                           # month-end forecast
finops savings --data data/demo --out findings.csv         # waste, evidence, monthly savings
pytest
```

### Connect directly to Azure (no export needed)

Grant your identity **Cost Management Reader** on the subscription, sign in with `az login` (or use a managed identity), then:

```bash
pip install -e ".[azure]"
finops pull --subscription <subscription-id> --out data/azure     # last 90 days, read-only
finops trends --data data/azure --by resource_group
```

`pull` uses the Cost Details API one month at a time and retries politely when throttled.

For the savings rules, also pull an inventory from Azure Resource Graph (needs **Reader**):

```bash
finops inventory --subscription <subscription-id> --out data/azure
finops savings --data data/azure
```

## Ask the agent

The agent answers questions by calling eight read-only tools (date range, totals, cost by dimension, period comparison, anomalies, forecast, savings findings, explain a resource). Every number in an answer comes from a tool result.

```bash
pip install -e ".[agent]"

# Claude through the Anthropic API
export ANTHROPIC_API_KEY=...
finops ask "Why did costs go up in the last two weeks, and what can we cut?" --data data/demo --show-tools

# A model in Azure AI Foundry, signed in with Entra ID (no API key)
az login
export AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com
export AZURE_OPENAI_DEPLOYMENT=<deployment-name>
finops ask --provider azure-openai --data data/demo          # interactive session
```

For enterprise use, run the model in your own tenant (Azure AI Foundry with private networking), so cost data never leaves it. `FINOPS_MODEL` picks the Claude model; `ANTHROPIC_BASE_URL` points the Anthropic provider at another endpoint that serves the Messages API.

### Use the tools from Claude Code or GitHub Copilot (MCP)

```bash
claude mcp add finops -- finops mcp --data /path/to/data
```

The same eight tools appear in Claude Code (or any MCP client), marked read-only, so you can ask cost questions from your editor.

## Portal

```bash
pip install -e ".[portal]"
finops portal --data data/demo          # http://localhost:8501
```

| View | Shows |
| --- | --- |
| Overview | Month to date, month-end forecast, daily run rate, savings found, daily cost by provider, biggest movers |
| Billing explorer | Cost by any dimension (service, resource group, tag, region...) for any date range, with CSV download |
| Savings | Every finding with evidence and recommendation, filterable by rule, with CSV download |
| Developer tools | GitHub, Copilot, Claude, and Replit spend, plus inactive seats |
| Ask AI | Chat with the read-only agent (set `FINOPS_PROVIDER` to `anthropic` or `azure-openai`) |

![Savings view](docs/images/portal-savings.png)

## Deploy to Azure

The portal runs as a container on Azure Container Apps, behind Entra ID sign-in, with a managed identity that only ever gets reader roles.

```bash
# Run the container locally (synthetic data is generated on start-up)
docker build -t finops-agent .
docker run -p 8501:8501 finops-agent

# Deploy (Bicep: Log Analytics, managed identity, Container Apps environment and app, Easy Auth)
az group create -n rg-finops -l westus2
export FINOPS_AUTH_CLIENT_ID=<app-registration-client-id>
export FINOPS_AUTH_CLIENT_SECRET=<client-secret>
az deployment group create -g rg-finops --parameters infra/main.bicepparam
```

- **Sign-in:** create an Entra app registration with redirect URI `https://<app-url>/.auth/login/aad/callback` and pass its client ID and secret. Unauthenticated users are sent to sign in.
- **Access to costs:** set `grantSubscriptionReader = true` to give the identity Reader and Cost Management Reader on the subscription (the deployer needs rights to assign roles), or assign them yourself.
- **Image:** tagging `v*` publishes `ghcr.io/vvadher0113/azure-finops-agent` through the release workflow.

### GitHub Actions

| Workflow | Runs | Does |
| --- | --- | --- |
| `ci.yml` | Every push and pull request | Tests on Python 3.11 and 3.12, Bicep build and lint, container build |
| `release.yml` | Tags `v*` | Builds and pushes the image to GitHub Container Registry |
| `deploy.yml` | Manually | Signs in to Azure with OIDC (no stored Azure secrets), runs what-if, then deploys |

Every action is pinned to a full commit SHA. For `deploy.yml`, create a federated credential on an Entra app for this repo's `production` environment and set the repo variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, and `AZURE_RESOURCE_GROUP`.

## Savings rules

| Rule | Finds | Saving estimate | Confidence |
| --- | --- | --- | --- |
| `unattached_disk` | Managed disks not attached to a VM | Full monthly cost | High |
| `stopped_not_deallocated` | VMs stopped but still billed for compute | Full monthly cost | High |
| `oversized_vm` | Running VMs under 5% average CPU | Half the monthly cost (one size down) | Medium |
| `empty_app_service_plan` | App Service plans with no apps | Full monthly cost | High |
| `unassociated_public_ip` | Public IPs attached to nothing | Full monthly cost | High |
| `inactive_seats` | GitHub, Copilot, Claude, Replit seats idle 60+ days | Seats times price | Medium |
| `cost_spike` | Resources whose recent daily cost jumped 30% or more | Extra cost per month | Medium |
| `missing_cost_center_tag` | Resources whose cost cannot be allocated | Governance finding, no direct saving | High |

Rules whose data is missing are skipped and reported, so the same command works on partial real data. Nothing is ever changed: every finding is a recommendation for a person to approve.

### Use your own Azure costs

Either file works; the format is detected automatically:

- **FOCUS export:** Cost Management > Exports > "Cost and usage (FOCUS)" to a storage account.
- **Usage details CSV:** Billing > Invoices > Download usage, or an "Actual cost" export.

Summary views downloaded from Cost analysis are not enough, because they have no daily rows. Then:

```bash
finops import path/to/export-folder --out data/azure
finops summary --data data/azure --by resource_group
```

## Synthetic data

`finops generate` builds 120 days of data for a fictional company (Contoso Dental): about $119K a month across Azure, GitHub, Claude, and Replit. It plants known waste so the rules and the agent can be tested against known answers (`findings.json`):

| Planted finding | Example |
| --- | --- |
| Unattached managed disks | `disk-orphan-01..03` |
| VM stopped but not deallocated | `vm-legacy-test01` |
| Oversized VM (3% CPU) | `vm-erp-batch01` |
| Empty App Service plan | `asp-sandbox-dev` |
| Unassociated public IPs | `pip-unused-01..02` |
| Missing `costCenter` tag | sandbox resources |
| Cost spikes | AKS scale-out, Log Analytics ingestion |
| Inactive tool seats (60+ days) | GitHub, Copilot, Claude, Replit |

All names, IDs, and prices are illustrative.

## Roadmap

| # | Milestone | Status |
| --- | --- | --- |
| 1 | Data layer: FOCUS schema, synthetic generator, Azure export import, DuckDB store | Done |
| 2 | Cost explorer: trends, anomalies, month-end forecast, direct Azure connection | Done |
| 3 | Savings rules with estimated monthly savings, Resource Graph inventory | Done |
| 4 | Agent: read-only tools, Azure AI Foundry or Claude, MCP server | Done |
| 5 | Portal (Streamlit), container, Bicep for Container Apps with Entra sign-in, GitHub Actions with OIDC | Done |
| 6 | Terraform option, scheduled weekly report, Azure Data Explorer for large estates | Planned |

## License

MIT
