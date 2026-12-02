"""HQIP comparisons using the existing dashboard's criterion/standard rollups."""
from collections import defaultdict
from datetime import date
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse


def progress_context(admin, request):
    if not admin.has_view_permission(request):
        raise PermissionDenied
    # Explicit fail-closed province check supplements the inherited admin mixin.
    allowed = admin.get_queryset(request)
    from .admin import can_view_all_provinces, user_province
    if not can_view_all_provinces(request):
        province = user_province(request)
        pid = getattr(province, 'pk', province)
        allowed = allowed.filter(facilityfk__districtfk__provincefk_id=pid) if pid else allowed.none()
    filters = {}
    errors = []
    multi_keys = ('province', 'district', 'facility_type', 'facility', 'area', 'section', 'standard', 'criterion')
    for key in multi_keys:
        values = [v.strip() for v in request.GET.getlist(key) if v.strip()]
        filters[key] = list(dict.fromkeys(v for v in values if v.isascii() and v.isdigit()))
        if len(filters[key]) != len(set(values)):
            errors.append('Invalid filter value. Reset the filters and try again.')
    for key in ('baseline', 'comparison'):
        value = request.GET.get(key, '').strip()
        filters[key] = value if value.isascii() and value.isdigit() else ''
        if value and not filters[key]:
            errors.append('Invalid filter value. Reset the filters and try again.')
    def options(qs, path):
        return [{'id':pk, 'name':name} for pk,name in qs.order_by(path+'__name',path+'__pk').values_list(path+'__pk',path+'__name').distinct()]
    provinces = options(allowed, 'facilityfk__districtfk__provincefk')
    headers = allowed
    for key,path in (('province','facilityfk__districtfk__provincefk_id'),('district','facilityfk__districtfk_id'),('facility_type','facilityfk__facilitytypefk_id'),('facility','facilityfk_id'),('area','areafk_id')):
        if key == 'district':
            districts = options(headers, 'facilityfk__districtfk')
        if key == 'facility_type':
            facility_types = options(headers, 'facilityfk__facilitytypefk')
        if key == 'facility':
            facilities = options(headers, 'facilityfk')
        if key == 'area':
            areas = options(headers, 'areafk')
        if filters[key]:
            headers = headers.filter(**{path+"__in":filters[key]})
    from .models import HQIPAssessment
    from django.db.models import F
    detail_options = {}
    for key,path in (('section','criteriafk__standardfk__sectionfk'),('standard','criteriafk__standardfk'),('criterion','criteriafk')):
        lines = HQIPAssessment.objects.filter(header__in=headers, criteriafk__standardfk__sectionfk__areafk_id=F('header__areafk_id'))
        if key != 'section' and filters['section']: lines = lines.filter(criteriafk__standardfk__sectionfk_id__in=filters['section'])
        if key == 'criterion' and filters['standard']: lines = lines.filter(criteriafk__standardfk_id__in=filters['standard'])
        detail_options[key+'_options'] = sort_hierarchy(options(lines,path), key)
        # Apply earlier choices to dependent option lists; full selection below.
        if filters[key]:
            headers = headers.filter(pk__in=lines.filter(**{path+'_id__in':filters[key]}).values('header_id'))
    # Chronology is the earliest recorded assessment date, not a guessed round ID.
    rounds_by_id = {}
    for rid,name,day in headers.order_by('assessmentdate','assessmenttype_id').values_list('assessmenttype_id','assessmenttype__name','assessmentdate'):
        rounds_by_id.setdefault(rid, {'id':rid,'name':name,'first_date':day})
    rounds = list(rounds_by_id.values())
    requested = [] if request.GET.get('all_rounds') == '1' else request.GET.getlist('rounds')
    # Keep older two-round URLs working. With no selection, include future rounds automatically.
    if not requested and request.GET.get('all_rounds') != '1' and (filters['baseline'] or filters['comparison']):
        requested = [v for v in (filters['baseline'], filters['comparison']) if v]
        if len(requested)==2 and requested[0]==requested[1]:
            errors.append('Choose different assessment rounds.')
    if any(not value.isdigit() or int(value) not in rounds_by_id for value in requested):
        errors.append('A selected round is unavailable in this scope. Reset the round selection.')
    selected_ids = {int(value) for value in requested if value.isdigit()}
    selected_rounds = [r for r in rounds if not requested or r['id'] in selected_ids]
    for r in rounds:
        r['selected'] = r in selected_rounds
    baseline = selected_rounds[0] if selected_rounds else None
    comparison = selected_rounds[-1] if selected_rounds else None
    if not selected_rounds:
        errors.append('No assessment rounds with data are available in the selected scope.')
    filters['baseline'] = str(baseline['id']) if baseline else ''
    filters['comparison'] = str(comparison['id']) if comparison else ''
    groups = [{'key':'thematic','title':'Progress by thematic area','rows':[]},
              {'key':'province','title':'Progress by province','rows':[]},
              {'key':'facility_type','title':'Progress by facility type','label':'Facility types','rows':[]},
              {'key':'facility','title':'Progress by health facility','label':'Health facilities','detail':True,'rows':[]},
              {'key':'section','title':'Progress by section','label':'Sections','detail':True,'rows':[]},
              {'key':'standard','title':'Progress by standard','label':'Standards','detail':True,'rows':[]},
              {'key':'criterion','title':'Progress by verification criterion','label':'Verification criteria','detail':True,'rows':[]}]
    valid_tabs={'thematic','province','facility_type','facility','section','standard','criterion','cross','narration'}
    active_tab=request.GET.get('active_tab','thematic')
    if active_tab not in valid_tabs:active_tab='thematic'
    full_export=request.GET.get('export')=='excel'
    loaded_tabs=sorted(valid_tabs) if full_export else [active_tab]
    data = {'active_tab':active_tab,'loaded_tabs':loaded_tabs,**detail_options,'assessment_rows':[],'narrative_rows':[],'narrative_max_facilities':1,'criterion_evidence':[], 'filters':filters, 'province_options':provinces,'district_options':districts,
            'type_options':facility_types,'facility_options':facilities,'area_options':areas,
            'round_options':rounds,'selected_rounds':selected_rounds,'selected_count':len(selected_rounds),
            'cross_level':request.GET.get('cross_level','thematic') if request.GET.get('cross_level','thematic') in ('thematic','section','standard','criterion') else 'thematic',
            'cross_types':[],'cross_provinces':[],'cross_item_options':[],'cross_item':'','cross_q':'','cross_pagination':None,'all_rounds_mode':not requested,'round_coverage':[], 'chart_payload':{'rounds':selected_rounds,'groups':[]},'baseline':baseline,'comparison':comparison,'errors':errors,
            'groups':groups,'baseline_score':None,'comparison_score':None,'gain':None,
            'matched_facilities':0,'matched_pairs':0,'excluded_baseline_pairs':0,'excluded_comparison_pairs':0,
            'baseline_headers':0,'comparison_headers':0,'duplicate_header_groups':0,
            'largest_gain':None,'highest_score':None,
            'methodology': 'Standard = YES / (YES + NO); section = mean of scored standards; thematic area = mean of scored sections; overall = mean of scored thematic areas. N/A and missing scores are excluded from the standard denominator. The existing dashboard scoring functions are reused; scores are not averaged from the slide.'}
    if request.GET.get('_filter_options') == '1':
        return data
    if errors:
        return data
    selected = headers.filter(assessmenttype_id__in=[r['id'] for r in selected_rounds])
    if full_export or active_tab=='narration':data.update(assessment_details(selected,selected_rounds))
    raw = admin._hqip_standard_rows(selected)
    if filters['section']:raw = [r for r in raw if str(r['section_id']) in filters['section']]
    if filters['standard']:raw = [r for r in raw if str(r['standard_id']) in filters['standard']]
    if filters['criterion']:
        # Reaggregate only the chosen criterion; keep the established rollup hierarchy.
        raw = criterion_counts(selected, filters, None)
    meta = {fid:{'facility_type_id':tid,'facility_type':name or 'Unspecified'} for fid,tid,name in selected.values_list('facilityfk_id','facilityfk__facilitytypefk_id','facilityfk__facilitytypefk__name').distinct()}
    by_round = {r['id']:[] for r in selected_rounds}
    available = {rid:set() for rid in by_round}
    for row in raw:
        by_round[row['round_id']].append({**row,**meta[row['facility_id']]})
        if row['applicable']:
            available[row['round_id']].add((row['facility_id'],row['area_id']))
    matched = set.intersection(*available.values())
    observed = {rid:set(selected.filter(assessmenttype_id=rid).values_list('facilityfk_id','areafk_id')) for rid in by_round}
    for row in data['assessment_rows']:
        row['comparison_status'] = 'Included in matched cohort' if (row['facility_id'],row['area_id']) in matched else 'Excluded: no applicable match in every selected round'
    data.update(matched_facilities=len({fid for fid,aid in matched}),matched_pairs=len(matched),
                excluded_baseline_pairs=len(observed[baseline['id']]-matched),excluded_comparison_pairs=len(observed[comparison['id']]-matched))
    for rid,key in ((baseline['id'],'baseline_headers'),(comparison['id'],'comparison_headers')):
        data[key] = selected.filter(assessmenttype_id=rid).count()
    from django.db.models import Count
    data['duplicate_header_groups'] = selected.values('facilityfk_id','areafk_id','assessmenttype_id').annotate(n=Count('pk')).filter(n__gt=1).count()
    if not matched:
        data['errors'].append('No facility–thematic pairs have applicable scores in every selected round. Select fewer rounds or adjust the filters.')
        return data
    kept = {rid:[r for r in rows if (r['facility_id'],r['area_id']) in matched] for rid,rows in by_round.items()}
    overall_values = []
    for r in selected_rounds:
        rid = r['id']
        value = admin._hqip_rollup_from_standard_rows(kept[rid])['overall_percent']
        overall_values.append(value)
        data['round_coverage'].append({**r,'score':value,'excluded_pairs':len(observed[rid]-matched),
                                       'matched_pairs':len(matched),'matched_facilities':data['matched_facilities']})
    data['baseline_score'], data['comparison_score'] = overall_values[0], overall_values[-1]
    data['gain'] = admin._hqip_change(data['comparison_score'],data['baseline_score']) if len(selected_rounds)>1 else None
    for group in groups:
        if group['key']=='criterion' or group['key'] not in loaded_tabs:continue
        key = 'area' if group['key']=='thematic' else group['key']
        buckets = defaultdict(lambda:defaultdict(list))
        names = {}
        for rid,rows in kept.items():
            for row in rows:
                gid = row[key+'_id']
                buckets[gid][rid].append(row)
                names[gid] = (' / '.join([row['area'],row['section']]+([row['standard']] if key=='standard' else [])) if key in ('section','standard') else row[key])
        for gid in sorted(buckets,key=lambda x:(names[x],x)):
            values = [admin._hqip_rollup_from_standard_rows(buckets[gid][r['id']])['overall_percent'] for r in selected_rounds]
            av,bv = values[0],values[-1]
            gain = admin._hqip_change(bv,av) if len(values)>1 else None
            group['rows'].append({'id':gid,'name':names[gid],'baseline':av,'comparison':bv,'gain':gain,
                                  'values':values,'baseline_width':str(av or 0),'comparison_width':str(bv or 0),
                                  'facilities':len({r['facility_id'] for r in buckets[gid][baseline['id']]}),
                                  'decline':gain is not None and gain<0})
    criterion_rows = criterion_counts(selected, filters, matched) if 'criterion' in loaded_tabs else []
    cbuckets = defaultdict(dict)
    for row in criterion_rows:
        cbuckets[row['criterion_id']][row['round_id']] = row
    criterion_group = groups[-1]
    for cid, per_round in cbuckets.items():
        ref = next(iter(per_round.values()))
        values=[]; evidence=[]
        for r in selected_rounds:
            item = per_round.get(r['id'], {})
            score = admin._pct(item.get('yes',0),item.get('applicable',0))
            values.append(score)
            ev={'criterion_id':cid,'criterion':ref['criterion'],'area':ref['area'],'section':ref['section'],
                'standard':ref['standard'],'round':r['name'],'score':score,
                **{key:item.get(key,0) for key in ('yes','no','na','missing','applicable','facilities')}}
            evidence.append(ev);data['criterion_evidence'].append(ev)
        gain = admin._hqip_change(values[-1], values[0]) if len(values)>1 else None
        criterion_group['rows'].append({'id':cid,'name':' / '.join([ref['area'],ref['section'],ref['standard'],ref['criterion']]),
                'values':values,'baseline':values[0],'comparison':values[-1],'gain':gain,
                'facilities':max(e['facilities'] for e in evidence),'evidence':evidence,'decline':gain is not None and gain<0})
    for group in groups:
        if group['key'] in ('section','standard','criterion'):
            sort_hierarchy(group['rows'], group['key'])
    data['criterion_evidence'] = [e for row in criterion_group['rows'] for e in row['evidence']]
    thematic = groups[0]['rows']
    data['largest_gain'] = max(thematic,key=lambda r:r['gain']) if thematic and len(selected_rounds)>1 else None
    data['highest_score'] = max(thematic,key=lambda r:r['comparison']) if thematic else None
    for group in groups:
        for row in group['rows']:
            row['scores']=[{'round':r['name'],'round_id':r['id'],'value':value,'width':str(value or 0),
                            'index':i} for i,(r,value) in enumerate(zip(selected_rounds,row['values']))]
    if 'cross' in loaded_tabs:
        data.update(build_cross_comparison(admin,selected,kept,meta,filters,selected_rounds,matched,data['cross_level'],request.GET.get('cross_item',''),request.GET.get('cross_page','1'),request.GET.get('cross_q','')))
        pager=data.get('cross_pagination')
        if pager and pager['enabled']:
            def page_link(number):
                query=request.GET.copy();query['active_tab']='cross';query['cross_page']=str(number);query.pop('export',None)
                return '?'+query.urlencode()
            pager['previous_url']=page_link(pager['page']-1) if pager['page']>1 else ''
            pager['next_url']=page_link(pager['page']+1) if pager['page']<pager['pages'] else ''
    data['chart_payload'] = {'rounds':selected_rounds,'groups':[{'key':g['key'],'title':g['title'],'rows':[{k:r[k] for k in ('id','name','values')} for r in g['rows']]} for g in groups],'overall':overall_values}
    return data


