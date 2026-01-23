#!/usr/bin/env python
"""
Redis Enterprise Usage Reporter

Exports Redis Enterprise cluster usage data to CSV and sends reports via email.
Designed to be run via cron with minimal output in nominal mode.
"""

import argparse
import base64
import csv
import json
import logging
import os
import smtplib
import sys
from dataclasses import dataclass, field
from datetime import datetime
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate
from pathlib import Path
from typing import Optional

import requests
import urllib3

# Disable SSL warnings for self-signed certificates
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Configure logging
logger = logging.getLogger(__name__)

# Global debug flag
DEBUG_MODE = False


@dataclass
class ClusterConfig:
    """Configuration for a Redis Enterprise cluster."""
    name: str
    host: str
    port: int
    username: str
    password_obfuscated: str
    production: bool = True

    @property
    def password(self) -> str:
        """Decode the obfuscated password."""
        return base64.b64decode(self.password_obfuscated.encode('utf-8')).decode('utf-8')
    
    @property
    def api_base_url(self) -> str:
        """Get the base URL for the cluster API."""
        return f"https://{self.host}:{self.port}/v1"


@dataclass
class SmtpConfig:
    """SMTP server configuration."""
    host: str
    port: int
    username: str
    password_obfuscated: str
    use_tls: bool = True
    
    @property
    def password(self) -> str:
        """Decode the obfuscated password."""
        return base64.b64decode(self.password_obfuscated.encode('utf-8')).decode('utf-8')


@dataclass
class EmailConfig:
    """Email configuration."""
    from_addr: str
    to_addrs: list[str]
    company_name: str
    company_contact: str
    description: str


@dataclass
class Config:
    """Main configuration."""
    clusters: list[ClusterConfig]
    smtp: SmtpConfig
    email: EmailConfig
    reports_directory: str = "reports"


@dataclass
class DatabaseInfo:
    """Information about a Redis database.

    Data sources:
    - config_* fields: from config.json
    - Fields from /v1/usage_report: cluster_name, cluster_uuid, software_version, bdb_uid,
      type, shard_type, dominant_shard_criteria, provisioned_memory, used_memory,
      master_shards_count, no_eviction, persistence, backup, using_redis_search,
      ops_sec, replication, active_active
    - Fields from /v1/license: expiration_date, shards_limit
    - Fields from /v1/bdbs: db_name, version, module_list, sharding, crdt_guid, query_performance_factor
    """
    # From config
    config_cluster_name: str
    config_production: bool
    # From usage_report
    cluster_name: str
    cluster_uuid: str
    software_version: str
    # From license
    expiration_date: str
    shards_limit: int
    # Calculated
    ram_shards_in_use: int
    flash_shards_in_use: int
    # From bdbs (joined on bdb_uid)
    db_name: str
    # From usage_report
    bdb_uid: str
    # From bdbs
    version: str
    # From usage_report
    db_type: str  # 'type' field: core, premium, auto_tiering
    shard_type: str  # micro, normal, large, auto_tiering
    # From bdbs (module_list)
    usage_category: str
    # From usage_report (converted to GB)
    memory_size_gb: float
    memory_usage_gb: float
    # Calculated
    memory_usage_percent: float
    # From usage_report
    ops_sec: int
    no_eviction: bool
    data_persistence: bool  # 'persistence' field from usage_report
    replication: bool
    # From bdbs
    sharding: bool
    # From usage_report
    master_shards_count: int
    crdt: bool  # 'active_active' field from usage_report
    # From bdbs
    crdt_guid: str
    # From usage_report
    using_redis_search: bool
    # From bdbs
    qpf_active: bool
    qpf_scaling_factor: int
    # From usage_report
    backup: bool


@dataclass
class ClusterError:
    """Error information for a cluster."""
    cluster_name: str
    error_message: str


@dataclass
class ReportData:
    """Container for report data."""
    databases: list[DatabaseInfo] = field(default_factory=list)
    errors: list[ClusterError] = field(default_factory=list)


