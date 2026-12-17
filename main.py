import csv
import os
import time
from datetime import datetime, timezone

import yaml

import settings
log = settings.log
from auth_utils import *
from sla_utils import nearest_sla, sla_remaining_ms, describe_sla, DAY_MS


CSV_COLUMNS = [
    "Client",
    "Asset",
    "Finding ID",
    "Finding Title",
    "Report",
    "Severity",
    "Status",
    "Asset Status",
    "Assignee",
    "Date Reported (UTC)",
    "Closed Date (UTC)",
    "SLA",
    "SLA Days To Close",
    "Time to SLA",
    "Days to SLA",
    "SLA State",
]


#-----clients-----
def pick_client(clients):
    """Lists the given clients and prompts the user to pick one. Returns [(client_id, client_name)]."""
    for index, (_, name) in enumerate(clients):
        log.info(f'Index: {index+1}   Name: {name}')
    client_index = prompt_user_list("Please enter a client index from the list above.", "Index out of range.", len(clients))
    client = clients[client_index]
    log.info(f'Selected Client: {client_index+1} - {client[1]}')
    return [client]


def handle_get_clients(auth, client_name):
    """
    Decides which clients to export. Returns [(client_id, client_name)].
    - client_name set in config.yaml: exports only that one client (exact name match, case-insensitive;
      falls back to a partial match, and asks you to pick if that is ambiguous or finds nothing)
    - client_name blank: asks whether to export all clients or pick a single one
    """
    log.info(f'Loading clients...')
    response = request_list_clients(auth.base_url, auth.get_auth_headers())
    if type(response) != list or len(response) < 1:
        log.critical(f'Could not retrieve clients from instance, or there are none. Exiting...')
        exit()

    # request_list_clients returns [{"id": "client_1912", "data": [1912, "client name", ...]}, ...]
    clients = sorted([(c['data'][0], c['data'][1]) for c in response], key=lambda c: c[1].lower())
    log.success(f'Found {len(clients)} client(s) in the instance')

    if client_name:
        log.info(f'Looking for client \'{client_name}\' from config...')
        matches = [c for c in clients if c[1].strip().lower() == client_name.lower()]
        if len(matches) == 1:
            log.success(f'Exporting single client \'{matches[0][1]}\'')
            return matches
        matches = [c for c in clients if client_name.lower() in c[1].lower()]
        if len(matches) == 1:
            log.success(f'Exporting single client \'{matches[0][1]}\'')
            return matches
        if len(matches) > 1:
            log.warning(f'\'{client_name}\' matches {len(matches)} clients. Pick one:')
            return pick_client(matches)
        log.warning(f'Could not find a client named \'{client_name}\'. Pick one:')
        return pick_client(clients)

    if prompt_user_options("client_name not set in config. Export ALL clients (a) or a SINGLE client (s)?", "Invalid option", ["a", "s"]) == "s":
        return pick_client(clients)
    return clients


def handle_get_reports(auth, client_id, client_name):
    """Returns [{"id": 500001, "name": "Test Report"}] for a client, or [] if it has none."""
    response = request_list_client_reports(auth.base_url, auth.get_auth_headers(), client_id)
    if type(response) != list:
        log.error(f'Could not list reports for \'{client_name}\'. Skipping client...')
        return []
    return [{"id": x['data'][0], "name": x['data'][1]} for x in response]
#-----end clients-----


