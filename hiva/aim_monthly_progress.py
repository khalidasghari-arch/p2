"""Read-only, month-by-month PRE-I / POST-I presentation for the AIM dashboards."""
from collections import defaultdict
from calendar import month_name
from decimal import Decimal
from io import BytesIO
from django.core.exceptions import SuspiciousOperation
from django.db import models
from django.urls import reverse, NoReverseMatch
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

SHAMSI = ('', 'Hamal', 'Saur', 'Jauza', 'Saratan', 'Asad', 'Sonbola', 'Mizan', 'Aqrab', 'Qaws', 'Jadi', 'Dalw', 'Hoot')
QBL_FIELDS = ('qbl_0_500', 'qbl_501_999', 'qbl_1000_1499', 'qbl_1500_1999', 'qbl_2000_2499', 'qbl_2500_plus')
RATES = (
    ('qbl_coverage', 'QBL measured among all births (%)', 'qbl_total', 'total_births'),
    ('csection_rate', 'C-section rate (%)', 'births_csection', 'total_births'),
    ('oxytocin_rate', 'Oxytocin rate (%)', 'oxytocin_immediate', 'total_births'),
    ('pph_rate', 'PPH rate (%)', 'pph_total', 'total_births'),
    ('transfer_rate_among_pph', 'Transfers among PPH (%)', 'transfers_out_pph', 'pph_total'),
    ('ai_rate_among_pph', 'Advanced interventions among PPH (%)', 'ai_total', 'pph_total'),
    ('pph_death_rate_among_pph', 'Deaths among PPH (%)', 'maternal_death_pph_transfer', 'pph_total'),
)
NOTE = (
    'Each POST-I month is compared with the selected PRE-I month using only facilities with records in both. '
    'The matched facility set can differ by month. Horizontal bars show all reporting facilities for each month and phase; matched comparisons are identified separately. '
    'Counts are recorded totals, not coverage or proof of clinical improvement. '
    'A zero baseline has no defined relative percentage change; actual change is still shown. '
    'Missing reports and undefined rates are N/A, not zero. PRE_P / PRE-P is displayed as POST-I here; '
    'Stored records are unchanged. QBL total is calculated from the six measured categories, excluding unknown. QBL coverage uses vaginal plus C-section births. All top filters apply, including Period and calendar selections.'
)
HEADERS = ['Indicator', 'Unit', 'PRE-I month', 'POST-I month', 'PRE-I value (matched facilities)',
           'POST-I value (matched facilities)', 'Change', 'Relative change (%)', 'Result',
           'Matched facilities', 'Baseline facilities', 'POST-I facilities', 'PRE-I records (matched)',
           'POST-I records (matched)', 'Coverage / data note']


def phase(value):
    value = str(value or '').upper().replace('_', '').replace('-', '').replace(' ', '')
    if value == 'PREI':
        return 'pre'
    if value in ('PREP', 'POSTI', 'POSTP', 'POSTINTERVENTION'):
        return 'post'
    return None


def month_key(year, month):
    try:
        y, m = int(year), int(month)
        return (y, m) if 1 <= y <= 9999 and 1 <= m <= 12 else None
    except (TypeError, ValueError):
        return None


def month_label(key, calendar):
    names = month_name if calendar == 'gregorian' else SHAMSI
    return f'{key[0]}-{key[1]:02d} {names[key[1]]}'


def registry(admin, is_pph):
    if is_pph:
        fields = [(f.name, str(f.verbose_name)) for f in admin.model._meta.concrete_fields
                  if isinstance(f, (models.IntegerField, models.DecimalField, models.FloatField)) and not f.primary_key]
        definitions = [{'key': k, 'label': label, 'unit': 'Count'} for k, label in fields]
        for item in definitions:
            if item['key'] == 'total_births': item['label'] += ' — corrected: vaginal + C-section'
            if item['key'] == 'pph_total': item['label'] += ' — calculated: indicators 6–9'
        rates = RATES
    else:
        fields = list(admin.indicator_definitions)
        definitions = [{'key': k, 'label': admin._label(k, label),
                        'unit': 'Percent' if k == admin.percentage_field else 'Count'} for k, label in fields]
        rates = admin.rate_definitions
    definitions.extend({'key': k, 'label': label, 'unit': 'Percent'} for k, label, _, _ in rates)
    return fields, definitions, rates


