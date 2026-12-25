"""Event and verification definitions shared by settings, metadata and rendering."""
import re
import math
import json

EVENT_FIELDS=('enabled','name','color','band','priority','tip')
VERIFY_FIELDS=('enabled','question','column','sync','kind','options','tip','option_labels','empty_label')
SYNC_FIELDS=('enabled','column','tip')
MARKER_FIELDS=('enabled','name','kind','tip','style')
CATALOG_FIELDS={'event_types':EVENT_FIELDS,'verify_types':VERIFY_FIELDS,
                'boutlist_sync':SYNC_FIELDS,'marker_types':MARKER_FIELDS}


def review_bool(value):
    if isinstance(value,str):
        if value.strip().lower() in ('true','yes','on'):
            return True
        try:
            number=float(value)
            return math.isfinite(number) and number!=0
        except ValueError:
            return False
    return bool(value)


def load_catalog(settings,group,template):
    if group == 'marker_types' and not any(source.contains(group+'/_configured') for source in (settings, template)):
        from core.markers import default_marker_types
        return default_marker_types()
    if group=='boutlist_sync' and not settings.contains(group+'/_configured'):
        from core.boutlist_fields import BOUTLIST_FIELDS,DEFAULT_MAPPING
        settings.beginGroup('boutlist_fields')
        extra=settings.childKeys()
        settings.endGroup()
        fallback = {**DEFAULT_MAPPING, 'scale_calibration': ''}
        values={key:str(settings.value('boutlist_fields/'+key,fallback.get(key,''))).strip()
                for key in dict.fromkeys((*BOUTLIST_FIELDS,*extra))}
        defaults = {row['key']:row.get('tip','') for row in load_catalog(template,group,template)} if template.contains(group+'/_configured') else {}
        return validate_catalog([dict(key=key,enabled=bool(column),column=column,tip=defaults.get(key,''))
                                 for key,column in values.items()],group)
    source=settings if settings.contains(group+'/_configured') else template
    source.beginGroup(group)
    keys=source.childGroups()
    source.endGroup()
    def position(key):
        try:
            return int(source.value(group+'/'+key+'/order',keys.index(key)))
        except (ValueError,TypeError):
            return keys.index(key)
    keys=sorted(keys,key=position)
    fields=CATALOG_FIELDS[group]
    rows=[]
    for key in keys:
        row={'key':key}
        for field in fields:
            value=source.value(group+'/'+key+'/'+field,'')
            row[field]=str(value).strip().lower() in ('1','true','yes') if field in ('enabled','sync') else str(value)
        rows.append(row)
    return validate_catalog(rows,group)


