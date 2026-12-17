"""
Time to SLA calculation, ported from the PlexTrac backend so the CSV matches what the platform shows.

Source (product-core-backend):
- apps/plextracapi/src/domains/SLAs/module/utils.ts    -> findingMatchesSLA, calculateTimeFromSLA
- apps/plextracapi/src/domains/SLAs/module/service.ts  -> getNearestSLADataForFinding

Rules:
- an SLA applies to a finding if it is enabled AND the finding's severity is in the SLA's severities AND
  each of finding tags / asset tags / asset criticality match (an empty list on the SLA matches anything)
- if several SLAs apply, the one with the smallest daysToClose wins
- time to SLA = daysToClose - (closedAt or now - createdAt); negative means the SLA was exceeded
"""
import time

DAY_MS = 24 * 60 * 60 * 1000
HOUR_MS = 60 * 60 * 1000


def _string_match(finding_values, sla_values):
    sla_values = sla_values or []
    return len(sla_values) == 0 or len(set(sla_values) & set(finding_values or [])) > 0


def _assets(finding):
    assets = finding.get('affected_assets') or {}
    return [a for a in assets.values() if isinstance(a, dict)]


def finding_matches_sla(finding, sla):
    if not sla.get('enabled'):
        return False
    if finding.get('severity') not in (sla.get('findingSeverity') or []):
        return False

    asset_tags = [tag for a in _assets(finding) for tag in (a.get('tags') or [])]
    asset_criticality = [a['assetCriticality'] for a in _assets(finding) if isinstance(a.get('assetCriticality'), str)]

    return (
        _string_match(finding.get('tags'), sla.get('findingTags'))
        and _string_match(asset_tags, sla.get('assetTags'))
        and _string_match(asset_criticality, sla.get('assetCriticality'))
    )


def nearest_sla(finding, slas):
    """Returns the matching SLA with the smallest daysToClose, or None."""
    matching = [sla for sla in slas if finding_matches_sla(finding, sla)]
    if not matching:
        return None
    return min(matching, key=lambda sla: sla.get('daysToClose', 10000))


def sla_remaining_ms(finding, days_to_close, now_ms=None):
    """Milliseconds left before the SLA is breached (negative = exceeded). None if the finding has no createdAt."""
    created = finding.get('createdAt')
    if not created:
        return None
    end = finding.get('closedAt') or (now_ms if now_ms is not None else int(time.time() * 1000))
    return days_to_close * DAY_MS - (end - created)


def format_sla(remaining_ms):
    """Same text format as the platform, e.g. '3 days and 4 hours' or '-1 day' when exceeded."""
    if remaining_ms is None:
        return 'n/a'
    exceeded = remaining_ms < 0
    remaining = abs(remaining_ms)

    num_days = int(remaining // DAY_MS)
    remaining -= num_days * DAY_MS
    num_hours = int(remaining // HOUR_MS)

    text = '-' if exceeded else ''
    if num_days > 0:
        text += f'{num_days} days' if num_days > 1 else f'{num_days} day'
    if num_hours != 0:
        if num_days > 0:
            text += ' and '
        text += f'{num_hours} hours' if num_hours > 1 else f'{num_hours} hour'
    return text


def describe_sla(remaining_ms, is_closed):
    """
    Spreadsheet-friendly Time to SLA text and SLA State. Unlike the platform's '-3 days' format, the text never
    starts with '-' (Excel would read that as a formula and show #NAME?).

    Open:   ('12 days and 3 hours remaining', 'Within SLA')   / ('4 days overdue', 'Exceeded SLA')
    Closed: ('closed 2 days before deadline', 'Closed Within SLA') / ('closed 5 days late', 'Closed After SLA')
    """
    if remaining_ms is None:
        return '', ''
    duration = format_sla(abs(remaining_ms)) or 'less than 1 hour'
    exceeded = remaining_ms < 0
    if is_closed:
        if exceeded:
            return f'closed {duration} late', 'Closed After SLA'
        return f'closed {duration} before deadline', 'Closed Within SLA'
    if exceeded:
        return f'{duration} overdue', 'Exceeded SLA'
    return f'{duration} remaining', 'Within SLA'