def aggregate(admin, records, is_pph, fields, rates):
    """Use existing indicator definitions and corrected totals; no new clinical denominator."""
    result = {}
    for field, _ in fields:
        values = [r[field] for r in records]
        if not values or any(v is None or v < 0 for v in values):
            result[field] = None
        elif not is_pph and field == admin.percentage_field:
            result[field] = round(float(sum(values) / len(values)), 2)
        else:
            result[field] = sum(values)
    if is_pph:
        for key, components in (
            ('total_births', ('births_vaginal', 'births_csection')),
            ('qbl_total', QBL_FIELDS),
            ('pph_total', ('pph_vaginal_501_999', 'pph_cs_1000_plus', 'pph_referral_in_outside_aim', 'pph_referral_in_aim')),
        ):
            result[key] = (sum(result[f] for f in components)
                           if all(result[f] is not None for f in components) else None)
    for key, _, numerator, denominator in rates:
        n, d = result[numerator], result[denominator]
        result[key] = (round(float(n * 100 / d), 1 if is_pph else 2)
                       if n is not None and d is not None and d > 0 else None)
    if is_pph and any(
        all(r.get(f) is not None and r[f] >= 0 for f in QBL_FIELDS + ('births_vaginal', 'births_csection'))
        and sum(r[f] for f in QBL_FIELDS) > r['births_vaginal'] + r['births_csection']
        for r in records
    ):
        result['qbl_coverage'] = None
    return result


MONTH_HEADERS = ['Indicator', 'Unit', 'Month', 'Phase', 'Value shown in chart', 'Reporting facilities', 'Records', 'Data note']


COVERAGE_NOTE = ('Coverage is assessed against facilities with at least one historical AIM report in your authorized province/facility selection. '
                 'Facilities that have never reported are not identifiable as expected reporters from these records. '
                 'No matching report means no record matches the selected month, phase and ALL top filters; it does not confirm non-submission. '
                 'A report may exist in another phase or outside the selected Period. Reporting status does not establish that every indicator is complete.')
COVERAGE_HEADERS = ['Month', 'Phase', 'Province', 'Facility', 'Facility code', 'Status', 'Records', 'Record IDs']


def reporting_coverage(admin, request, filters, buckets, calendar):
    scope = admin._base_queryset(request)
    for name in ('province', 'facility'):
        scope = admin._filter_value(scope, name, filters.get(name, []))
    prefix = 'aimfacilityname__'
    fields = ['aimfacilityname_id', prefix+'name', prefix+'hfcode',
              prefix+'districtfk__provincefk_id', prefix+'districtfk__provincefk__name']
    facilities = list(scope.order_by().values(*fields).distinct())
    facilities.sort(key=lambda f: (str(f[fields[4]] or ''), str(f[fields[1]] or ''), f[fields[0]] or 0))
    concrete = admin.model._meta.concrete_model
    record_admin = admin.admin_site._registry.get(concrete)
    may_link = record_admin is not None and record_admin.has_view_or_change_permission(request)
    panels, export = [], []
    for key in sorted(set(buckets['pre']) | set(buckets['post'])):
        for stage in ('pre', 'post'):
            groups = buckets[stage].get(key, {})
            if not groups:
                continue
            provinces = {}
            flag = 'PRE-I' if stage == 'pre' else 'POST-I'
            for f in facilities:
                fid, name, code, pid, province = (f[x] for x in fields)
                rows = groups.get(fid, [])
                ids = sorted(r['id'] for r in rows)
                links = []
                if may_link:
                    for pk in ids:
                        try:
                            url = reverse(f'{admin.admin_site.name}:{concrete._meta.app_label}_{concrete._meta.model_name}_change', args=[pk])
                        except NoReverseMatch:
                            continue
                        links.append({'id': pk, 'url': url})
                entry = dict(name=name or 'Unnamed facility', code=code, reported=bool(rows), records=len(rows), links=links, ids=ids)
                group = provinces.setdefault(pid, dict(name=province or 'Province not recorded', reported=0, missing=0, facilities=[]))
                group['facilities'].append(entry)
                group['reported' if rows else 'missing'] += 1
                export.append([month_label(key, calendar), flag, group['name'], entry['name'], code,
                               'Reported' if rows else 'No matching report', len(rows), ', '.join(map(str, ids))])
            panels.append(dict(id=f'coverage-{key[0]}-{key[1]:02d}-{stage}', month=month_label(key, calendar),
                               phase=flag, provinces=list(provinces.values()), reported=len(groups), total=len(facilities)))
    return panels, export


