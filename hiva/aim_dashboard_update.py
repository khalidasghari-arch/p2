"""Presentation/filter-only update installed at the END of hiva/admin.py.
Existing calculation and Excel-export methods remain the source of results.
"""
import json
from calendar import month_name
from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.db.models import Q
from django.http import JsonResponse
from django.template.response import TemplateResponse
from .aim_monthly_progress import build_monthly_progress, append_progress_workbook
from django.contrib.admin import ModelAdmin

FILTERS = (
    ('province', 'Province'), ('facility', 'Facility'),
    ('gregorian_year_month', 'Gregorian Year–Month'),
    ('shamsi_year_month', 'Shamsi Year–Month'),
    ('bl_progress', 'Baseline / Progress'), ('period', 'Period'),
)
PAIRS = {'gregorian_year_month': ('gre_year', 'gre_month'),
         'shamsi_year_month': ('shamsiyear', 'shamsimonth')}
SHAMSI = ('', 'Hamal', 'Saur', 'Jauza', 'Saratan', 'Asad', 'Sonbola',
          'Mizan', 'Aqrab', 'Qaws', 'Jadi', 'Dalw', 'Hoot')


def _encode_pair(year, month):
    return json.dumps([str(year), str(month)], separators=(',', ':'), ensure_ascii=False)


def _decode_pair(value):
    try:
        pair = json.loads(value)
    except (ValueError, TypeError):
        raise SuspiciousOperation('Invalid Year–Month filter')
    if (not isinstance(pair, list) or len(pair) != 2
            or any(not isinstance(v, str) or not v or len(v) > 32 for v in pair)):
        raise SuspiciousOperation('Invalid Year–Month filter')
    return pair


def _pair_label(value, name):
    year, month = _decode_pair(value)
    names = month_name if name == 'gregorian_year_month' else SHAMSI
    label = names[int(month)] if month.isdecimal() and 1 <= int(month) <= 12 else month
    # Keep the stored month code visible: '1' and '01' are not rewritten.
    return f'{year} – {month} {label}'


def _sort_component(value):
    text = str(value)
    return (0, int(text), text) if text.isdecimal() else (1, 0, text)


def _read_filters(self, request):
    result = {name: list(dict.fromkeys(v.strip() for v in request.GET.getlist(name) if v.strip()))
              for name, _ in FILTERS}
    for name in ('province', 'facility'):
        for value in result[name]:
            if not value.isdecimal() or len(value) > 18 or int(value) <= 0:
                raise SuspiciousOperation('Invalid dashboard filter ID')
    for name, (year_field, month_field) in PAIRS.items():
        if result[name]:
            result[name] = list(dict.fromkeys(_encode_pair(*_decode_pair(v)) for v in result[name]))
        elif name not in request.GET and any(v.strip() for field in (year_field, month_field) for v in request.GET.getlist(field)):
            # Preserve old bookmarked links by resolving their constraints to stored pairs.
            qs = self._base_queryset(request)
            for field in (year_field, month_field):
                values = [v.strip() for v in request.GET.getlist(field) if v.strip()]
                if values:
                    qs = qs.filter(**{field + '__in': values})
            pairs = qs.order_by().values_list(year_field, month_field).distinct()
            result[name] = [_encode_pair(y, m) for y, m in pairs if y not in (None, '') and m not in (None, '')]
            if not result[name]:
                # An unmatched old link must remain an empty selection of records, never All.
                result[name] = [_encode_pair('__no_match__', '__no_match__')]
    return result


def _filter_value(self, queryset, name, values):
    if not values:
        return queryset
    paths = {'province': 'aimfacilityname__districtfk__provincefk_id', 'facility': 'aimfacilityname_id'}
    if name in PAIRS:
        year_field, month_field = PAIRS[name]
        condition = Q()
        for value in values:
            year, month = _decode_pair(value)
            condition |= Q(**{year_field: year, month_field: month})
        return queryset.filter(condition)
    return queryset.filter(**{paths.get(name, name) + '__in': values})


def _apply_filters(self, request, queryset):
    filters = self._read_filters(request)
    for name, _ in FILTERS:
        queryset = self._filter_value(queryset, name, filters[name])
    return queryset, filters


