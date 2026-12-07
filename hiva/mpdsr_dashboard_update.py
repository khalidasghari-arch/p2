"""MPDSR presentation/filter extension. Install after the existing admin class."""
import json
from calendar import month_name
from collections import defaultdict
from functools import wraps
from django.core.exceptions import SuspiciousOperation
from django.db.models import Q
from django.contrib.admin.utils import quote
from django.urls import reverse, NoReverseMatch

TYPE_PATH = 'facilityname__facilitytypefk'


def facility_package(name, shortname):
    labels = {str(v or '').strip().upper() for v in (name, shortname)}
    if not any(labels):
        return 'Not recorded'
    return 'EPHS' if labels & {'RH', 'PH', 'REGIONAL HOSPITAL', 'PROVINCIAL HOSPITAL'} else 'BPHS'


def type_catalog(qs):
    rows = qs.order_by().values_list(TYPE_PATH + '_id', TYPE_PATH + '__name', TYPE_PATH + '__shortname').distinct()
    return {pk: {'label': name or short or 'Not recorded', 'package': facility_package(name, short)}
            for pk, name, short in rows}


def selected(request, name):
    return list(dict.fromkeys(v.strip() for v in request.GET.getlist(name) if v.strip()))


def parse_pair(value):
    try:
        pair = json.loads(value)
        if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(v, str) for v in pair):
            raise ValueError
        year, month = pair
        if not year.isascii() or not year.isdigit() or len(year) > 4 or not month.isascii() or not month.isdigit() or not 1 <= int(month) <= 12:
            raise ValueError
        return year, month
    except (ValueError, TypeError):
        raise SuspiciousOperation('Invalid year-month filter')


def filters_and_options(self, request, queryset):
    definitions = [('province', 'Province'), ('facility_package', 'Service package'),
                   ('facility_type', 'Facility type'), ('facility', 'Facility'),
                   ('year_month', 'Gregorian Year–Month')] + list(self.structured)
    filters, dropdowns = {}, []
    paths = dict((name, path) for name, label, path in self.filter_definitions)
    paths['facility_type'] = TYPE_PATH + '_id'
    for name, label in definitions:
        values = selected(request, name)
        if name in ('province', 'facility', 'facility_type'):
            if any(not v.isascii() or not v.isdigit() or len(v) > 18 or int(v) <= 0 for v in values):
                raise SuspiciousOperation('Invalid filter ID')
        if name == 'facility_package' and any(v not in ('EPHS', 'BPHS', 'Not recorded') for v in values):
            raise SuspiciousOperation('Invalid service package')
        choices = []
        if name in ('facility_package', 'facility_type'):
            catalog = type_catalog(queryset)
            if name == 'facility_package':
                choices = [{'value': v, 'label': v} for v in sorted({r['package'] for r in catalog.values()})]
            else:
                choices = [{'value': str(pk), 'label': row['label']} for pk, row in sorted(catalog.items(), key=lambda x: x[1]['label']) if pk is not None]
        elif name == 'year_month':
            pairs = queryset.order_by().values_list('yearmpdsr', 'monthmpdsr').distinct()
            valid = []
            for y, m in pairs:
                try:
                    token = json.dumps([str(y), str(m)], separators=(',', ':'))
                    parse_pair(token)
                    valid.append((int(y), int(m), token))
                except (ValueError, TypeError, SuspiciousOperation):
                    continue
            choices = [{'value': token, 'label': f'{y}-{m:02d} {month_name[m]}'} for y, m, token in sorted(valid)]
            # Keep old bookmarked year/month selections usable without introducing a cross-year cartesian selection.
            if not values:
                years, months = selected(request, 'yearmpdsr'), selected(request, 'monthmpdsr')
                if years or months:
                    values = [c['value'] for c in choices if (not years or parse_pair(c['value'])[0] in years)
                              and (not months or parse_pair(c['value'])[1] in months)]
                    if not values:
                        queryset = queryset.none()
            for value in values:
                parse_pair(value)
        elif name in ('province', 'facility'):
            label_path = 'facilityname__districtfk__provincefk__name' if name == 'province' else 'facilityname__name'
            choices = [{'value': str(pk), 'label': title or str(pk)} for pk, title in
                       queryset.exclude(**{paths[name] + '__isnull': True}).order_by(label_path, paths[name]).values_list(paths[name], label_path).distinct()]
        else:
            raw = queryset.exclude(**{name + '__isnull': True}).exclude(**{name: ''}).order_by().values_list(name, flat=True).distinct()
            choices = [{'value': str(v), 'label': self._label(name, v)} for v in sorted(raw, key=str)]
        filters[name] = values
        dropdowns.append({'name': name, 'label': label, 'value': values, 'multiple': True, 'choices': choices})
        if values:
            if name == 'facility_package':
                ids = [pk for pk, row in catalog.items() if row['package'] in values and pk is not None]
                condition = Q(**{TYPE_PATH + '_id__in': ids})
                if None in catalog and catalog[None]['package'] in values:
                    condition |= Q(**{TYPE_PATH + '__isnull': True})
                queryset = queryset.filter(condition)
            elif name == 'year_month':
                condition = Q(pk__in=[])
                for value in values:
                    y, m = parse_pair(value)
                    condition |= Q(yearmpdsr=y, monthmpdsr=m)
                queryset = queryset.filter(condition)
            else:
                queryset = queryset.filter(**{paths.get(name, name) + '__in': values})
    return queryset, filters, dropdowns