def monthly_bars(admin, buckets, is_pph, fields, indicators, rates, calendar):
    """One observed month/phase per bar, using the same rows for tables/export."""
    charts = [dict(item, points=[]) for item in indicators]
    export_rows = []
    for key in sorted(set(buckets['pre']) | set(buckets['post'])):
        for stage in ('pre', 'post'):
            groups = buckets[stage].get(key, {})
            if not groups:
                continue
            records = [r for rows in groups.values() for r in rows]
            values = aggregate(admin, records, is_pph, fields, rates)
            for chart in charts:
                value = values[chart['key']]
                note = 'All reporting facilities in this month and phase.'
                if any(len(rows) > 1 for rows in groups.values()):
                    note += ' Multiple records per facility-month; check for duplicate reporting.'
                if value is None:
                    note += ' Missing/negative source value or undefined denominator; not zero.'
                point = dict(month=month_label(key, calendar), phase='PRE-I' if stage == 'pre' else 'POST-I',
                             stage=stage, coverage_id=f'coverage-{key[0]}-{key[1]:02d}-{stage}', value=value, facilities=len(groups), records=len(records), note=note)
                chart['points'].append(point)
                export_rows.append([chart['label'], chart['unit'], point['month'], point['phase'],
                                    value, len(groups), len(records), note])
    for chart in charts:
        maximum = max([float(p['value']) for p in chart['points'] if p['value'] is not None] or [0])
        chart['scale'] = max(100, maximum) if chart['unit'] == 'Percent' else max(1, maximum)
        for point in chart['points']:
            point['width'] = format(float(point['value']) / chart['scale'] * 100, '.4f') if point['value'] is not None else '0'
    return charts, export_rows