def _filter_options(self, base_qs, filters):
    queryset = base_qs.order_by()
    dropdowns = []
    for name, label in FILTERS:
        if name in ('province', 'facility'):
            prefix = 'aimfacilityname__districtfk__provincefk' if name == 'province' else 'aimfacilityname'
            choices = [{'value': str(pk), 'label': title or str(pk)} for pk, title in
                       queryset.exclude(**{prefix + '_id__isnull': True})
                       .values_list(prefix + '_id', prefix + '__name').order_by(prefix + '__name', prefix + '_id').distinct()]
        elif name in PAIRS:
            year_field, month_field = PAIRS[name]
            pairs = [(str(y), str(m)) for y, m in queryset.values_list(year_field, month_field).distinct()
                     if y not in (None, '') and m not in (None, '')]
            pairs.sort(key=lambda p: (_sort_component(p[0]), _sort_component(p[1])))
            choices = [{'value': _encode_pair(y, m), 'label': _pair_label(_encode_pair(y, m), name)} for y, m in pairs]
        else:
            values = queryset.exclude(**{name + '__isnull': True}).exclude(**{name: ''}).values_list(name, flat=True).order_by(name).distinct()
            choices = [{'value': str(v), 'label': str(v)} for v in values]
        selected = set(filters.get(name, []))
        for choice in choices:
            choice['selected'] = choice['value'] in selected
        dropdowns.append({'name': name, 'label': label, 'choices': choices,
                          'selected_count': sum(c['selected'] for c in choices)})
        # Choices for a control depend only on controls BEFORE it.
        queryset = self._filter_value(queryset, name, filters.get(name, []))
    return {'dropdowns': dropdowns}


def _display(value):
    return 'N/A' if value is None else value


def _pph_presentation(data):
    """Map existing outputs to the common layout; no clinical recalculation."""
    cards = (
        ('records', 'Records'), ('facilities', 'Facilities'), ('total_births', 'Corrected total births'),
        ('births_vaginal', 'Vaginal births'), ('births_csection', 'C-sections'),
        ('csection_rate', 'C-section rate (%)'), ('oxytocin_rate', 'Oxytocin rate (%)'),
        ('pph_total', 'Total PPH cases (indicators 6–9)'), ('pph_rate', 'PPH rate (%)'),
        ('qbl_total', 'QBL total'), ('transfers_out_pph', 'Transfers out for PPH'),
        ('transfer_rate_among_pph', 'Transfers among PPH (%)'),
        ('maternal_death_pph_transfer', 'PPH deaths'), ('pph_death_rate_among_pph', 'Deaths among PPH (%)'),
        ('ai_total', 'Advanced interventions'), ('ai_rate_among_pph', 'Advanced interventions among PPH (%)'),
    )
    ui_cards = [{'label': label, 'value': _display(data['kpis'].get(key))} for key, label in cards]
    ui_tables = []
    for key, title, columns in PPH_TABLES:
        ui_tables.append({'key': key, 'title': title, 'headers': [label for field, label in columns],
                          'rows': [[_display(row.get(field)) for field, label in columns] for row in data[key]]})
    chart_specs = (
        ('progress_rates', 'Baseline / progress rate comparison', 'progress', 'bar', True, False),
        ('monthly_trend', 'Monthly AIM-PPH trend', 'month', 'line', False, False),
        ('province_pph', 'Province births, PPH and advanced interventions', 'province', 'bar', False, False),
        ('facility_pph_rate', 'Top facilities by PPH rate', 'facility', 'bar', True, True),
        ('qbl_distribution', 'QBL distribution', 'category', 'bar', False, True),
        ('cause_distribution', 'Top causes of PPH', 'category', 'bar', False, True),
        ('ai_distribution', 'Advanced interventions', 'category', 'bar', False, True),
        ('indicator_comparison', 'PRE-I vs PRE-P selected indicators', 'indicator', 'bar', False, True),
    )
    charts = []
    for key, title, label_field, kind, percent, horizontal in chart_specs:
        rows = data['chart_data'][key]
        series_fields = [f for f in rows[0] if f != label_field] if rows else []
        charts.append({'key': key, 'title': title, 'kind': kind, 'percent': percent, 'horizontal': horizontal,
                       'labels': [r[label_field] for r in rows],
                       'series': [{'label': 'Count' if f == 'value' else f, 'data': [r[f] for r in rows]} for f in series_fields]})
    return ui_cards, ui_tables, charts


