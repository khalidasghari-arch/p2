"""Focused AIM-PPH presentation update; uses the existing authorized queryset."""
from functools import wraps
from django.contrib.admin.utils import quote
from django.urls import reverse, NoReverseMatch
from .aim_monthly_progress import QBL_FIELDS, registry, aggregate, month_key, month_label, phase


def qbl_checks(row):
    issues = []
    counts = [row.get(f) for f in QBL_FIELDS]
    measured = sum(counts) if all(v is not None and v >= 0 for v in counts) else None
    births = [row.get(f) for f in ('births_vaginal', 'births_csection')]
    total = sum(births) if all(v is not None and v >= 0 for v in births) else None
    if measured is None:
        issues.append('Missing or negative measured QBL category; calculated total unavailable')
    elif row.get('qbl_total') != measured:
        issues.append('Stored QBL total differs from calculated measured total')
    if total is None:
        issues.append('Missing or negative birth count; coverage unavailable')
    elif total == 0:
        issues.append('Zero births; coverage undefined')
    if measured is not None and total is not None and measured > total:
        issues.append('Measured QBL exceeds all births; coverage withheld')
    return measured, total, '; '.join(issues)


def add_record_links(dashboard_admin, request, issues):
    """Link only records visible in the source model's own admin scope."""
    concrete = dashboard_admin.model._meta.concrete_model
    record_admin = dashboard_admin.admin_site._registry.get(concrete)
    if record_admin is None or not issues:
        return
    objects = record_admin.get_queryset(request).filter(
        pk__in=[row['id'] for row in issues]
    ).in_bulk()
    for row in issues:
        obj = objects.get(row['id'])
        if obj is None or not record_admin.has_view_or_change_permission(request, obj):
            continue
        try:
            row['record_url'] = reverse(
                f'{dashboard_admin.admin_site.name}:{concrete._meta.app_label}_{concrete._meta.model_name}_change',
                args=[quote(obj.pk)],
            )
        except NoReverseMatch:
            # Keep the record number readable if this admin URL is unavailable.
            continue


def install_qbl_update(admin_class):
    """Call AFTER existing AIM dashboard installation and permission updates."""
    if admin_class.__dict__.get('_qbl_update_installed', False):
        return
    original = admin_class._build_dashboard_data

    @wraps(original)
    def build(self, request):
        data = original(self, request)
        qs = self._base_queryset(request)
        for name, values in data['filters'].items():
            qs = self._filter_value(qs, name, values)
        fields, _, rates = registry(self, True)
        names = ['id', 'aimfacilityname__name', 'aimfacilityname__districtfk__provincefk__name',
                 'gre_year', 'gre_month', 'shamsiyear', 'shamsimonth', 'bl_progress']
        records = list(qs.values(*(names + [f for f, _ in fields])))
        totals = aggregate(self, records, True, fields, rates)
        data['kpis']['qbl_total'] = totals['qbl_total']
        for card in data.get('ui_cards', []):
            if card['label'] == 'QBL total':
                card['value'] = totals['qbl_total'] if totals['qbl_total'] is not None else 'N/A'
        progress = data['monthly_progress']
        chart = next(c for c in progress['indicator_charts'] if c['key'] == 'qbl_coverage')
        # The dedicated chart/table below replaces the generic coverage chart.
        progress['indicator_charts'] = [c for c in progress['indicator_charts'] if c['key'] != 'qbl_coverage']
        calendar = progress['calendar']
        yf, mf = ('gre_year', 'gre_month') if calendar == 'gregorian' else ('shamsiyear', 'shamsimonth')
        issues = []
        for row in records:
            measured, births, issue = qbl_checks(row)
            if issue:
                key = month_key(row[yf], row[mf])
                issues.append(dict(id=row['id'], facility=row['aimfacilityname__name'],
                    province=row['aimfacilityname__districtfk__provincefk__name'],
                    month=month_label(key, calendar) if key else 'Invalid date',
                    stored=row['qbl_total'], calculated=measured, births=births, issue=issue))
        add_record_links(self, request, issues)
        for point in chart['points']:
            subset = [r for r in records if (k := month_key(r[yf], r[mf])) is not None
                      and month_label(k, calendar) == point['month'] and phase(r['bl_progress']) == point['stage']]
            values = aggregate(self, subset, True, fields, rates)
            point['measured'], point['births'] = values['qbl_total'], values['total_births']
            point['flags'] = sum(bool(qbl_checks(r)[2]) for r in subset)
        # Remove only the superseded legacy QBL check; preserve all other checks.
        for row in data.get('data_quality_rows', []):
            row['issues'] = '; '.join(x for x in row['issues'].split('; ')
                if x != 'QBL total does not equal QBL category sum')
        data['data_quality_rows'] = [r for r in data.get('data_quality_rows', []) if r['issues']]
        for row in issues:
            data['data_quality_rows'].append(dict(row, district='', hfcode='', period='', bl_progress='', issues=row['issue']))
        for row in data.get('indicator_comparison_rows', []):
            if row['indicator'] != 'QBL total':
                continue
            subset = [r for r in records if r['aimfacilityname__name'] == row['facility']
                      and r['aimfacilityname__districtfk__provincefk__name'] == row['province']]
            before = aggregate(self, [r for r in subset if phase(r['bl_progress']) == 'pre'], True, fields, rates)['qbl_total']
            after = aggregate(self, [r for r in subset if phase(r['bl_progress']) == 'post'], True, fields, rates)['qbl_total']
            change = after - before if before is not None and after is not None else None
            row.update(pre_i=before, pre_p=after, absolute_change=change,
                percent_change_display=(f'{(after-before)*100/before:.1f}%' if change is not None and before > 0 else 'N/A'),
                improvement_status=('Not comparable' if change is None else 'Increase' if change > 0 else 'Decrease' if change < 0 else 'No change'),
                story_use='Review coverage and reporting completeness',
                notes='Calculated measured QBL; unknown excluded. Counts alone do not establish coverage improvement.')
        from .aim_dashboard_update import PPH_TABLES
        for table in data.get('ui_tables', []):
            columns = next(cols for key, title, cols in PPH_TABLES if key == table['key'])
            table['rows'] = [[r.get(key) if r.get(key) is not None else 'N/A' for key, label in columns]
                             for r in data[table['key']]]
        data['qbl_coverage_chart'] = chart
        data['qbl_validation'] = issues
        progress['qbl_export'] = [[p['month'], p['phase'], p['measured'], p['births'], p['value'], p['facilities'], p['flags']] for p in chart['points']]
        progress['qbl_validation_export'] = [[r[k] for k in ('id','province','facility','month','stored','calculated','births','issue')] for r in issues]
        return data
    admin_class._build_dashboard_data = build
    admin_class._qbl_update_installed = True