def build_monthly_progress(admin, request, is_pph, filters):
    calendar = request.GET.get('trend_calendar', 'gregorian')
    if calendar not in ('gregorian', 'shamsi'):
        raise SuspiciousOperation('Invalid trend calendar')
    fields, indicators, rates = registry(admin, is_pph)
    requested_indicator = request.GET.get('trend_indicator', 'qbl_total' if is_pph else 'anc_bp_measured')
    selected = next((d for d in indicators if d['key'] == requested_indicator), None)
    if selected is None:
        raise SuspiciousOperation('Invalid trend indicator')
    year, month = ('gre_year', 'gre_month') if calendar == 'gregorian' else ('shamsiyear', 'shamsimonth')
    queryset = admin._base_queryset(request)
    for name, values in filters.items():
        queryset = admin._filter_value(queryset, name, values)
    names = ['id', 'aimfacilityname_id', year, month, 'bl_progress'] + [f for f, _ in fields]
    buckets = {'pre': defaultdict(lambda: defaultdict(list)), 'post': defaultdict(lambda: defaultdict(list))}
    invalid_dates = unclassified = 0
    for row in queryset.values(*names).iterator(chunk_size=1000):
        p = phase(row['bl_progress'])
        if not p:
            unclassified += 1
            continue
        key = month_key(row[year], row[month])
        if key is None:
            invalid_dates += 1
            continue
        buckets[p][key][row['aimfacilityname_id']].append(row)
    baselines = sorted(buckets['pre'])
    baseline_options = [{'value': f'{y}-{m:02d}', 'label': month_label((y, m), calendar)} for y, m in baselines]
    requested_baseline = request.GET.get('trend_baseline', '')
    baseline = next((key for key, option in zip(baselines, baseline_options) if option['value'] == requested_baseline), None)
    warning = ''
    if baseline is None and baselines:
        baseline = baselines[-1]
        if requested_baseline:
            warning = 'The previous baseline is unavailable under these filters/calendar. The latest available PRE-I month is selected.'
    context = {'calendar': calendar, 'indicators': indicators, 'indicator': selected['key'],
               'indicator_label': selected['label'], 'unit': selected['unit'], 'baseline_options': baseline_options,
               'baseline': f'{baseline[0]}-{baseline[1]:02d}' if baseline else '',
               'baseline_label': month_label(baseline, calendar) if baseline else 'No PRE-I month available',
               'note': NOTE, 'warning': warning, 'rows': [], 'all_rows': [], 'headers': HEADERS,
               'chart': {'labels': [], 'baseline': [], 'post': [], 'facilities': []},
               'invalid_dates': invalid_dates, 'unclassified': unclassified,
               'message': '', 'baseline_facilities': 0, 'baseline_records': 0, 'excluded_earlier_post_records': 0}
    context['coverage'], context['coverage_rows'] = reporting_coverage(admin, request, filters, buckets, calendar)
    context['coverage_note'] = COVERAGE_NOTE
    context['indicator_charts'], context['month_rows'] = monthly_bars(admin, buckets, is_pph, fields, indicators, rates, calendar)
    if not baseline:
        context['message'] = 'No PRE-I records match the filters. Include the PRE-I month and category, then apply filters.'
        return context
    base_groups = buckets['pre'][baseline]
    context['baseline_facilities'] = len(base_groups)
    context['baseline_records'] = sum(len(rows) for rows in base_groups.values())
    context['excluded_earlier_post_records'] = sum(len(rows) for key, groups in buckets['post'].items()
                                                 if key <= baseline for rows in groups.values())
    post_keys = sorted(key for key in buckets['post'] if key > baseline)
    if not post_keys:
        context['message'] = 'No POST-I months after the selected baseline match the filters. Include later POST-I records and apply filters.'
        return context
    # Calendar gaps stay visible as N/A; filters themselves never gain invented months.
    current = baseline
    while current < post_keys[-1]:
        current = (current[0] + 1, 1) if current[1] == 12 else (current[0], current[1] + 1)
        if (current[0] - baseline[0]) * 12 + current[1] - baseline[1] > 240:
            context['message'] = 'Timeline is limited to 240 months. Narrow the selected years to compare a shorter period.'
            break
        post_groups = buckets['post'].get(current, {})
        common = set(base_groups) & set(post_groups)
        before_records = [r for f in common for r in base_groups[f]]
        after_records = [r for f in common for r in post_groups[f]]
        before = aggregate(admin, before_records, is_pph, fields, rates)
        after = aggregate(admin, after_records, is_pph, fields, rates)
        notes = []
        if not post_groups:
            notes.append('No POST-I reports within applied filters; not a zero result.')
        elif not common:
            notes.append('No facility has both baseline and POST-I records for this comparison.')
        if len(common) < len(base_groups):
            notes.append(f'{len(base_groups) - len(common)} baseline facilities have no selected POST-I report this month.')
        if len(post_groups) > len(common):
            notes.append(f'{len(post_groups) - len(common)} POST-I facilities have no selected baseline report and are excluded.')
        if any(len(base_groups[f]) > 1 or len(post_groups[f]) > 1 for f in common):
            notes.append('Multiple records per facility-month are summed; check for duplicate reporting.')
        for item in indicators:
            b, p = before[item['key']], after[item['key']]
            change = round(float(p - b), 2) if b is not None and p is not None else None
            relative = round(float((p - b) / b * 100), 2) if change is not None and b > 0 else None
            result = ('Not comparable' if change is None else 'Increase from zero' if b == 0 and p > 0
                      else 'No change' if change == 0 else 'Increase' if change > 0 else 'Decrease')
            extra = list(notes)
            if common and (b is None or p is None):
                extra.append('Missing/negative source count or undefined denominator; review records.')
            if change is not None and b == 0:
                extra.append('Relative change is undefined because the PRE-I value is zero.')
            row = [item['label'], 'Percentage points for change' if item['unit'] == 'Percent' else 'Count',
                   context['baseline_label'], month_label(current, calendar),
                   b, p, change, relative, result, len(common), len(base_groups), len(post_groups),
                   len(before_records), len(after_records), ' '.join(extra) or 'Same facilities compared in both periods.']
            context['all_rows'].append(row)
            if item['key'] == selected['key']:
                context['rows'].append(row)
                context['chart']['labels'].append(month_label(current, calendar))
                context['chart']['baseline'].append(b)
                context['chart']['post'].append(p)
                context['chart']['facilities'].append(len(common))
    return context