def install_aim_dashboard_updates(pph_admin, pee_admin, province_resolver,  all_provinces_resolver=None):
    """Call once after both existing dashboard admin classes have been defined.

    Patches only their filter/view presentation hooks. Original aggregate,
    comparison, quality and export methods are retained.
    """
    for cls, title in ((pph_admin, 'AIM-PPH Dashboard'), (pee_admin, 'AIM-PEE Dashboard')):
        if cls.__dict__.get('_aim_compact_filters_installed', False):
            continue
        original_base = cls._base_queryset
        original_build = cls._build_dashboard_data
        is_pph = cls is pph_admin

        def base(self, request, _original=original_base):
            user = request.user

            if not (
                user.is_authenticated
                and user.is_active
                and user.is_staff
            ):
                return self.model._default_manager.none()

            all_provinces_allowed = (
                user.is_superuser
                or (
                    all_provinces_resolver is not None
                    and all_provinces_resolver(request)
                )
            )

            if all_provinces_allowed:
                # Check authorization BEFORE calling the old restricted
                # queryset. An already-filtered queryset cannot restore
                # records from other provinces.
                return ModelAdmin.get_queryset(
                    self, request
                ).select_related(
                    "aimfacilityname",
                    "aimfacilityname__districtfk",
                    "aimfacilityname__districtfk__provincefk",
                )

            # Preserve restrictions for ordinary provincial users.
            qs = _original(self, request)

            province = province_resolver(request)
            if province is None:
                return qs.none()

            return qs.filter(
                aimfacilityname__districtfk__provincefk=province
            )

        def build(self, request, _original=original_build, _is_pph=is_pph):
            data = _original(self, request)
            data['monthly_progress'] = build_monthly_progress(self, request, _is_pph, data['filters'])
            query = request.GET.copy()
            for key in ('export', 'filter_options', 'gre_year', 'gre_month', 'shamsiyear', 'shamsimonth'):
                query.pop(key, None)
            for name, _ in FILTERS:
                query.setlist(name, data['filters'][name])
            for key in ('calendar', 'indicator', 'baseline'):
                query['trend_' + key] = data['monthly_progress'][key]
            query['export'] = '1'
            data['export_query'] = query.urlencode()
            if _is_pph:
                data['ui_cards'], data['ui_tables'], data['ui_charts'] = _pph_presentation(data)
            else:
                data['ui_cards'], data['ui_tables'], data['ui_charts'] = data['cards'], data['tables'], data['charts']
            return data

        def view(self, request, extra_context=None, _title=title):
            if not self.has_view_permission(request):
                raise PermissionDenied
            if request.GET.get('filter_options') == '1':
                return JsonResponse(self._filter_options(self._base_queryset(request), self._read_filters(request)))
            data = self._build_dashboard_data(request)
            if request.GET.get('export') == '1':
                # Make pair values readable in the existing export's filter notes.
                exported = dict(data)
                exported['filters'] = {name: [_pair_label(v, name) if name in PAIRS else v for v in values]
                                       for name, values in data['filters'].items()}
                return append_progress_workbook(self._export_dashboard_excel(exported), data['monthly_progress'])
            return TemplateResponse(request, 'admin/aim_dashboards/dashboard.html', {
                **self.admin_site.each_context(request), **(extra_context or {}), **data,
                'title': _title, 'opts': self.model._meta})

        cls._base_queryset = base
        cls._read_filters = _read_filters
        cls._filter_value = _filter_value
        cls._apply_filters = _apply_filters
        cls._filter_options = _filter_options
        cls._build_dashboard_data = build
        cls.changelist_view = view
        cls._aim_compact_filters_installed = True


