"""Candidate metrics only. No implicit holiday calendar or invented evidence."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def measure(*, fault_at, repair_started_at, safe_at, data_point, calendar, evidence):
    result = {'candidate_rto_hours': 8, 'candidate_rpo_hours': 24,
              'status': 'NOT_MEASURED', 'rto_hours': None, 'rpo_hours': None}
    times = (fault_at, repair_started_at, safe_at, data_point)
    if (any(not isinstance(t, datetime) or t.tzinfo is None for t in times)
            or not evidence.get('earliest_fault_ref') or not evidence.get('core_validation_ref')
            or not evidence.get('restorable_point_ref') or not calendar.get('approval_ref')
            or not calendar.get('version') or not calendar.get('source')
            or evidence.get('planned_shutdown')):
        return result
    if not data_point <= fault_at <= repair_started_at <= safe_at:
        return result
    try:
        zone = ZoneInfo('Asia/Taipei')
    except ZoneInfoNotFoundError:
        # Windows lacks system IANA files. Use the already pinned dateutil's
        # bundled IANA database, never infer holidays or a local OS timezone.
        from dateutil.zoneinfo import get_zonefile_instance
        zone = get_zonefile_instance().get('Asia/Taipei')
        if zone is None:
            return result
    start, end = fault_at.astimezone(zone), safe_at.astimezone(zone)
    days = calendar.get('days', {})
    current, seconds = start.date(), 0
    while current <= end.date():
        key = current.isoformat()
        if type(days.get(key)) is not bool:
            return result  # must explicitly cover holidays and working days
        if days[key]:
            for lower, upper in ((9,12),(13,18)):
                a = max(start, datetime.combine(current, time(lower), zone))
                b = min(end, datetime.combine(current, time(upper), zone))
                seconds += max(0, (b-a).total_seconds())
        current += timedelta(days=1)
    result.update(status='MEASURED', rto_hours=seconds/3600,
                  rpo_hours=(fault_at-data_point).total_seconds()/3600,
                  calendar_version=calendar['version'], calendar_source=calendar['source'],
                  fault_at=fault_at.isoformat(), repair_started_at=repair_started_at.isoformat(),
                  safe_at=safe_at.isoformat(), data_point=data_point.isoformat(),
                  actual_fault_drill=evidence.get('actual_fault_drill') is True)
    # A synthetic test computes durations, but never claims the service met SLA.
    result['target_met'] = (result['rto_hours'] <= 8 and result['rpo_hours'] <= 24
                            if result['actual_fault_drill'] else None)
    return result