#-----sla-----
def handle_get_slas(auth):
    """
    Loads the tenant's SLA benchmarks. Needs the 'View SLA Benchmarks' permission.
    Returns [] (and the SLA columns stay blank) if they cannot be loaded.
    """
    log.info(f'Loading SLA benchmarks...')
    response = request_list_sla_benchmarks(auth.base_url, auth.get_auth_headers())
    if type(response) != dict or type(response.get('data')) != list:
        log.warning(f'Could not load SLA benchmarks (does this user have permission to view SLAs?). SLA columns will be blank.')
        return []
    slas = response['data']
    enabled = [s for s in slas if s.get('enabled')]
    log.success(f'Found {len(slas)} SLA benchmark(s), {len(enabled)} enabled')
    for s in sorted(enabled, key=lambda s: s.get('daysToClose', 0)):
        filters = [f'{label} {s.get(key)}' for key, label in
                   [('findingTags', 'finding tags'), ('assetTags', 'asset tags'), ('assetCriticality', 'asset criticality')] if s.get(key)]
        log.info(f'  SLA \'{s.get("name")}\': {s.get("daysToClose")} days, severities {s.get("findingSeverity")}'
                 + (f', only when {"; ".join(filters)}' if filters else ''))
    covered = {sev for s in enabled for sev in (s.get('findingSeverity') or [])}
    missing = [sev for sev in ["Critical", "High", "Medium", "Low", "Informational"] if sev not in covered]
    if enabled and missing:
        log.info(f'  No enabled SLA covers: {", ".join(missing)} - those findings will show \'No SLA\'')
    return slas
#-----end sla-----


#-----csv rows-----
def format_date(epoch_ms):
    if not epoch_ms:
        return ""
    return datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# a cell starting with one of these is run as a formula by Excel / Google Sheets (CSV injection).
# finding titles come from scanners and user input, so neutralise them with a leading apostrophe.
FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def clean_cell(value):
    if not isinstance(value, str):
        return value
    value = " ".join(value.split())  # trims and collapses stray whitespace / newlines
    if value.startswith(FORMULA_TRIGGERS):
        value = "'" + value
    return value


def finding_to_rows(finding, client_name, report_name, slas, now_ms):
    """
    Converts one PTRAC finding into CSV rows: one row per affected asset,
    or a single row with a blank Asset if the finding has no assets.
    """
    sla = nearest_sla(finding, slas)
    sla_cols = {
        "SLA": "", "SLA Days To Close": "", "Time to SLA": "", "Days to SLA": "", "SLA State": "",
    }
    is_closed = finding.get('status') == 'Closed'
    if sla is not None and is_closed and not finding.get('closedAt'):
        # older data can be Closed with no close date; the platform would count to "now", which is misleading
        sla_cols.update({"SLA": sla.get('name', ""), "SLA Days To Close": sla['daysToClose'],
                         "SLA State": "Closed (no close date)"})
    elif sla is not None:
        remaining = sla_remaining_ms(finding, sla['daysToClose'], now_ms)
        time_text, state = describe_sla(remaining, is_closed)
        sla_cols = {
            "SLA": sla.get('name', ""),
            "SLA Days To Close": sla['daysToClose'],
            "Time to SLA": time_text,
            "Days to SLA": "" if remaining is None else round(remaining / DAY_MS, 2),
            "SLA State": state,
        }
    else:
        sla_cols["SLA State"] = "No SLA" if slas else ""

    base = {
        "Client": client_name,
        "Finding ID": finding.get('flaw_id') or finding.get('id', ""),
        "Finding Title": finding.get('title', ""),
        "Report": finding.get('report_name') or report_name,
        "Severity": finding.get('severity', ""),
        "Status": finding.get('status', ""),
        "Assignee": finding.get('assignedTo') or "",
        "Date Reported (UTC)": format_date(finding.get('reportedAt') or finding.get('createdAt')),
        "Closed Date (UTC)": format_date(finding.get('closedAt')),
        **sla_cols,
    }

    assets = [a for a in (finding.get('affected_assets') or {}).values() if isinstance(a, dict)]
    if not assets:
        rows = [{**base, "Asset": "", "Asset Status": ""}]
    else:
        rows = [{**base, "Asset": a.get('asset', ""), "Asset Status": a.get('status', "")} for a in assets]
    return [{k: clean_cell(v) for k, v in row.items()} for row in rows]
#-----end csv rows-----