def load_config(config_path: str) -> Config:
    """Load configuration from JSON file."""
    with open(config_path, 'r') as f:
        data = json.load(f)
    
    clusters = [
        ClusterConfig(
            name=c['name'],
            host=c['host'],
            port=c['port'],
            username=c['username'],
            password_obfuscated=c['password_obfuscated'],
            production=c.get('production', True)
        )
        for c in data['clusters']
    ]
    
    smtp = SmtpConfig(
        host=data['smtp']['host'],
        port=data['smtp']['port'],
        username=data['smtp']['username'],
        password_obfuscated=data['smtp']['password_obfuscated'],
        use_tls=data['smtp'].get('use_tls', True)
    )
    
    email = EmailConfig(
        from_addr=data['email']['from'],
        to_addrs=data['email']['to'],
        company_name=data['email']['company_name'],
        company_contact=data['email']['company_contact'],
        description=data['email']['description']
    )
    
    return Config(
        clusters=clusters,
        smtp=smtp,
        email=email,
        reports_directory=data.get('reports_directory', 'reports')
    )


class RedisEnterpriseClient:
    """Client for Redis Enterprise REST API."""

    def __init__(self, cluster: ClusterConfig, timeout: int = 30):
        self.cluster = cluster
        self.timeout = timeout
        self.session = requests.Session()
        self.session.auth = (cluster.username, cluster.password)
        self.session.verify = False  # Self-signed certificates
        self.session.headers.update({'Content-Type': 'application/json'})

    def _get(self, endpoint: str) -> dict:
        """Make a GET request to the API."""
        url = f"{self.cluster.api_base_url}/{endpoint}"
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def _get_raw(self, endpoint: str) -> bytes:
        """Make a GET request and return raw bytes (for gzip/binary responses)."""
        url = f"{self.cluster.api_base_url}/{endpoint}"
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        return response.content

    def get_databases(self) -> list[dict]:
        """Get all databases (bdbs) from the cluster."""
        return self._get("bdbs")

    def get_database_stats(self, db_uid: int) -> dict:
        """Get statistics for a specific database."""
        return self._get(f"bdbs/stats/last/{db_uid}")

    def get_license(self) -> dict:
        """Get cluster license information."""
        return self._get("license")

    def get_cluster(self) -> dict:
        """Get cluster information."""
        return self._get("cluster")

    def get_usage_report(self) -> list[dict]:
        """
        Get the usage report from the cluster.

        Returns NDJSON data parsed into a list of dicts.
        The last line (MD5 hash) is excluded.
        Only the most recent entry per bdb_uid is returned.

        See: https://redis.io/docs/latest/operate/rs/references/rest-api/requests/usage_report/
        """
        import gzip
        import io

        raw_data = self._get_raw("usage_report")

        # Try to decompress if gzip, otherwise use as-is
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw_data)) as f:
                content = f.read().decode('utf-8')
        except gzip.BadGzipFile:
            # Not gzipped, use raw content
            content = raw_data.decode('utf-8')

        # Parse NDJSON (newline-delimited JSON)
        lines = content.strip().split('\n')

        # Remove the last line which is the MD5 hash
        if lines and not lines[-1].startswith('{'):
            lines = lines[:-1]

        # Parse each JSON line
        records = []
        for line in lines:
            line = line.strip()
            if line and line.startswith('{'):
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    logger.warning(f"Failed to parse usage_report line: {line[:100]}...")

        # Keep only the most recent entry per bdb_uid (last occurrence)
        latest_by_bdb = {}
        for record in records:
            bdb_uid = record.get('bdb_uid')
            if bdb_uid:
                latest_by_bdb[bdb_uid] = record

        return list(latest_by_bdb.values())


def bytes_to_gb(value: float) -> float:
    """Convert bytes to gigabytes with 3 decimal places."""
    return round(value / (1024 ** 3), 3)


def bool_to_str(value: bool) -> str:
    """Convert boolean to lowercase string for CSV output."""
    return 'true' if value else 'false'