# Columns preserve the existing AIM-PPH Excel tables.
PPH_TABLES = (('progress_rows',
  'Progress',
  [('bl_progress', 'Baseline / Progress'),
   ('records', 'Records'),
   ('facilities', 'Facilities'),
   ('total_births', 'Corrected Total Births'),
   ('births_vaginal', 'Vaginal Births'),
   ('births_csection', 'C-section Births'),
   ('csection_rate', 'C-section Rate %'),
   ('oxytocin_immediate', 'Oxytocin'),
   ('oxytocin_rate', 'Oxytocin Rate %'),
   ('pph_total', '10. Total PPH Cases 6-9'),
   ('pph_rate', 'PPH Rate %'),
   ('transfers_out_pph', 'Transfers Out PPH'),
   ('maternal_death_pph_transfer', 'PPH Deaths'),
   ('ai_total', 'Advanced Interventions'),
   ('ai_rate', 'AI among PPH %')]),
 ('indicator_comparison_rows',
  'Indicator Comparison',
  [('province', 'Province'),
   ('facility', 'Facility Name'),
   ('indicator', 'Indicator'),
   ('pre_i', 'PRE_I'),
   ('pre_p', 'PRE_P'),
   ('absolute_change', 'Absolute Change'),
   ('percent_change_display', 'Percent Change'),
   ('direction', 'Direction'),
   ('improvement_status', 'Improvement Status'),
   ('story_use', 'Story Use'),
   ('notes', 'Notes for Field Verification')]),
 ('province_rows',
  'Province',
  [('province', 'Province'),
   ('records', 'Records'),
   ('facilities', 'Facilities'),
   ('total_births', 'Corrected Total Births'),
   ('births_vaginal', 'Vaginal Births'),
   ('births_csection', 'C-section Births'),
   ('csection_rate', 'C-section Rate %'),
   ('oxytocin_immediate', 'Oxytocin'),
   ('oxytocin_rate', 'Oxytocin Rate %'),
   ('pph_total', '10. Total PPH Cases 6-9'),
   ('pph_rate', 'PPH Rate %'),
   ('transfers_out_pph', 'Transfers Out PPH'),
   ('maternal_death_pph_transfer', 'PPH Deaths'),
   ('ai_total', 'Advanced Interventions'),
   ('ai_rate', 'AI among PPH %')]),
 ('facility_rows',
  'Facility',
  [('province', 'Province'),
   ('district', 'District'),
   ('facility', 'Facility'),
   ('hfcode', 'HF Code'),
   ('records', 'Records'),
   ('total_births', 'Corrected Total Births'),
   ('births_vaginal', 'Vaginal Births'),
   ('births_csection', 'C-section Births'),
   ('csection_rate', 'C-section Rate %'),
   ('oxytocin_immediate', 'Oxytocin'),
   ('oxytocin_rate', 'Oxytocin Rate %'),
   ('pph_total', '10. Total PPH Cases 6-9'),
   ('pph_rate', 'PPH Rate %'),
   ('transfers_out_pph', 'Transfers Out PPH'),
   ('maternal_death_pph_transfer', 'PPH Deaths'),
   ('ai_total', 'Advanced Interventions'),
   ('ai_rate', 'AI among PPH %'),
   ('interpretation', 'Interpretation')]),
 ('monthly_rows',
  'Monthly',
  [('gre_year', 'Gregorian Year'),
   ('gre_month', 'Gregorian Month'),
   ('period', 'Period'),
   ('records', 'Records'),
   ('facilities', 'Facilities'),
   ('total_births', 'Corrected Total Births'),
   ('births_vaginal', 'Vaginal Births'),
   ('births_csection', 'C-section Births'),
   ('csection_rate', 'C-section Rate %'),
   ('oxytocin_immediate', 'Oxytocin'),
   ('oxytocin_rate', 'Oxytocin Rate %'),
   ('pph_total', '10. Total PPH Cases 6-9'),
   ('pph_rate', 'PPH Rate %'),
   ('transfers_out_pph', 'Transfers Out PPH'),
   ('maternal_death_pph_transfer', 'PPH Deaths'),
   ('ai_total', 'Advanced Interventions'),
   ('ai_rate', 'AI among PPH %')]),
 ('qbl_rows', 'Qbl', [('category', 'QBL Category'), ('value', 'Count')]),
 ('cause_rows', 'Cause', [('category', 'Cause of PPH'), ('value', 'Count')]),
 ('ai_rows', 'Ai', [('category', 'Advanced Intervention'), ('value', 'Count')]),
 ('data_quality_rows',
  'Data Quality',
  [('id', 'Record ID'),
   ('province', 'Province'),
   ('district', 'District'),
   ('facility', 'Facility'),
   ('hfcode', 'HF Code'),
   ('period', 'Period'),
   ('bl_progress', 'Baseline / Progress'),
   ('issues', 'Issue')]))