def validate_catalog(rows,group):
    result=[];seen=set()
    for index,original in enumerate(rows):
        row=dict(original)
        key=str(row['key']).strip()
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*',key) or key in seen:
            raise ValueError('Internal fields must be unique and contain letters, digits or underscores, starting with a letter.')
        seen.add(key);row['key']=key
        for field in ('tip','option_labels','empty_label') if group=='verify_types' else ('tip',):
            value=str(row.get(field) or '').strip()
            if value:row[field]=value
            else:row.pop(field,None)
        if group=='event_types':
            row['name']=str(row['name']).strip()
            if not row['name'] or not re.fullmatch(r'#[0-9a-fA-F]{6}',str(row['color'])):
                raise ValueError('Each event needs a name and a color in #RRGGBB format.')
            row['band']=int(row['band'])
            try:
                priority=row.get('priority')
                row['priority']=int(index+1 if priority in ('',None) else priority)
            except (ValueError,TypeError):
                raise ValueError('Event priority must be an integer.') from None
            if not 0<=row['band']<=3:
                raise ValueError('Event band must be 0 (hidden), 1, 2 or 3.')
        elif group == 'marker_types':
            from core.markers import MARKER_KINDS, clean_marker_style, default_marker_kind
            from core.boutlist_fields import BOUTLIST_FIELDS
            from app.constants import REVIEWER_METADATA_KEYS

            if key == 'origin':
                result.append(row)
                continue
            builtin = default_marker_kind(key) is not None
            if not builtin and key in set(BOUTLIST_FIELDS) | set(REVIEWER_METADATA_KEYS):
                raise ValueError('A custom marker cannot replace a built-in metadata field.')
            if row['kind'] not in MARKER_KINDS:
                raise ValueError('Choose a supported marker type.')
            row['name'] = str(row.get('name', '')).strip()
            if not builtin and not row['name']:
                raise ValueError('Enter a display name for each custom marker.')
            style = row.get('style')
            if isinstance(style, str):
                style = json.loads(style) if style else {}
            if style and not isinstance(style, dict):
                raise ValueError('Marker style must be a JSON object.')
            row['style'] = clean_marker_style(row['kind'], style) if style else {}
            row['tip'] = row.get('tip', '')
        elif group=='boutlist_sync':
            row['column']=str(row.get('column') or '').strip()
            if '\n' in row['column'] or '\r' in row['column']:
                raise ValueError('Column names must fit on one line.')
            if row['enabled'] and not row['column']:
                raise ValueError('Specify a Boutlist field before enabling Sync.')
        else:
            row['kind']=row.get('kind') or 'checkbox'
            row['options']=str(row.get('options') or '').strip()
            if row['kind'] not in ('checkbox','text','dropdown'):
                raise ValueError('Choose a supported input type.')
            if row['kind']=='dropdown':
                choices=[v.strip() for v in row['options'].split('|')]
                if not all(choices) or len(set(choices))!=len(choices):
                    raise ValueError('Dropdown choices must be distinct nonempty values separated by |.')
                row['options']='|'.join(choices)
                if row.get('option_labels'):
                    labels=[v.strip() for v in row['option_labels'].split('|')]
                    if len(labels)!=len(choices) or not all(labels):
                        raise ValueError('Provide one nonempty display label for each dropdown value, in the same order.')
                    row['option_labels']='|'.join(labels)
            else:
                row['options']=''
                row.pop('option_labels',None)
                row.pop('empty_label',None)
            row['column']=str(row['column']).strip()
            row['question']=str(row['question']).strip()
            if row['enabled'] and not row['question']:
                raise ValueError('Enabled verification questions must have question text.')
            if row['sync'] and not row['column']:
                raise ValueError('Specify a Boutlist field before enabling Sync.')
            from core.boutlist_fields import BOUTLIST_FIELDS
            from app.constants import REVIEWER_METADATA_KEYS
            if key in BOUTLIST_FIELDS or key in REVIEWER_METADATA_KEYS:
                raise ValueError('A verification field cannot replace a built-in point or metadata field.')
        if group=='verify_types' and row['kind']=='checkbox' and not row['options']:
            row.pop('kind')
            row.pop('options')
        result.append(row)
    if group == 'marker_types':
        from core.markers import with_origin
        return with_origin(result)
    return result


def catalog_settings(rows,group):
    fields=CATALOG_FIELDS[group]
    values={group+'/_configured':1}
    for index,row in enumerate(rows):
        values[group+'/'+row['key']+'/order']=index
        for field in (('enabled', 'tip') if group == 'marker_types' and row['key'] == 'origin' else fields):
            value = row.get(field, 'checkbox' if field=='kind' else '')
            if isinstance(value, bool):
                value = int(value)
            elif isinstance(value, dict):
                value = json.dumps(value, ensure_ascii=False, separators=(',', ':')) if value else ''
            values[group+'/'+row['key']+'/'+field] = value
    return values


def event_label(event,video_info):
    key=str(event.get('type',''))
    definitions=video_info.get('event_types',{})
    row=definitions.get(key)
    if row is None and isinstance(event.get('boris'),dict):
        return event['boris'].get('behavior',key)
    return (row['name'] if row.get('enabled',True) else '') if row is not None else key.replace('_',' ')

def review_value(value, kind):
    if kind == 'checkbox':
        return review_bool(value)
    if value is None or str(value).strip().lower() in ('nan','<na>'):
        return ''
    return str(value).strip()