def fetch_cluster_data(cluster: ClusterConfig) -> tuple[list[DatabaseInfo], Optional[str]]:
    """
    Fetch database information from a cluster.

    Uses /v1/usage_report as primary data source, enriched with /v1/bdbs and /v1/license.
    See: https://redis.io/docs/latest/operate/rs/references/rest-api/requests/usage_report/

    Returns:
        Tuple of (list of DatabaseInfo, error message or None)
    """
    import traceback
    databases = []

    try:
        client = RedisEnterpriseClient(cluster)

        # Get usage report (primary data source)
        try:
            usage_reports = client.get_usage_report()
            if DEBUG_MODE:
                logger.debug(f"API response for {cluster.name} /v1/usage_report:")
                logger.debug(json.dumps(usage_reports, indent=2, default=str))
        except Exception as e:
            logger.error(f"Could not fetch usage_report for {cluster.name}: {e}")
            if DEBUG_MODE:
                logger.debug(f"Full traceback:\n{traceback.format_exc()}")
            return [], f"Failed to fetch usage_report: {str(e)}"

        if not usage_reports:
            logger.warning(f"No usage report data for {cluster.name}")
            return [], None

        # Get license info for expiration date and shards limit
        try:
            license_info = client.get_license()
            if DEBUG_MODE:
                logger.debug(f"API response for {cluster.name} /v1/license:")
                logger.debug(json.dumps(license_info, indent=2, default=str))
            expiration_date = license_info.get('expiration_date', 'N/A')
            shards_limit = license_info.get('shards_limit', 0)
        except Exception as e:
            logger.warning(f"Could not fetch license info for {cluster.name}: {e}")
            if DEBUG_MODE:
                logger.debug(f"Full traceback:\n{traceback.format_exc()}")
            expiration_date = 'N/A'
            shards_limit = 0

        # Get bdbs for additional info (db_name, version, module_list, sharding, crdt_guid, qpf)
        try:
            bdbs = client.get_databases()
            if DEBUG_MODE:
                logger.debug(f"API response for {cluster.name} /v1/bdbs:")
                logger.debug(json.dumps(bdbs, indent=2, default=str))
            # Create lookup by uid (as string for matching with usage_report)
            bdbs_by_uid = {str(bdb['uid']): bdb for bdb in bdbs}
        except Exception as e:
            logger.warning(f"Could not fetch bdbs for {cluster.name}: {e}")
            if DEBUG_MODE:
                logger.debug(f"Full traceback:\n{traceback.format_exc()}")
            bdbs_by_uid = {}

        # Process each usage report entry
        for report in usage_reports:
            bdb_uid = report.get('bdb_uid', '')

            if DEBUG_MODE:
                logger.debug(f"Processing usage_report for bdb_uid={bdb_uid}:")
                logger.debug(json.dumps(report, indent=2, default=str))

            # Get corresponding bdb info
            bdb = bdbs_by_uid.get(bdb_uid, {})

            # Extract from usage_report
            cluster_name = report.get('cluster_name', cluster.name)
            cluster_uuid = report.get('cluster_uuid', '')
            software_version = report.get('software_version', 'N/A')
            db_type = report.get('type', 'core')  # core, premium, auto_tiering
            shard_type = report.get('shard_type', 'normal')  # micro, normal, large, auto_tiering
            provisioned_memory = report.get('provisioned_memory', 0)
            used_memory = report.get('used_memory', 0)
            master_shards_count = report.get('master_shards_count', 0)
            no_eviction = report.get('no_eviction', False)
            persistence = report.get('persistence', False)
            backup = report.get('backup', False)
            using_redis_search = report.get('using_redis_search', False)
            ops_sec = report.get('ops_sec', 0)
            replication = report.get('replication', False)
            active_active = report.get('active_active', False)

            # Extract from bdbs (enrichment)
            db_name = bdb.get('name', f'bdb_{bdb_uid}')
            version = bdb.get('version', 'N/A')
            sharding = bdb.get('sharding', False)
            crdt_guid = bdb.get('crdt_guid', '')

            # Query Performance Factor from bdbs
            qpf = bdb.get('query_performance_factor', {})
            qpf_active = qpf.get('active', False) if isinstance(qpf, dict) else False
            qpf_scaling_factor = qpf.get('scaling_factor', 0) if isinstance(qpf, dict) else 0

            # Determine usage category based on module_list from bdbs
            module_list = bdb.get('module_list', [])
            if module_list:
                module_names = [m.get('module_name', '') for m in module_list if isinstance(m, dict)]
                usage_category = ','.join(module_names) if module_names else 'redis'
            else:
                usage_category = 'redis'

            # Calculate memory values
            memory_size_gb = bytes_to_gb(provisioned_memory)
            memory_usage_gb = bytes_to_gb(used_memory)
            memory_usage_percent = round((used_memory / provisioned_memory * 100), 2) if provisioned_memory > 0 else 0.0

            # Calculate RAM/Flash shards in use based on type
            # auto_tiering = Flash/Auto Tiering
            is_flash = db_type == 'auto_tiering' or shard_type == 'auto_tiering'
            if is_flash:
                ram_shards_in_use = 0
                flash_shards_in_use = master_shards_count * 2 if replication else master_shards_count
            else:
                ram_shards_in_use = master_shards_count * 2 if replication else master_shards_count
                flash_shards_in_use = 0

            db_info = DatabaseInfo(
                config_cluster_name=cluster.name,
                config_production=cluster.production,
                cluster_name=cluster_name,
                cluster_uuid=cluster_uuid,
                software_version=software_version,
                expiration_date=expiration_date,
                shards_limit=shards_limit,
                ram_shards_in_use=ram_shards_in_use,
                flash_shards_in_use=flash_shards_in_use,
                db_name=db_name,
                bdb_uid=bdb_uid,
                version=version,
                db_type=db_type,
                shard_type=shard_type,
                usage_category=usage_category,
                memory_size_gb=memory_size_gb,
                memory_usage_gb=memory_usage_gb,
                memory_usage_percent=memory_usage_percent,
                ops_sec=ops_sec,
                no_eviction=no_eviction,
                data_persistence=persistence,
                replication=replication,
                sharding=sharding,
                master_shards_count=master_shards_count,
                crdt=active_active,
                crdt_guid=crdt_guid,
                using_redis_search=using_redis_search,
                qpf_active=qpf_active,
                qpf_scaling_factor=qpf_scaling_factor,
                backup=backup
            )
            databases.append(db_info)

        logger.info(f"Successfully fetched {len(databases)} databases from {cluster.name}")
        return databases, None

    except requests.exceptions.RequestException as e:
        error_msg = f"API request failed: {str(e)}"
        logger.error(f"Error fetching data from {cluster.name}: {error_msg}")
        if DEBUG_MODE:
            logger.debug(f"Full traceback:\n{traceback.format_exc()}")
        return [], error_msg
    except Exception as e:
        error_msg = f"Unexpected error: {str(e)}"
        logger.error(f"Error fetching data from {cluster.name}: {error_msg}")
        if DEBUG_MODE:
            logger.debug(f"Full traceback:\n{traceback.format_exc()}")
        return [], error_msg