def add_quality_record_links(dashboard_admin, request, data):
    """Append source-record URLs without changing calculations or access rules."""
    table = next((t for t in data['tables'] if t['key'] == 'quality'), None)
    if table is None:
        return
    concrete = dashboard_admin.model._meta.concrete_model
    source_admin = dashboard_admin.admin_site._registry.get(concrete)
    objects = {}
    if source_admin is not None and table['rows']:
        objects = source_admin.get_queryset(request).filter(
            pk__in=[row[0] for row in table['rows']]
        ).in_bulk()
    table['headers'].append('Source record')
    for row in table['rows']:
        url = ''
        obj = objects.get(row[0])
        if obj is not None and source_admin.has_view_or_change_permission(request, obj):
            try:
                path = reverse(
                    f'{dashboard_admin.admin_site.name}:{concrete._meta.app_label}_{concrete._meta.model_name}_change',
                    args=[quote(obj.pk)],
                )
                url = request.build_absolute_uri(path)
            except NoReverseMatch:
                pass
        row.append(url)
    table['note'] += (' View record opens the original data-entry record in a new tab. '
                      'Copy link provides its address for provincial follow-up. Recipients must sign in '
                      'and have access to the record; editing requires their existing change permission.')


def install_mpdsr_dashboard_update(admin_class):
    if admin_class.__dict__.get('_mpdsr_style_installed', False):
        return
    original = admin_class._build_dashboard_data
    admin_class._filters_and_options = filters_and_options
    admin_class.change_list_template = 'admin/mpdsr/dashboard_modern.html'

    @wraps(original)
    def build(self, request):
        data = original(self, request)
        qs, _, _ = self._filters_and_options(request, self._base_queryset(request))
        rows = list(qs.select_related(TYPE_PATH))
        groups, packages = defaultdict(list), defaultdict(list)
        for row in rows:
            typ = row.facilityname.facilitytypefk
            name, short = (typ.name, typ.shortname) if typ else ('', '')
            package = facility_package(name, short)
            groups[(package, name or short or 'Not recorded')].append(row)
            packages[package].append(row)
        note = ('Review rate = 100 × total reviewed / total reported within the same death category and selected facility group. '
                'Rates use pooled counts, not averages of facility percentages. No reported deaths or any invalid source count pair gives N/A. '
                'RH and PH are grouped as EPHS; other recorded facility types are grouped as BPHS for this dashboard. Missing type is Not recorded.')
        for key, title, grouped in [('facility_type_review', 'Review rates by facility type', groups), ('package_review', 'Review rates by service package', packages)]:
            summaries = []
            for group, records in sorted(grouped.items()):
                package, name = group if isinstance(group, tuple) else (group, group)
                result = self._summary(records)
                result.update(label=name, package=package)
                summaries.append(result)
            columns = [('label', 'Facility type' if key == 'facility_type_review' else 'Service package'), ('package', 'Package'), ('facilities', 'Facilities'), ('records', 'Reports')]
            for code, label, _, _ in self.pairs:
                columns += [(code + '_reported', label + ' reported'), (code + '_reviewed', label + ' reviewed'), (code + '_coverage', label + ' review rate (%)')]
            data['tables'].insert(1, self._table(key, title, columns, summaries, note))
            data['charts'].insert(0, self._chart(key, title + ' (%)', summaries, [(code + '_coverage', label) for code, label, _, _ in self.pairs], percent=True))
        # Render all series without an external chart dependency; exact values remain visible.
        colors = ('#07654c', '#32839a', '#a55a20', '#76519a')
        for chart in data['charts']:
            numeric = [float(v) for series in chart['series'] for v in series['data'] if v is not None]
            chart['scale'] = 100 if chart['percent'] else max([1] + numeric)
            chart['groups'] = []
            for i, label in enumerate(chart['labels']):
                bars = []
                for j, series in enumerate(chart['series']):
                    value = series['data'][i]
                    bars.append({'label': series['label'], 'value': value, 'color': colors[j % len(colors)],
                                 'width': format(max(0, float(value or 0)) / chart['scale'] * 100, '.4f')})
                chart['groups'].append({'label': label, 'bars': bars})
        add_quality_record_links(self, request, data)
        data['methodology_note'] += ' ' + note
        return data
    admin_class._build_dashboard_data = build
    admin_class._mpdsr_style_installed = True
