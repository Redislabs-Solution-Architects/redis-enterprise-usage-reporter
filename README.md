<div align="center">

# 🔴 Redis Enterprise Usage Reporter

[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Redis Enterprise](https://img.shields.io/badge/Redis-Enterprise-red.svg)](https://redis.com/redis-enterprise/)

**Export Redis Enterprise cluster usage data to CSV and send reports via email.**

*Designed for cron automation with minimal output in nominal mode.*

[Features](#features) • [Installation](#installation) • [Configuration](#configuration) • [Usage](#usage) • [CSV Format](#csv-output-format)

</div>

---

## ✨ Features

- 📊 **Multi-cluster support** — Collect usage data from multiple Redis Enterprise clusters
- 📁 **CSV export** — Detailed database information (shards, memory, replication, Flash, CRDT, etc.)
- 🗄️ **Full DB type support** — RAM / Flex / Flash / Active-Active (CRDT)
- 📧 **Email reports** — Send reports via authenticated SMTP
- 🔒 **Secure config** — Obfuscated password storage (base64 encoding)
- 🤖 **Cron-friendly** — Quiet in nominal mode, detailed on errors
- 🐛 **Debug mode** — Full API responses and stack traces
- ⚡ **Fault-tolerant** — Continues processing if a cluster fails (errors logged in CSV)

## Installation

```bash
# Clone the repository
git clone <repository-url>
cd redis-enterprise-usage-reporter

# Create virtual environment (recommended)
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

## Configuration

1. Copy the example configuration file:

```bash
cp config.json.example config.json
```

2. Generate obfuscated passwords:

```bash
python obfuscate_password.py
```

3. Edit `config.json` with your settings:

```json
{
  "clusters": [
    {
      "name": "cluster-prod-01",
      "host": "cluster1.redis.example.com",
      "port": 9443,
      "username": "admin@example.com",
      "password_obfuscated": "BASE64_ENCODED_PASSWORD",
      "production": true
    }
  ],
  "smtp": {
    "host": "smtp.example.com",
    "port": 587,
    "username": "smtp-user@example.com",
    "password_obfuscated": "BASE64_ENCODED_SMTP_PASSWORD",
    "use_tls": true
  },
  "email": {
    "from": "redis-reports@example.com",
    "to": ["ops-team@example.com"],
    "company_name": "ACME Corporation",
    "company_contact": "dba-team@example.com",
    "description": "Weekly Redis Enterprise Usage Report"
  },
  "reports_directory": "reports"
}
```

**Important:** Protect your configuration file:

```bash
chmod 600 config.json
```

## Usage

### Basic Usage

```bash
# Run with default config.json
python redis_usage_reporter.py

# Use custom configuration file
python redis_usage_reporter.py -c /etc/redis/config.json

# Verbose output for debugging
python redis_usage_reporter.py -v

# Debug mode (full API responses and stack traces)
python redis_usage_reporter.py --debug

# Generate report without sending email
python redis_usage_reporter.py --no-email

# Custom output filename
python redis_usage_reporter.py -o custom-report.csv
```

### Command Line Options

| Option | Description |
|--------|-------------|
| `-c, --config` | Path to configuration file (default: `config.json`) |
| `-v, --verbose` | Enable verbose logging output |
| `--debug` | Enable debug mode with full API responses and stack traces |
| `--no-email` | Generate report without sending email |
| `-o, --output` | Custom output filename |

### Cron Setup

Add to crontab for automated weekly reports:

```bash
# Edit crontab
crontab -e

# Run every Monday at 6:00 AM
0 6 * * 1 /path/to/venv/bin/python /path/to/redis_usage_reporter.py -c /path/to/config.json
```

## CSV Output Format

The generated CSV filename follows the format: `YYYY-MM-DD-HHMMSS-COMPANY_NAME-RedisEnterpriseReport.csv`

Example: `2025-12-12-164038-ACME_Corporation-RedisEnterpriseReport.csv`

The CSV contains the following columns (31 columns total):

### Configuration Fields

| Column | Description | Source |
|--------|-------------|--------|
| `config_cluster_name` | Cluster name from configuration file | `config.json` |
| `config_production` | Whether cluster is production (true/false) | `config.json` |

### From `/v1/usage_report` (Primary Data Source)

> **API Documentation:** [Usage Report Requests](https://redis.io/docs/latest/operate/rs/references/rest-api/requests/usage_report/)

| Column | Description | Field in API |
|--------|-------------|--------------|
| `cluster_name` | Cluster FQDN | `cluster_name` |
| `cluster_uuid` | Cluster unique identifier (UUID) | `cluster_uuid` |
| `software_version` | Redis Enterprise Software version | `software_version` |
| `bdb_uid` | Database unique identifier | `bdb_uid` |
| `type` | Database type: `core`, `premium`, `auto_tiering` | `type` |
| `shard_type` | Shard type: `micro`, `normal`, `large`, `auto_tiering` | `shard_type` |
| `memory_size` | Provisioned memory in GB | `provisioned_memory` (converted) |
| `memory_usage` | Used memory in GB | `used_memory` (converted) |
| `master_shards_count` | Number of master shards | `master_shards_count` |
| `ops_sec` | Operations per second | `ops_sec` |
| `no_eviction` | No eviction policy applied | `no_eviction` |
| `data_persistence` | Persistence enabled | `persistence` |
| `replication` | Replication enabled | `replication` |
| `crdt` | Active-Active (CRDT) enabled | `active_active` |
| `using_redis_search` | RediSearch in use | `using_redis_search` |
| `backup` | Periodic backup enabled | `backup` |

### From `/v1/license`

| Column | Description | Field in API |
|--------|-------------|--------------|
| `expiration_date` | License expiration date | `expiration_date` |
| `shards_limit` | Maximum shards allowed by license | `shards_limit` |

### From `/v1/bdbs` (Enrichment)

| Column | Description | Field in API |
|--------|-------------|--------------|
| `db_name` | Database name | `name` |
| `version` | Redis database version | `version` |
| `usage_category` | Modules used (search, json, etc.) or `redis` | `module_list` |
| `sharding` | Sharding enabled | `sharding` |
| `crdt_guid` | CRDT GUID for Active-Active databases | `crdt_guid` |
| `qpf_active` | Query Performance Factor enabled | `query_performance_factor.active` |
| `qpf_scaling_factor` | Query Performance Factor scaling (0-16) | `query_performance_factor.scaling_factor` |

### Calculated Fields

| Column | Description | Calculation |
|--------|-------------|-------------|
| `ram_shards_in_use` | RAM shards consumed | `master_shards_count × 2` if replication, else `master_shards_count` (non-flash DBs) |
| `flash_shards_in_use` | Flash shards consumed | `master_shards_count × 2` if replication, else `master_shards_count` (auto_tiering DBs) |
| `memory_usage_percent` | Memory usage percentage | `(used_memory / provisioned_memory) × 100` |

If errors occur during data collection, they are appended at the end of the CSV file as comments.

## Redis Enterprise REST API Endpoints Used

This tool uses the following Redis Enterprise REST API endpoints:

| Endpoint | Method | Description | Documentation |
|----------|--------|-------------|---------------|
| `/v1/usage_report` | GET | **Primary data source** - Database usage report (NDJSON) | [Usage Report](https://redis.io/docs/latest/operate/rs/references/rest-api/requests/usage_report/) |
| `/v1/license` | GET | Cluster license information | [License](https://redis.io/docs/latest/operate/rs/references/rest-api/requests/license/) |
| `/v1/bdbs` | GET | Database details for enrichment | [BDBs](https://redis.io/docs/latest/operate/rs/references/rest-api/requests/bdbs/) |

> **Note:** The `/v1/usage_report` endpoint returns NDJSON (Newline Delimited JSON) with one entry per database per time interval. This tool extracts only the most recent entry for each database.

Full API documentation: [Redis Enterprise REST API](https://redis.io/docs/latest/operate/rs/references/rest-api/)

## Security Notes

- Passwords are obfuscated using base64 encoding (not encrypted)
- Ensure `config.json` has restricted file permissions (`chmod 600`)
- Consider using environment variables for sensitive data in production
- The tool disables SSL certificate verification for self-signed certificates

## License

GPL v3 - See [LICENSE](LICENSE) file for details.