def write_csv_report(report_data: ReportData, filepath: Path) -> None:
    """Write report data to a CSV file.

    Column order and sources:
    - config_cluster_name, config_production: from config.json
    - cluster_name, cluster_uuid, software_version, bdb_uid, type, shard_type,
      memory_size, memory_usage, master_shards_count, no_eviction, persistence,
      backup, using_redis_search, ops_sec, replication, active_active: from /v1/usage_report
    - expiration_date, shards_limit: from /v1/license
    - db_name, version, usage_category, sharding, crdt_guid, qpf_*: from /v1/bdbs
    - ram_shards_in_use, flash_shards_in_use, memory_usage_percent: calculated
    """
    fieldnames = [
        # Config fields
        'config_cluster_name', 'config_production',
        # From usage_report
        'cluster_name', 'cluster_uuid', 'software_version',
        # From license
        'expiration_date', 'shards_limit',
        # Calculated
        'ram_shards_in_use', 'flash_shards_in_use',
        # From bdbs (joined)
        'db_name',
        # From usage_report
        'bdb_uid',
        # From bdbs
        'version',
        # From usage_report
        'type', 'shard_type',
        # From bdbs
        'usage_category',
        # From usage_report (converted to GB)
        'memory_size', 'memory_usage',
        # Calculated
        'memory_usage_percent',
        # From usage_report
        'ops_sec', 'no_eviction', 'data_persistence', 'replication',
        # From bdbs
        'sharding',
        # From usage_report
        'master_shards_count', 'crdt',
        # From bdbs
        'crdt_guid',
        # From usage_report
        'using_redis_search',
        # From bdbs
        'qpf_active', 'qpf_scaling_factor',
        # From usage_report
        'backup'
    ]

    with open(filepath, 'w', newline='') as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()

        for db in report_data.databases:
            writer.writerow({
                'config_cluster_name': db.config_cluster_name,
                'config_production': bool_to_str(db.config_production),
                'cluster_name': db.cluster_name,
                'cluster_uuid': db.cluster_uuid,
                'software_version': db.software_version,
                'expiration_date': db.expiration_date,
                'shards_limit': db.shards_limit,
                'ram_shards_in_use': db.ram_shards_in_use,
                'flash_shards_in_use': db.flash_shards_in_use,
                'db_name': db.db_name,
                'bdb_uid': db.bdb_uid,
                'version': db.version,
                'type': db.db_type,
                'shard_type': db.shard_type,
                'usage_category': db.usage_category,
                'memory_size': db.memory_size_gb,
                'memory_usage': db.memory_usage_gb,
                'memory_usage_percent': db.memory_usage_percent,
                'ops_sec': db.ops_sec,
                'no_eviction': bool_to_str(db.no_eviction),
                'data_persistence': bool_to_str(db.data_persistence),
                'replication': bool_to_str(db.replication),
                'sharding': bool_to_str(db.sharding),
                'master_shards_count': db.master_shards_count,
                'crdt': bool_to_str(db.crdt),
                'crdt_guid': db.crdt_guid,
                'using_redis_search': bool_to_str(db.using_redis_search),
                'qpf_active': bool_to_str(db.qpf_active),
                'qpf_scaling_factor': db.qpf_scaling_factor,
                'backup': bool_to_str(db.backup)
            })

        # Append errors at the end of the file
        if report_data.errors:
            csvfile.write("\n# ERRORS\n")
            for error in report_data.errors:
                csvfile.write(f"# {error.cluster_name}: {error.error_message}\n")

    logger.info(f"CSV report written to {filepath}")


