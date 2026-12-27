"""Pure validation and matching decisions. Reject ambiguous links before writing."""

import csv
import re
from pathlib import Path
from datetime import date


class Review(ValueError):
    pass


def clean(value):
    if value is None or value is False:
        return ''
    if not isinstance(value, (str, int)) or len(str(value)) > 4096:
        raise Review('Invalid or oversized field.')
    return str(value).strip()


def row_key(source, value):
    value = clean(value)
    if not re.fullmatch(r'[1-9][0-9]{0,17}', value):
        raise Review('A stable positive numeric source ID is required.')
    return source + '_' + value


def external_id(value):
    token = clean(value)
    if not re.fullmatch(r'[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?', token):
        raise Review('Missing or invalid external ID.')
    return token if '.' in token else 'ribbon_medal.' + token


def ribbon_values(data, resolve):
    prb = resolve(external_id(data.get('prb')), 'rm.prb')
    if clean(data.get('special')) == '7' and prb.rule_category_id.name != 'missions':
        raise Review('RAB/SRB must be configured as a mission. Upgrade Ribbon Medal.')
    if prb.rule_category_id.name in ('batch', 'seniority'):
        return None
    if prb.rule_category_id.name not in ('award', 'missions'):
        raise Review('PRB is neither award nor mission.')
    year = clean(data.get('year'))
    if year == '0':
        year = ''
    if year and (not re.fullmatch(r'\d{4}', year) or not 1900 <= int(year) <= date.today().year):
        raise Review('Invalid award year.')
    ext = clean(data.get('ext'))
    att = clean(data.get('attachment'))
    if ext == '87' or att == '87':
        att = ''
    elif ext and not att:
        raise Review('Extension has no mapped external ID.')
    return {
        'prb_id': prb.id,
        'award_year': int(year or 0),
        'attachment_id': resolve(external_id(att), 'rm.attachment').id if att else False,
    }


def choose(matches, key, bp, normalize):
    if len(matches) > 1:
        raise Review('Multiple contacts or conflicting BP and phone. Check archived records too.')
    if not matches:
        if not bp:
            raise Review('New personnel require BP.')
        return None
    person = matches[0]
    if not person.active or person.is_company or person.type != 'contact':
        raise Review('Archived or non-individual contact.')
    if person.access_holder_key and person.access_holder_key != key:
        raise Review('Contact already linked to another Access holder.')
    current = normalize(person.id_number)
    if current and bp and current != bp:
        raise Review('Phone or saved link belongs to a different BP.')
    if not current and not bp:
        raise Review('Personnel require BP. Supply it in Access.')
    return person


def plan_ribbons(person_id, incoming, existing):
    """Reserve bound rows first. Adopt an unbound, identical legacy row only once."""
    bound = {r.access_special_key: r for r in existing if r.access_special_key}
    available = {}
    for r in existing:
        if r.person_id.id == person_id and not r.access_special_key:
            signature = (r.prb_id.id, r.award_year or 0, r.attachment_id.id or False)
            available.setdefault(signature, []).append(r)
    creates, updates = [], []
    used = set()
    for key, vals in incoming:
        if key in used:
            raise Review('Repeated source ribbon ID.')
        used.add(key)
        sig = (vals['prb_id'], vals['award_year'], vals['attachment_id'])
        target = bound.get(key)
        if not target:
            candidates = available.pop(sig, [])
            if len(candidates) > 1:
                raise Review('Multiple identical legacy ribbons. Resolve before linking.')
            target = candidates[0] if candidates else None
        values = dict(vals, access_special_key=key)
        if not target:
            creates.append(values)
            continue
        if not target.active or target.person_id.id != person_id:
            raise Review('Archived ribbon or source row belongs to another person.')
        if (
            not target.access_special_key
            or (target.prb_id.id, target.award_year or 0, target.attachment_id.id or False) != sig
        ):
            updates.append((target, values))
    return creates, updates


def read_catalog():
    with Path(__file__).with_name('catalog.csv').open(encoding='utf-8-sig', newline='') as stream:
        return {
            (r['Role'], r['AccessID'], r['RibonName'].strip(), r['MissionName'].strip()): r['ExternalID']
            for r in csv.DictReader(stream)
            if r['ExternalID']
        }


def map_ribbon(row, catalog):
    result = dict(row)
    # This source uses ID 7 for the RAB/SRB mission even though it shares
    # artwork with the service-based Shadhinata PRB. Override stale Access IDs.
    if clean(row.get('special')) == '7':
        result['prb'] = 'ribbon_medal.ribbon_medal_prb_rab'
    for role, field in [('prb', 'special'), ('attachment', 'ext')]:
        access_id = clean(row.get(field))
        if not access_id or clean(result.get(role)) or (role == 'attachment' and access_id == '87'):
            continue
        label = (role, access_id, clean(row.get(role + '_name')), clean(row.get(role + '_mission')))
        result[role] = catalog.get(label, '')
    return result


def history_values(row, previous):
    """Refresh only our delimited block. Preserve operator notes on either side."""
    start, end = '[MS ACCESS]', '[/MS ACCESS]'
    previous = previous or ''
    note = clean(row.get('note'))
    if 'history_version' not in row:
        return {'rm_note': note} if note and not previous else {}
    if clean(row['history_version']) != '1':
        raise Review('Unsupported order history format.')

    def count(key):
        raw = clean(row.get(key))
        if not re.fullmatch('[0-9]{1,9}', raw):
            raise Review('Invalid order history count.')
        return int(raw)

    orders, pending = count('orders'), count('pending')
    if pending > orders:
        raise Review('Undelivered count exceeds order count.')
    lines = [start, f'Orders: {orders}', f'Undelivered: {pending}']
    for key, label in [('note', 'Notes'), ('bn', 'Name BN'), ('cap', 'Cap'),
                       ('belt', 'Belt'), ('posting', 'Posting')]:
        value = clean(row.get(key))
        if start in value or end in value:
            raise Review('Access text contains a reserved note marker.')
        if value:
            lines.append(f'{label}: {value}')
    block = '\n'.join(lines + [end])
    if start in previous or end in previous:
        if previous.count(start) != 1 or previous.count(end) != 1 or previous.index(start) > previous.index(end):
            raise Review('Check MS ACCESS note markers before refreshing.')
        text = previous.split(start)[0] + block + previous.split(end)[1]
    else:
        text = block if not previous.strip() or previous.strip() == note else previous + '\n\n' + block
    return dict(rm_note=text, rm_access_pins=count('pins'), rm_access_velcro=count('velcro'))