def handle_get_max_reports(value):
    """
    Returns the max number of reports to export across the whole run, or None for no limit.
    Uses max_reports from config.yaml if set, otherwise asks (Enter = all reports).
    """
    if value in (None, ""):
        value = prompt_user("Max number of reports to export? Press Enter for ALL reports").strip()
        if value == "":
            return None
    try:
        limit = int(value)
        if limit < 1:
            raise ValueError
    except ValueError:
        log.critical(f'max_reports must be a whole number greater than 0, got \'{value}\'. Exiting...')
        exit()
    return limit


def sanitize_name_for_file(name):
    # certain characters are not allowed in file names
    invalid_chars = ["\\", "/", ":", "*", "?", "\"", "<", ">", "|"]
    new_name = name
    for char in invalid_chars:
        new_name = new_name.replace(char, "")
    return new_name.replace(" ", "_")


if __name__ == '__main__':
    settings.print_script_info()

    with open("config.yaml", 'r') as f:
        args = yaml.safe_load(f) or {}

    auth = Auth(args)
    auth.handle_authentication()

    clients = handle_get_clients(auth, (args.get('client_name') or "").strip())
    slas = handle_get_slas(auth)
    max_reports = handle_get_max_reports(args.get('max_reports'))
    limit_msg = f', stopping after {max_reports} report(s)' if max_reports else ''

    if prompt_user_options(f'Export all findings from {len(clients)} client(s) to CSV{limit_msg}', "Invalid option", ["y", "n"]) != "y":
        exit()

    folder_path = "exported-csvs"
    os.makedirs(folder_path, exist_ok=True)
    file_name = f'findings_export_{time.strftime("%Y_%m_%d_%H_%M_%S", time.localtime(time.time()))}.csv'
    file_path = os.path.join(folder_path, file_name)

    now_ms = int(time.time() * 1000)  # one "now" for the whole run so open-finding SLA times are consistent
    total_reports, failed_reports, total_findings, total_rows = 0, [], 0, 0

    # utf-8-sig so Excel opens non-ASCII characters correctly
    with open(file_path, 'w', newline='', encoding='utf-8-sig') as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_COLUMNS)
        writer.writeheader()

        for c_index, (client_id, client_name) in enumerate(clients):
            if max_reports and total_reports >= max_reports:
                log.info(f'Reached max_reports limit of {max_reports}. Stopping.')
                break
            reports = handle_get_reports(auth, client_id, client_name)
            if max_reports:
                reports = reports[:max_reports - total_reports]
            log.info(f'Client ({c_index+1}/{len(clients)}) \'{client_name}\': {len(reports)} report(s)')

            for r_index, report in enumerate(reports):
                total_reports += 1
                log.info(f'  ({r_index+1}/{len(reports)}) Exporting \'{report["name"]}\'')

                # a corrupted report can return a 502 instead of JSON; skip it and carry on
                ptrac = request_export_report_to_ptrac(auth.base_url, auth.get_auth_headers(), client_id, report['id'])
                if type(ptrac) != dict:
                    log.error(f'  Invalid export response for \'{report["name"]}\'. Skipping...')
                    log.debug(getattr(ptrac, 'text', ptrac))
                    failed_reports.append(f'{client_name} / {report["name"]} ({report["id"]})')
                    continue

                findings = ptrac.get('flaws_array') or []
                for finding in findings:
                    rows = finding_to_rows(finding, client_name, report['name'], slas, now_ms)
                    writer.writerows(rows)
                    total_rows += len(rows)
                total_findings += len(findings)
                log.debug(f'  wrote {len(findings)} findings from \'{report["name"]}\'')

    log.success(f'Exported {total_findings} finding(s) ({total_rows} row(s)) from {total_reports - len(failed_reports)}/{total_reports} report(s) to {file_path}')
    if failed_reports:
        log.warning(f'{len(failed_reports)} report(s) could not be exported:')
        for r in failed_reports:
            log.warning(f'  {r}')
