"""Confirmed, month-scoped deletion of an upload's currently linked HMIS data."""
from collections import defaultdict

from django.contrib import admin, messages
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count
from django.template.response import TemplateResponse
from django.utils import timezone

from hmis.models import HMISFact, HMISMonthlySummary

SALT = 'hmis.imported-data-delete.v1'


class HMISImportedDataDeletionMixin:
    """Add delete_imported_hmis_data to the existing upload admin's actions."""

    def has_delete_imported_hmis_data_permission(self, request):
        # Read-only managers must never acquire this action through view permission.
        return bool(request.user.is_active and request.user.is_superuser)

    @staticmethod
    def _imported_data_snapshot(upload_ids):
        snapshot = {}
        for label, model in (('facts', HMISFact), ('summaries', HMISMonthlySummary)):
            groups = model.objects.filter(source_upload_id__in=upload_ids).order_by().values(
                'source_upload_id', 'periodcode').annotate(records=Count('pk'))
            for group in groups:
                key = str(group['source_upload_id'])
                period = group['periodcode']
                snapshot.setdefault(key, {}).setdefault(period, {'facts': 0, 'summaries': 0})[label] = group['records']
        return snapshot

    def _deletion_confirmation(self, request, uploads, snapshot, error=''):
        periods = defaultdict(lambda: {'facts': 0, 'summaries': 0})
        for data in snapshot.values():
            for period, counts in data.items():
                for key in ('facts', 'summaries'):
                    periods[period][key] += counts[key]
        rows = []
        for period, counts in sorted(periods.items()):
            label = period[:4] + '-' + period[4:] if len(period) == 6 and period.isdigit() else (period or '(blank period)')
            rows.append(dict(period=period, label=label, **counts))
        ids = sorted(upload.pk for upload in uploads)
        token = signing.dumps({'ids': ids, 'snapshot': snapshot}, salt=SALT, compress=True)
        context = dict(self.admin_site.each_context(request),
            title='Delete imported HMIS data', opts=self.model._meta,
            media=self.media, uploads=uploads, period_rows=rows, error=error,
            snapshot_token=token, action_checkbox_name=ACTION_CHECKBOX_NAME,
            select_across=request.POST.get('select_across', '0'),
            total_facts=sum(row['facts'] for row in rows),
            total_summaries=sum(row['summaries'] for row in rows),
            changelist_url=request.get_full_path())
        return TemplateResponse(request, 'admin/hmis/hmisrawupload/delete_imported_data.html', context)

    @admin.action(permissions=['delete_imported_hmis_data'], description='Delete imported HMIS data…')
    def delete_imported_hmis_data(self, request, queryset):
        if not self.has_delete_imported_hmis_data_permission(request):
            raise PermissionDenied
        uploads = list(queryset.order_by('pk'))
        ids = sorted(upload.pk for upload in uploads)
        if not ids:
            self.message_user(request, 'Select at least one HMIS upload.', level=messages.WARNING)
            return None
        if request.POST.get('confirm_imported_deletion') != 'yes':
            return self._deletion_confirmation(request, uploads, self._imported_data_snapshot(ids))
        try:
            reviewed = signing.loads(request.POST.get('snapshot_token', ''), salt=SALT, max_age=1800)
        except signing.BadSignature:
            return self._deletion_confirmation(request, uploads, self._imported_data_snapshot(ids),
                'The confirmation expired or is invalid. Review the counts and select the months again.')
        if reviewed.get('ids') != ids:
            raise PermissionDenied('The selected uploads changed. Start the action again.')
        if request.POST.get('acknowledge') != 'yes':
            return self._deletion_confirmation(request, uploads, self._imported_data_snapshot(ids),
                'Confirm that you understand the deletion is permanent. No data was deleted.')
        periods = sorted(set(request.POST.getlist('delete_period')))
        known_periods = {period for data in reviewed['snapshot'].values() for period in data}
        if not periods or not set(periods).issubset(known_periods):
            return self._deletion_confirmation(request, uploads, self._imported_data_snapshot(ids),
                'Select at least one of the listed months. No data was deleted.')
        total_facts = total_summaries = 0
        with transaction.atomic():
            # Serialize deletion actions for the same uploads. Lock order is deterministic.
            uploads = list(queryset.select_for_update().order_by('pk'))
            if sorted(upload.pk for upload in uploads) != ids:
                raise PermissionDenied('The selected uploads changed. Start the action again.')
            current = self._imported_data_snapshot(ids)
            if current != reviewed['snapshot']:
                return self._deletion_confirmation(request, uploads, current,
                    'The imported record counts changed since review. Nothing was deleted. Review the new counts and select the months again.')
            for upload in uploads:
                counts = current.get(str(upload.pk), {})
                fact_count = sum(counts.get(period, {}).get('facts', 0) for period in periods)
                summary_count = sum(counts.get(period, {}).get('summaries', 0) for period in periods)
                if not (fact_count or summary_count):
                    continue
                HMISFact.objects.filter(source_upload=upload, periodcode__in=periods).delete()
                HMISMonthlySummary.objects.filter(source_upload=upload, periodcode__in=periods).delete()
                remaining_facts = HMISFact.objects.filter(source_upload=upload).count()
                remaining_summaries = HMISMonthlySummary.objects.filter(source_upload=upload).count()
                entry = dict(at=timezone.now().isoformat(), user_id=request.user.pk,
                    username=request.user.get_username(), periods=[p for p in periods if p in counts],
                    deleted_facts=fact_count, deleted_summaries=summary_count)
                report = dict(upload.report) if isinstance(upload.report, dict) else {'previous_report': upload.report}
                history = report.get('data_deletions', [])
                report['data_deletions'] = (history if isinstance(history, list) else []) + [entry]
                report['current_imported_data'] = dict(facts=remaining_facts, summaries=remaining_summaries)
                report['data_deletion_note'] = 'Upload file and original import statistics retained. See data_deletions for months removed.'
                upload.report = report
                # PENDING means no imported data remains; an import never starts automatically.
                if not remaining_facts and not remaining_summaries:
                    upload.status = 'PENDING'
                upload.save(update_fields=['report', 'status'])
                self.log_change(request, upload, 'Deleted imported HMIS data: ' + str(entry))
                total_facts += fact_count
                total_summaries += summary_count
        self.message_user(request,
            f'Deleted {total_facts:,} indicator records and {total_summaries:,} monthly summaries. '
            'Upload entries and files were retained. Upload the corrected CSV and run Import selected HMIS uploads.',
            level=messages.SUCCESS)
        return None