def send_email_report(
    config: Config,
    report_path: Path,
    report_data: ReportData
) -> None:
    """Send the CSV report via email."""
    email_cfg = config.email
    smtp_cfg = config.smtp

    # Create message
    msg = MIMEMultipart()
    msg['From'] = email_cfg.from_addr
    msg['To'] = ', '.join(email_cfg.to_addrs)
    msg['Subject'] = f"{email_cfg.description} - {datetime.now().strftime('%Y-%m-%d')}"
    msg['Date'] = formatdate(localtime=True)

    # Build email body
    total_dbs = len(report_data.databases)
    total_errors = len(report_data.errors)
    clusters_ok = len(config.clusters) - total_errors

    body = f"""
{email_cfg.description}

Company: {email_cfg.company_name}
Contact: {email_cfg.company_contact}
Report Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

Summary:
- Clusters processed: {len(config.clusters)}
- Clusters successful: {clusters_ok}
- Clusters with errors: {total_errors}
- Total databases: {total_dbs}

"""

    if report_data.errors:
        body += "Errors encountered:\n"
        for error in report_data.errors:
            body += f"  - {error.cluster_name}: {error.error_message}\n"
        body += "\n"

    body += f"""
The detailed report is attached as a CSV file.

---
This is an automated report generated by Redis Enterprise Usage Reporter.
"""

    msg.attach(MIMEText(body, 'plain'))

    # Attach CSV file
    with open(report_path, 'rb') as f:
        attachment = MIMEApplication(f.read(), _subtype='csv')
        attachment.add_header(
            'Content-Disposition',
            'attachment',
            filename=report_path.name
        )
        msg.attach(attachment)

    # Send email
    try:
        if smtp_cfg.use_tls:
            server = smtplib.SMTP(smtp_cfg.host, smtp_cfg.port)
            server.starttls()
        else:
            server = smtplib.SMTP_SSL(smtp_cfg.host, smtp_cfg.port)

        server.login(smtp_cfg.username, smtp_cfg.password)
        server.sendmail(email_cfg.from_addr, email_cfg.to_addrs, msg.as_string())
        server.quit()

        logger.info(f"Email sent successfully to {', '.join(email_cfg.to_addrs)}")
    except Exception as e:
        logger.error(f"Failed to send email: {e}")
        raise