def export_progress(data):
    """Small summary-only workbook; avoid exporting every assessment detail."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = Workbook()
    ws = wb.active
    ws.title = 'Summary'
    ws.append(['HQIP assessment progress','Value'])
    for label,value in [('Baseline round',data['baseline']['name'] if data['baseline'] else ''),('Comparison round',data['comparison']['name'] if data['comparison'] else ''),('Baseline score %',data['baseline_score']),('Comparison score %',data['comparison_score']),('Gain (percentage points)',data['gain']),('Matched facilities',data['matched_facilities']),('Matched facility-thematic pairs',data['matched_pairs']),('Excluded baseline pairs',data['excluded_baseline_pairs']),('Excluded comparison pairs',data['excluded_comparison_pairs']),('Repeated facility-area-round header groups',data['duplicate_header_groups']),('Scoring',data['methodology']),('Coverage','Only facility-thematic pairs with applicable scores in all selected rounds are compared. Underlying standards may differ. Repeated headers are pooled following the existing dashboard.'),('Source','MNHIMS')]:
        ws.append([label,value])
    ws.append(['Cross-province comparison level',data['cross_level']])
    ws.append(['Cross-province item',data['cross_item'] or 'All items'])
    if data.get('cross_pagination') and data['cross_pagination']['enabled']:
        p=data['cross_pagination'];ws.append(['Cross-province sheets scope',f"Page {p['page']} of {p['pages']}: criteria {p['start']}–{p['end']} of {p['total']} matching criteria. Other analysis sheets retain their normal scope."])
    if data.get('cross_q'):ws.append(['Cross-province search',data['cross_q']])
    if data.get('cross_notice'):ws.append(['Cross-province notice',data['cross_notice']])
    ws.append(['Selected rounds', ' | '.join(r['name'] for r in data['selected_rounds'])])
    ws.append(['Round mode', 'All available rounds (includes new rounds)' if data['all_rounds_mode'] else 'Selected rounds only'])
    for r in data['round_coverage']:
        ws.append(['Coverage: '+r['name'], str(r['matched_pairs'])+' matched pairs; '+str(r['excluded_pairs'])+' excluded'])
    for key,value in data['filters'].items(): ws.append(['Filter: '+key,(', '.join(value) if isinstance(value, list) else value) or 'All'])
    for error in data['errors']: ws.append(['Notice',error])
    for group in data['groups']:
        sheet = wb.create_sheet({'thematic':'Thematic areas','province':'Provinces','facility_type':'Facility types','facility':'Health facilities','section':'Sections','standard':'Standards','criterion':'Verification criteria'}[group['key']])
        sheet.append(['Group']+[r['name']+' (%)' for r in data['selected_rounds']]+['First-to-last gain (pp)','Matched facilities'])
        for r in group['rows']: sheet.append([r['name']]+r['values']+[r['gain'],r['facilities']])
    for title,key,columns in [
        ('Assessment details','assessment_rows',('round','province','district','facility_type','facility','area','start_date','end_date','assessor','team','implementor','rca','last_updated','comparison_status')),
        ('Assessment narrative','narrative_rows',('round','narrative','team_entries','assessors','implementors','facilities','headers','rca_yes','rca_no','rca_unspecified','team_entered','team_missing','team_percent')),
        ('Criteria evidence','criterion_evidence',('area','section','standard','criterion_id','criterion','round','yes','no','na','missing','applicable','score','facilities')),
    ]:
        sheet=wb.create_sheet(title);sheet.append([c.replace('_',' ').title() for c in columns])
        for row in data[key]:
            values=[]
            for c in columns:
                value=row.get(c)
                if isinstance(value,list):value=' | '.join(value)
                if hasattr(value,'utcoffset') and value.utcoffset() is not None:value=value.isoformat()
                values.append(value)
            sheet.append(values)
    cross_sheet=wb.create_sheet('Cross province scores')
    cross_sheet.append(['Level','Facility type','Item','Province','Round','Score %','Facilities with applicable scores','YES','NO','N/A','Missing score'])
    facility_sheet=wb.create_sheet('Cross facility details')
    facility_sheet.append(['Level','Facility type','Item','Province','Facility','Round','Score %','YES','NO','N/A','Missing score'])
    for kind in data['cross_types']:
        for item in kind['items']:
            for province in item['provinces']:
                for point in province['points']:
                    cross_sheet.append([data['cross_level'],kind['name'],item['name'],province['name'],point['round'],point['value'],point['facilities'],point['yes'],point['no'],point['na'],point['missing']])
            for facility in item['facilities']:
                for point in facility['points']:
                    facility_sheet.append([data['cross_level'],kind['name'],item['name'],facility['province'],facility['name'],point['round'],point['value'],point['yes'],point['no'],point['na'],point['missing']])
    header_font=Font(name='Calibri',bold=True,color='FFFFFF'); body=Font(name='Calibri',size=11,color='173C35')
    green=PatternFill('solid',fgColor='083D33'); pale=PatternFill('solid',fgColor='F0F7F4')
    for sheet in wb:
        sheet.freeze_panes='B2';sheet.auto_filter.ref=sheet.dimensions;sheet.sheet_view.showGridLines=False
        for row in sheet:
            for cell in row:
                cell.font=header_font if cell.row==1 else body
                cell.alignment=Alignment(vertical='top',wrap_text=True)
                if cell.row==1: cell.fill=green
                elif cell.row%2==0: cell.fill=pale
                if isinstance(cell.value,str): cell.data_type='s'
                if isinstance(cell.value,float):cell.number_format='0.00'
        sheet.column_dimensions['A'].width=48
        from openpyxl.utils import get_column_letter
        for col in range(2,sheet.max_column+1):sheet.column_dimensions[get_column_letter(col)].width=23 if sheet.title!='Summary' else 70
    response=HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition']='attachment; filename="HQIP_Progress_'+date.today().isoformat()+'.xlsx"'
    wb.save(response)
    return response


def criterion_counts(headers, filters, matched, by_facility=False):
    """SQL aggregates; unknown scores follow the existing ID-based rules."""
    from .models import HQIPAssessment
    from .admin import SCORE_YES_ID, SCORE_NO_ID, SCORE_NA_ID
    from django.db.models import Count,F,Q
    qs=HQIPAssessment.objects.filter(header__in=headers,criteriafk__standardfk__sectionfk__areafk_id=F('header__areafk_id'))
    for key,path in (('section','criteriafk__standardfk__sectionfk_id'),('standard','criteriafk__standardfk_id'),('criterion','criteriafk_id')):
        if filters.get(key):qs=qs.filter(**{path+"__in":filters[key]})
    if matched is not None:
        by_area=defaultdict(set)
        for fid,aid in matched:by_area[aid].add(fid)
        condition=Q(pk__in=[])
        for aid,facilities in by_area.items():condition |= Q(header__areafk_id=aid,header__facilityfk_id__in=facilities)
        qs=qs.filter(condition)
    if filters.get('_criterion_ids') is not None:qs=qs.filter(criteriafk_id__in=filters['_criterion_ids'])
    fields={'facility_id':'header__facilityfk_id','facility':'header__facilityfk__name','round_id':'header__assessmenttype_id',
            'province_id':'header__facilityfk__districtfk__provincefk_id','province':'header__facilityfk__districtfk__provincefk__name',
            'area_id':'criteriafk__standardfk__sectionfk__areafk_id','area':'criteriafk__standardfk__sectionfk__areafk__name',
            'section_id':'criteriafk__standardfk__sectionfk_id','section':'criteriafk__standardfk__sectionfk__name',
            'standard_id':'criteriafk__standardfk_id','standard':'criteriafk__standardfk__name',
            'criterion_id':'criteriafk_id','criterion':'criteriafk__name'}
    # When filtering a single criterion, facility-level rows are needed for cohort matching.
    if not by_facility and (not filters.get('criterion') or matched is not None):
        fields.pop('facility_id');fields.pop('facility')
        fields.pop('province_id');fields.pop('province')
    rows=qs.order_by().values(**{key:F(path) for key,path in fields.items()}).annotate(
        yes=Count('pk',filter=Q(scorefk_id=SCORE_YES_ID)),no=Count('pk',filter=Q(scorefk_id=SCORE_NO_ID)),
        na=Count('pk',filter=Q(scorefk_id=SCORE_NA_ID)),missing=Count('pk',filter=Q(scorefk__isnull=True)),
        applicable=Count('pk',filter=Q(scorefk_id__in=[SCORE_YES_ID,SCORE_NO_ID])),
        facilities=Count('header__facilityfk_id',distinct=True))
    return list(rows)


def assessment_details(headers, rounds):
    """Factual narration generated from authorized existing header fields only."""
    from django.db.models import F
    rows=list(headers.order_by('assessmentdate','facilityfk__name','areafk__name','pk').values(
        'id','assessmentteam','assessmentdate','assessmentend_date','is_RCAduringtheassessment','updated_at',
        facility_id=F('facilityfk_id'),area_id=F('areafk_id'),round_id=F('assessmenttype_id'),round=F('assessmenttype__name'),
        province=F('facilityfk__districtfk__provincefk__name'),district=F('facilityfk__districtfk__name'),
        facility_type=F('facilityfk__facilitytypefk__name'),facility=F('facilityfk__name'),area=F('areafk__name'),
        assessor=F('assesorfk__name'),implementor=F('implementorfk__name')))
    for row in rows:
        row.update(team=(row.pop('assessmentteam') or '').strip() or 'ASSESSMENT TEAM NOT ENTERED',
                   start_date=row.pop('assessmentdate'),end_date=row.pop('assessmentend_date'),last_updated=row.pop('updated_at'),
                   comparison_status='Not included: no matched comparison available')
        rca=row.pop('is_RCAduringtheassessment')
        row['rca']='Yes' if rca is True else 'No' if rca is False else 'Not recorded'
    narratives=[]
    for r in rounds:
        items=[row for row in rows if row['round_id']==r['id']]
        if not items:continue
        starts=[x['start_date'] for x in items if x['start_date']]
        ends=[x['end_date'] for x in items if x['end_date']]
        date_text=(min(starts).strftime('%d %b %Y')+' to '+max(ends).strftime('%d %b %Y')) if starts and ends else 'dates incomplete'
        teams=sorted({x['team'] for x in items if x['team']!='ASSESSMENT TEAM NOT ENTERED'})
        assessors=sorted({x['assessor'] for x in items if x['assessor']})
        implementors=sorted({x['implementor'] for x in items if x['implementor']})
        missing=sum(x['team']=='ASSESSMENT TEAM NOT ENTERED' for x in items)
        text=(f"{r['name']}: {len({x['facility_id'] for x in items})} health facilities across "
              f"{len({x['province'] for x in items})} provinces and {len({x['area_id'] for x in items})} thematic areas "
              f"were represented in {len(items)} assessment headers. The recorded assessment period was {date_text}. "
              f"RCA was recorded as Yes in {sum(x['rca']=='Yes' for x in items)} headers, No in "
              f"{sum(x['rca']=='No' for x in items)} and not recorded in {sum(x['rca']=='Not recorded' for x in items)}. "
              f"Assessment team information was missing in {missing} headers. "
              f"Start or end dates were missing in {sum(not x['start_date'] or not x['end_date'] for x in items)} headers.")
        narratives.append({'round':r['name'],'narrative':text,'team_entries':teams,'assessors':assessors,'implementors':implementors,
            'facilities':len({x['facility_id'] for x in items}),'headers':len(items),
            'rca_yes':sum(x['rca']=='Yes' for x in items),'rca_no':sum(x['rca']=='No' for x in items),
            'rca_unspecified':sum(x['rca']=='Not recorded' for x in items),
            'team_entered':len(items)-missing,'team_missing':missing,
            'team_percent':round(100*(len(items)-missing)/len(items),2),
            'team_width':str(100*(len(items)-missing)/len(items)),
            'rca_yes_width':str(100*sum(x['rca']=='Yes' for x in items)/len(items)),
            'rca_no_width':str(100*sum(x['rca']=='No' for x in items)/len(items)),
            'rca_unspecified_width':str(100*sum(x['rca']=='Not recorded' for x in items)/len(items))})
    return {'assessment_rows':rows,'narrative_rows':narratives,'narrative_max_facilities':max([n['facilities'] for n in narratives]+[1])}


def natural_key(value):
    """Numeric-aware code/name order, including Unicode digits and dotted codes."""
    import re
    import unicodedata
    text=unicodedata.normalize('NFKC',str(value or '')).strip().casefold()
    return tuple((1,int(part)) if part.isdecimal() else (0,part) for part in re.split(r'(\d+)',text) if part)


def sort_hierarchy(rows, level):
    """Keep siblings in code order within their actual FK hierarchy."""
    from .models import Section,Standards,Criteria
    model={'section':Section,'standard':Standards,'criterion':Criteria}[level]
    related={'section':'areafk','standard':'sectionfk__areafk','criterion':'standardfk__sectionfk__areafk'}[level]
    objects=model.objects.filter(pk__in=[row['id'] for row in rows]).select_related(related)
    component=tool_component
    ranks={}
    labels={}
    search_text={}
    for obj in objects:
        if level=='section':chain=[obj.areafk,obj]
        elif level=='standard':chain=[getattr(obj.sectionfk,'areafk',None),obj.sectionfk,obj]
        else:
            standard=obj.standardfk
            section=getattr(standard,'sectionfk',None)
            chain=[getattr(section,'areafk',None),section,standard,obj]
        ranks[obj.pk]=tuple(component(parent) for parent in chain)
        levels=('Thematic area','Section','Standard','Verification criterion')
        search_text[obj.pk]=' '.join(str(getattr(parent,'shortname','') or '')+' '+str(parent.name) for parent in chain if parent is not None)
        labels[obj.pk]=[{'level':label,'text':parent.name} for label,parent in zip(levels,chain) if parent is not None]
    rows.sort(key=lambda row:ranks.get(row['id'],(component(None),)))
    for row in rows:
        row['hierarchy']=labels.get(row['id'],[])
        row['search_text']=search_text.get(row['id'],row['name'])
    return rows


def tool_sequence(value, named_section=False):
    """Read explicit tool numbers, including SECTION ONE/FOUR and Roman labels."""
    import re
    import unicodedata
    text=unicodedata.normalize('NFKC',str(value or '')).strip().casefold()
    if not text:return None
    words={'one':1,'first':1,'two':2,'second':2,'three':3,'third':3,'four':4,'fourth':4,
           'five':5,'fifth':5,'six':6,'sixth':6,'seven':7,'seventh':7,'eight':8,'eighth':8,
           'nine':9,'ninth':9,'ten':10,'tenth':10,'eleven':11,'eleventh':11,'twelve':12,
           'twelfth':12,'thirteen':13,'thirteenth':13,'fourteen':14,'fourteenth':14,
           'fifteen':15,'fifteenth':15,'sixteen':16,'sixteenth':16,'seventeen':17,
           'seventeenth':17,'eighteen':18,'eighteenth':18,'nineteen':19,'nineteenth':19,
           'twenty':20,'twentieth':20}
    roman={'i':1,'ii':2,'iii':3,'iv':4,'v':5,'vi':6,'vii':7,'viii':8,'ix':9,'x':10,
           'xi':11,'xii':12,'xiii':13,'xiv':14,'xv':15,'xvi':16,'xvii':17,'xviii':18,'xix':19,'xx':20}
    match=re.match(r'^section\s*[:.\-]?\s+([a-z]+|\d+)(?=\W|$)',text)
    if match:
        token=match.group(1)
        if token.isdecimal():return (int(token),)
        if token in words:return (words[token],)
        if token in roman:return (roman[token],)
    if named_section:return None
    # Numeric/dotted prefixes in descriptions, or numeric components in short codes.
    match=re.match(r'^(?:(?:standard|criterion|criteria)\s*[:.\-]?\s*)?(\d+(?:[.\-]\d+)*)',text)
    if match:return tuple(int(n) for n in re.findall(r'\d+',match.group(1)))
    return None


def tool_component(obj):
    """Prefer explicit section sequence; otherwise use numeric codes/name prefixes."""
    if obj is None:return (2,(),natural_key(''),0)
    import re
    code=(getattr(obj,'shortname','') or '').strip()
    sequence=tool_sequence(obj.name,named_section=True)
    if sequence is None and code:
        sequence=tool_sequence(code)
        if sequence is None and re.search(r'\d',code):sequence=tuple(int(n) for n in re.findall(r'\d+',code))
    if sequence is None:sequence=tool_sequence(obj.name)
    if sequence is not None:return (0,sequence,natural_key(obj.name),obj.pk)
    return (1,natural_key(code or obj.name),natural_key(obj.name),obj.pk)


def build_cross_comparison(admin,headers,kept,meta,filters,rounds,matched,level,selected_item,page='1',search=''):
    """The same content ID within a single facility type, split by province/round."""
    from .models import Facility
    from django.db.models import F
    common=[row for rows in kept.values() for row in rows]
    key='area' if level=='thematic' else level
    provinces={row['province_id']:{'id':row['province_id'],'name':row['province']} for row in common}
    kinds={row['facility_type_id']:{'id':row['facility_type_id'],'name':row['facility_type']} for row in common}
    items={}
    if level=='criterion':
        # Load lightweight criterion identities, not every criterion/facility/round aggregate.
        from .models import HQIPAssessment
        from django.db.models import Q
        catalog=HQIPAssessment.objects.filter(header__in=headers,criteriafk__standardfk__sectionfk__areafk_id=F('header__areafk_id'))
        for fkey,path in (('section','criteriafk__standardfk__sectionfk_id'),('standard','criteriafk__standardfk_id'),('criterion','criteriafk_id')):
            if filters.get(fkey):catalog=catalog.filter(**{path+"__in":filters[fkey]})
        by_area=defaultdict(set)
        for fid,aid in matched:by_area[aid].add(fid)
        condition=Q(pk__in=[])
        for aid,fids in by_area.items():condition |= Q(header__areafk_id=aid,header__facilityfk_id__in=fids)
        for cid,area,section,standard,name in catalog.filter(condition).order_by().values_list('criteriafk_id','criteriafk__standardfk__sectionfk__areafk__name','criteriafk__standardfk__sectionfk__name','criteriafk__standardfk__name','criteriafk__name').distinct():
            items[cid]={'id':cid,'name':' / '.join([area,section,standard,name])}
    else:
        for row in common:
            parts=[row['area']]
            if level in ('section','standard'):parts.append(row['section'])
            if level=='standard':parts.append(row['standard'])
            items[row[key+'_id']]={'id':row[key+'_id'],'name':' / '.join(parts)}
    item_options=list(items.values())
    if level in ('section','standard','criterion'):sort_hierarchy(item_options,level)
    else:item_options.sort(key=lambda r:natural_key(r['name']))
    province_options=sorted(provinces.values(),key=lambda r:natural_key(r['name']))
    item_id=int(selected_item) if selected_item.isdigit() else None
    if selected_item and item_id not in items:
        return {'cross_types':[],'cross_provinces':province_options,'cross_item_options':item_options,'cross_item':selected_item,'cross_notice':'This comparison item is unavailable under the current filters. Choose All items.'}
    search=search.strip()[:200]
    chosen=[r for r in item_options if item_id is None or r['id']==item_id]
    if search and item_id is None:chosen=[r for r in chosen if search.casefold() in r.get('search_text',r['name']).casefold()]
    total=len(chosen);enabled=level=='criterion' and item_id is None
    size=10 if enabled else max(total,1)
    pages=max(1,(total+size-1)//size)
    number=min(max(int(page) if page.isdigit() else 1,1),pages) if enabled else 1
    chosen=chosen[(number-1)*size:number*size]
    pager={'enabled':enabled,'total':total,'catalog_total':len(item_options),'page':number,'pages':pages,'size':size,
           'start':(number-1)*size+1 if total else 0,'end':min(number*size,total)}
    if level=='criterion':
        query_filters={**filters}
        if item_id is not None:query_filters['criterion']=[str(item_id)]
        else:query_filters['_criterion_ids']=[row['id'] for row in chosen]
        source=criterion_counts(headers,query_filters,matched,by_facility=True)
        source=[{**row,**meta[row['facility_id']]} for row in source]
    else:
        source=common if item_id is None else [row for row in common if row[key+'_id']==item_id]
    facility_meta={r['id']:r for r in Facility.objects.filter(pk__in={row['facility_id'] for row in source}).values('id','name',province_id=F('districtfk__provincefk_id'),province=F('districtfk__provincefk__name'))}
    buckets=defaultdict(list);facility_buckets=defaultdict(list);facility_members=defaultdict(set)
    for row in source:
        buckets[(row['facility_type_id'],row[key+'_id'],row['province_id'],row['round_id'])].append(row)
        facility_buckets[(row['facility_type_id'],row[key+'_id'],row['facility_id'],row['round_id'])].append(row)
        facility_members[(row['facility_type_id'],row[key+'_id'])].add(row['facility_id'])
    def point(rows,rd):
        counts={k:sum(row[k] for row in rows) for k in ('yes','no','na','missing','applicable')}
        value=admin._pct(counts['yes'],counts['applicable']) if level=='criterion' else admin._hqip_rollup_from_standard_rows(rows)['overall_percent'] if rows else None
        return {'round':rd['name'],'round_id':rd['id'],'value':value,'width':str(value or 0),
                'alpha':str(.07+(value or 0)*.003),'facilities':len({row['facility_id'] for row in rows if row['applicable']}),**counts}
    result=[]
    for kind in sorted(kinds.values(),key=lambda r:natural_key(r['name'])):
        group={**kind,'items':[]}
        for item in chosen:
            row={**item,'provinces':[],'facilities':[]}
            present=False
            for province in province_options:
                points=[point(buckets[(kind['id'],item['id'],province['id'],rd['id'])],rd) for rd in rounds]
                present |= any(p['yes']+p['no']+p['na']+p['missing'] for p in points)
                row['provinces'].append({**province,'points':points,'gain':admin._hqip_change(points[-1]['value'],points[0]['value']) if len(points)>1 else None})
            if not present:continue
            facility_ids=facility_members[(kind['id'],item['id'])]
            for fid in sorted(facility_ids,key=lambda pk:(natural_key(facility_meta[pk]['province']),natural_key(facility_meta[pk]['name']),pk)):
                fm=facility_meta[fid]
                points=[point(facility_buckets[(kind['id'],item['id'],fid,rd['id'])],rd) for rd in rounds]
                row['facilities'].append({**fm,'points':points})
            group['items'].append(row)
        if group['items']:result.append(group)
    return {'cross_types':result,'cross_provinces':province_options,'cross_item_options':item_options,
            'cross_item':selected_item,'cross_q':search,'cross_pagination':pager,'cross_notice':''}
