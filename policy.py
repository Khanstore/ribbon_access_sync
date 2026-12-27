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


def personnel_text_values(row):
    """Map nonempty Access text to existing Odoo contact fields.

    Measurements are strings: preserve units, fractions and size labels.
    Missing/blank incoming values must not clear the saved contact.
    """
    values = {}
    for source, target in (
        ('name', 'name'),
        ('en', 'name_eng'),
        ('bn', 'name_bng'),
        ('cap', 'rm_cap_size'),
        ('belt', 'rm_belt_size'),
        ('email', 'email'),
    ):
        value = clean(row.get(source))
        if value:
            values[target] = value
    return values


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


def history_values(row, previous, warning=""):
    """Refresh only our delimited block. Preserve operator notes on either side."""
    start, end = '[MS ACCESS]', '[/MS ACCESS]'
    previous = previous or ''
    note = clean(row.get('note'))
    if warning:
        warning = warning.replace(start, '(MS ACCESS)').replace(end, '(/MS ACCESS)')
    if 'history_version' not in row:
        if not warning:
            return {'rm_note': note} if note and not previous else {}
        text = previous or note
        if warning not in text.splitlines():
            text = (text + '\n' + warning).strip()
        return {'rm_note': text}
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
    if warning:
        lines.append(warning)
    block = '\n'.join(lines + [end])
    if start in previous or end in previous:
        if previous.count(start) != 1 or previous.count(end) != 1 or previous.index(start) > previous.index(end):
            raise Review('Check MS ACCESS note markers before refreshing.')
        text = previous.split(start)[0] + block + previous.split(end)[1]
    else:
        text = block if not previous.strip() or previous.strip() == note else previous + '\n\n' + block
    return dict(rm_note=text, rm_access_pins=count('pins'), rm_access_velcro=count('velcro'))


def rank_key(text):
    return ' '.join(clean(text).casefold().split())


class RankIndex:
    """Per-request index. Only a unique active candidate in the source force is usable."""

    def __init__(self, ranks):
        self.entries = {}
        self.aliases = {}
        self.targets = {}
        with Path(__file__).with_name('rank_map.csv').open(encoding='utf-8-sig', newline='') as file:
            for item in csv.DictReader(file):
                force, label, code = (rank_key(item[k]) for k in ('Force', 'SourceRank', 'Code'))
                key = force, item['RankID']
                if key in self.entries:
                    raise Review('Duplicate force and rank ID in rank_map.csv.')
                self.entries[key] = label, code
                self.aliases.setdefault((force, label), set()).add(code)
        for rank in ranks:
            if rank.active:
                for value in (rank.name, rank.code):
                    if value:
                        self.targets.setdefault((rank_key(rank.force_id.name), rank_key(value)), set()).add(rank.id)

    def match(self, row, resolve):
        force = rank_key(row.get('force'))
        rid = clean(row.get('rank_source_id'))
        token = clean(row.get('rank'))
        label = rank_key(token)
        if not force:
            return None, 'missing force'
        if token.startswith('@'):
            try:
                obj = resolve(external_id(token[1:]), 'rm.ranks')
            except Review:
                return None, 'unknown external ID'
            if rank_key(obj.force_id.name) != force:
                return None, 'external ID belongs to another force'
            return obj.id, ''
        mapped = self.entries.get((force, rid))
        if mapped:
            expected, code = mapped
            if label and label not in (expected, code):
                return None, 'ID and name disagree'
            keys = {code, expected}
        elif not label:
            return None, 'missing rank'
        else:
            keys = {label} | self.aliases.get((force, label), set())
        candidates = set()
        for key in keys:
            candidates.update(self.targets.get((force, key), ()))
        if len(candidates) == 1:
            return next(iter(candidates)), ''
        return None, 'ambiguous rank' if candidates else 'unmapped rank'


def rank_values(row, current_id, index, resolve):
    if not any(key in row for key in ('rank', 'rank_source_id')):
        return {}, ''
    target, reason = index.match(row, resolve)
    if target and not current_id:
        return {'rank_id': target}, ''
    if target == current_id and target:
        return {}, ''
    label, rid, force = (clean(row.get(k)) or '-' for k in ('rank', 'rank_source_id', 'force'))
    source = f'Rank: {label} | ID: {rid} | Force: {force}'
    action = 'existing rank kept' if current_id else 'rank left blank'
    return {}, f'{source} ({reason or "different rank"}, {action})'