def setup_logging(verbose: bool = False, debug: bool = False) -> None:
    """Configure logging for cron-friendly output."""
    global DEBUG_MODE
    DEBUG_MODE = debug

    if debug:
        level = logging.DEBUG
    elif verbose:
        level = logging.INFO
    else:
        level = logging.WARNING

    # Format: only show level and message for cleaner cron logs
    formatter = logging.Formatter(
        '%(asctime)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.addHandler(handler)

    # Also set for our logger
    logger.setLevel(level)


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description='Export Redis Enterprise cluster usage to CSV and send via email.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s                           Use default config.json
  %(prog)s -c /etc/redis/config.json Use custom config file
  %(prog)s -v                        Verbose output for debugging
  %(prog)s --debug                   Debug mode with full API responses and stack traces
  %(prog)s --no-email                Generate report without sending email
"""
    )

    parser.add_argument(
        '-c', '--config',
        default='config.json',
        help='Path to configuration file (default: config.json)'
    )

    parser.add_argument(
        '-v', '--verbose',
        action='store_true',
        help='Enable verbose logging output'
    )

    parser.add_argument(
        '--debug',
        action='store_true',
        help='Enable debug mode with full API responses and stack traces'
    )

    parser.add_argument(
        '--no-email',
        action='store_true',
        help='Generate report without sending email'
    )

    parser.add_argument(
        '-o', '--output',
        help='Custom output filename (default: auto-generated with timestamp)'
    )

    return parser.parse_args()


def main() -> int:
    """Main entry point."""
    args = parse_args()
    setup_logging(args.verbose, args.debug)

    # Load configuration
    try:
        config = load_config(args.config)
        logger.info(f"Loaded configuration from {args.config}")
    except FileNotFoundError:
        logger.error(f"Configuration file not found: {args.config}")
        return 1
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON in configuration file: {e}")
        return 1
    except KeyError as e:
        logger.error(f"Missing required configuration key: {e}")
        return 1

    # Create reports directory
    reports_dir = Path(config.reports_directory)
    reports_dir.mkdir(parents=True, exist_ok=True)

    # Generate report filename
    if args.output:
        report_filename = args.output
    else:
        date_str = datetime.now().strftime('%Y-%m-%d-%H%M%S')
        # Sanitize company name for filename (replace spaces and special chars)
        company_name = config.email.company_name.replace(' ', '_').replace('/', '-')
        report_filename = f"{date_str}-{company_name}-RedisEnterpriseReport.csv"

    report_path = reports_dir / report_filename

    # Fetch data from all clusters
    report_data = ReportData()

    for cluster in config.clusters:
        logger.info(f"Processing cluster: {cluster.name}")
        databases, error = fetch_cluster_data(cluster)

        if error:
            report_data.errors.append(ClusterError(
                cluster_name=cluster.name,
                error_message=error
            ))
        else:
            report_data.databases.extend(databases)

    # Write CSV report
    write_csv_report(report_data, report_path)

    # Send email if not disabled
    if not args.no_email:
        try:
            send_email_report(config, report_path, report_data)
        except Exception as e:
            logger.error(f"Failed to send email report: {e}")
            return 1

    # Summary output (always shown)
    total_errors = len(report_data.errors)
    if total_errors > 0:
        print(f"Report generated with {total_errors} cluster error(s): {report_path}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())