def append_progress_workbook(response, progress):
    """Append comparisons to the existing export without recalculating its sheets."""
    workbook = load_workbook(BytesIO(response.content))
    for name, rows in (('Monthly_Progress', progress['month_rows']), ('All_Indicator_Progress', progress['all_rows']), ('Reporting_Coverage', progress['coverage_rows'])):
        sheet = workbook.create_sheet(name)
        sheet.append(MONTH_HEADERS if name == 'Monthly_Progress' else COVERAGE_HEADERS if name == 'Reporting_Coverage' else HEADERS)
        for row in rows:
            sheet.append(['N/A' if value is None else value for value in row])
        sheet.freeze_panes = 'E2'
        sheet.auto_filter.ref = sheet.dimensions
    for name, key, headers in (
        ('QBL_Coverage', 'qbl_export', ['Month', 'Phase', 'Measured QBL', 'All births', 'Coverage (%)', 'Facilities', 'Flagged records']),
        ('QBL_Validation', 'qbl_validation_export', ['Record', 'Province', 'Facility', 'Month', 'Stored total', 'Calculated total', 'All births', 'Issue']),
    ):
        if key in progress:
            sheet = workbook.create_sheet(name)
            sheet.append(headers)
            for row in progress[key]:
                sheet.append(['N/A' if value is None else value for value in row])
            sheet.freeze_panes = 'A2'
            sheet.auto_filter.ref = sheet.dimensions
    notes = workbook.create_sheet('Progress_Methodology')
    notes.append(['Item', 'Details'])
    for key in ('calendar', 'baseline_label', 'indicator_label', 'baseline_facilities', 'baseline_records',
                'invalid_dates', 'unclassified', 'excluded_earlier_post_records', 'message', 'warning', 'note'):
        notes.append([key.replace('_', ' ').title(), progress[key]])
    notes.append(['Reporting coverage', COVERAGE_NOTE])
    notes.append(['Percent indicators', 'Absolute change is in percentage points. Undefined denominators are N/A in this new comparison.'])
    notes.append(['QBL total', 'Calculated sum of six measured QBL categories, excluding qbl_unknown. Coverage = 100 × measured QBL / (vaginal + C-section births). Negative/missing measured counts or invalid birth denominators yield N/A. Coverage is N/A when any source record has measured QBL exceeding births.'])
    for sheet in workbook.worksheets:
        if sheet.title not in ('Monthly_Progress', 'All_Indicator_Progress', 'Reporting_Coverage', 'Progress_Methodology', 'QBL_Coverage', 'QBL_Validation'):
            continue
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.value = ILLEGAL_CHARACTERS_RE.sub('', cell.value)
                    cell.data_type = 's'
                cell.alignment = Alignment(vertical='top', wrap_text=True)
        for cell in sheet[1]:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='07654C')
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width = min(55, max(16, max(len(str(c.value or '')) for c in col) + 2))
    output = BytesIO()
    workbook.save(output)
    response.content = output.getvalue()
    return response
