import re
from collections import Counter
from datetime import date

from psycopg2 import IntegrityError

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.addons.ribbon_medal.tools.bulk_order import _identifier, _mobile_key

from ..policy import (
    Review,
    read_catalog,
    history_values,
    map_ribbon,
    choose,
    clean,
    external_id,
    plan_ribbons,
    ribbon_values,
    row_key,
)

MANAGER = 'ribbon_medal.group_ribbon_medal_manager'


def number(value):
    digits = re.sub(r'[().\s-]', '', _identifier(value))
    if re.fullmatch('1[3-9][0-9]{8}', digits):
        digits = '0' + digits
    return _mobile_key(digits) or (digits if re.fullmatch(r'[0-9]{7,15}', digits) else '')


class ResPartner(models.Model):
    _inherit = 'res.partner'

    access_holder_key = fields.Char(copy=False, groups=MANAGER, readonly=True)
    access_phone_key = fields.Char(compute='_compute_access_numbers', store=True, index=True, groups=MANAGER)
    access_mobile_key = fields.Char(compute='_compute_access_numbers', store=True, index=True, groups=MANAGER)
    _sql_constraints = [
        ('access_holder_unique', 'unique(access_holder_key)', 'Access holder already linked.'),
    ]

    @api.depends('phone', 'mobile')
    def _compute_access_numbers(self):
        for item in self:
            item.access_phone_key = number(item.phone) or False
            item.access_mobile_key = number(item.mobile) or False

    @api.model
    def rm_access_export(self, source, rows, apply=False):
        """XML-RPC contract. One response per holder, in input order."""
        return self._access_process(source, rows, apply)

    @api.model
    def rm_access_preview(self, source, rows, apply=False):
        if apply is not False or not isinstance(rows, list) or len(rows) != 1:
            raise UserError('Browser preview requires one holder and no write flag.')
        plan = {}
        result = self._access_process(source, rows, False, plan)[0]
        preview = self.env['rm.access.preview']._prepare(source, rows[0], result, plan)
        action = self.env.ref('ribbon_access_sync.action_rm_access_preview')
        return [[*result, action.id, preview.id]]

    def _access_process(self, source, rows, apply, plan=None):
        if not self.env.user.has_group(MANAGER):
            raise AccessError('Ribbon Medal manager required.')
        if not isinstance(source, str) or not re.fullmatch('[a-z][a-z0-9_]{0,31}', source):
            raise UserError('Invalid Access source code.')
        if not isinstance(rows, list) or not 1 <= len(rows) <= 50 or type(apply) is not bool:
            raise UserError('Expected 1 to 50 holders and a Boolean apply flag.')
        if any(not isinstance(r, dict) for r in rows):
            raise UserError('Expected holder records.')
        catalog = read_catalog()
        refs = {}

        def resolve(xid, model):
            if (xid, model) not in refs:
                obj = self.env.ref(xid, raise_if_not_found=False)
                if not obj or obj._name != model or not obj.exists() or not getattr(obj, 'active', True):
                    raise Review('Check external ID for ' + model + ' — ' + xid)
                obj.check_access('read')
                refs[xid, model] = obj
            return refs[xid, model]

        def keys(row):
            return (
                clean(row.get('holder')),
                _identifier(clean(row.get('bp'))),
                number(clean(row.get('phone'))),
            )

        counts = Counter((i, k) for row in rows for i, k in enumerate(keys(row)) if k)
        results = []
        for row in rows:
            values = keys(row)
            holder = values[0]
            try:
                with self.env.cr.savepoint():
                    if any(k and counts[i, k] > 1 for i, k in enumerate(values)):
                        raise Review('Duplicate holder, BP or number in this batch.')
                    result = self._access_one(source, row, apply, resolve, catalog, plan)
            except (Review, UserError, IntegrityError) as error:
                refs.clear()
                msg = (
                    'Database constraint conflict. Check duplicate links.'
                    if isinstance(error, IntegrityError)
                    else str(error)
                )
                result = ['REVIEW', 0, 0, 0, msg[:450]]
            results.append([holder, *result])
        return results

    def _access_one(self, source, row, apply, resolve, catalog, plan=None):
        key = row_key(source, row.get('holder'))
        if row.get('duplicate'):
            raise Review('BP repeated in RibonHolder. Resolve source duplicates first.')
        bp = clean(row.get('bp'))
        raw = clean(row.get('phone'))
        phone = number(raw)
        if raw and not phone:
            raise Review('Invalid phone. Correct the number or leave it blank.')
        if not (bp or phone):
            raise Review('Missing BP and phone.')
        terms = [('access_holder_key', '=', key)]
        if bp:
            terms.append(('rm_bulk_bp_key', '=', _identifier(bp)))
        if phone:
            terms.extend([('access_mobile_key', '=', phone), ('access_phone_key', '=', phone)])
        domain = (
            [
                ('company_id', 'in', [False, self.env.company.id]),
                ('is_company', '=', False),
                ('type', '=', 'contact'),
            ]
            + ['|'] * (len(terms) - 1)
            + terms
        )
        matches = self.with_context(active_test=False).search(domain, limit=2)
        partner = choose(matches, key, _identifier(bp), _identifier)
        if partner and not bp and phone not in (number(partner.mobile), number(partner.phone)):
            raise Review('Stored holder link has no matching BP or number.')
        if partner:
            partner = self.browse(partner.id)
        pid = partner.id if partner else 0
        vals = {'access_holder_key': key, 'is_person': True}
        if bp and not (partner and partner.id_number):
            vals['id_number'] = bp
        if phone and (not partner or phone not in (number(partner.mobile), number(partner.phone))):
            if partner and partner.mobile and partner.phone:
                raise Review('Both phone fields already contain other numbers.')
            vals['phone' if partner and partner.mobile else 'mobile'] = phone
        for src, dst in [
            ('name', 'name'),
            ('en', 'name_eng'),
            ('bn', 'name_bng'),
            ('email', 'email'),
        ]:
            value = clean(row.get(src))
            if value:
                vals[dst] = value
        vals.update(history_values(row, partner['rm_note'] if partner else ''))
        if not partner and not vals.get('name'):
            raise Review('Missing contact name.')
        for src, dst in [
            ('joining', 'rm_joining_date'),
            ('confirmation', 'service_confirmation_date'),
            ('retirement', 'retirement_date'),
        ]:
            value = clean(row.get(src))
            if value:
                try:
                    vals[dst] = date.fromisoformat(value)
                except ValueError as exc:
                    raise Review('Invalid service date.') from exc
        self._access_relations(row, vals, resolve)
        if (
            partner
            and partner.force_id
            and row.get('force')
            and _identifier(partner.force_id.name) != _identifier(row['force'])
        ):
            raise Review('Existing personnel belongs to another force.')
        if partner:
            vals = {
                field: value
                for field, value in vals.items()
                if (partner[field].id if partner._fields[field].type == 'many2one' else partner[field])
                != value
            }
            partner.check_access('write')
        else:
            vals.update(company_id=self.env.company.id, type='contact', is_company=False)
            self.check_access('create')

        ribbons = row.get('ribbons', [])
        if not isinstance(ribbons, list) or len(ribbons) > 500:
            raise Review('Invalid ribbon list.')
        incoming = []
        derived = []
        for r in ribbons:
            if not isinstance(r, dict):
                raise Review('Invalid special row.')
            rid = row_key(source, r.get('rid'))
            try:
                data = ribbon_values(map_ribbon(r, catalog), resolve)
            except Review as error:
                raise Review(
                    'Special row %s (PRB %s, extension %s) — %s'
                    % (r.get('rid'), r.get('special'), r.get('ext'), error)
                ) from error
            if data is None:
                derived.append(rid)
            else:
                incoming.append((rid, data))
        model = self.env['rm.personal.acquisition']
        existing = model
        if derived and model.with_context(active_test=False).search_count(
            [('access_special_key', 'in', derived)], limit=1
        ):
            raise Review('Previously imported ribbon now marked as derived. Check manually.')
        if incoming:
            lookup = [('access_special_key', 'in', [k for k, v in incoming])]
            if pid:
                lookup = ['|', ('person_id', '=', pid)] + lookup
            existing = model.with_context(active_test=False).search(lookup)
        creates, updates = plan_ribbons(pid, incoming, existing)
        status = 'NEW' if not pid else ('UPDATE' if vals or creates or updates else 'SAME')
        if plan is not None:
            plan.update(
                self.env['rm.access.preview']._describe(
                    partner, vals, incoming, existing, creates, updates, derived
                )
            )
        if apply:
            if not pid:
                partner = self.create(vals)
                pid = partner.id
            elif vals:
                partner.write(vals)
            for target, changes in updates:
                target.write(changes)
            if creates:
                model.create([dict(v, person_id=pid) for v in creates])
        detail = 'Saved' if apply else 'Preview only'
        if vals:
            detail += ' | Fields: ' + ', '.join(sorted(vals))
        if derived:
            detail += ' | Automatic categories omitted: ' + str(len(derived))
        if not row.get('joining'):
            detail += ' | No complete joining date from Access'
        return [status, pid, len(creates), len(updates), detail]

    def _access_relations(self, row, vals, resolve):
        for key, field, model in [
            ('rank', 'rank_id', 'rm.ranks'),
            ('unit', 'current_workplace', 'rm.unit'),
            ('batch', 'bcs_batch', 'rm.bcs.batch'),
        ]:
            token = clean(row.get(key))
            if not token:
                continue
            if key == 'rank' and _identifier(row.get('force')) == 'police':
                token = {
                    'addl ig': 'Add IGP',
                    'addl sp': 'Add SP',
                    'addl dig': 'Add DIG',
                    'senior asp': 'SrASP',
                }.get(_identifier(token), token)
            if token.startswith('@'):
                obj = resolve(external_id(token[1:]), model)
            else:
                domain = [('name', '=ilike', token)]
                if key == 'rank':
                    domain = ['|', ('code', '=ilike', token)] + domain
                    if clean(row.get('force')):
                        domain.insert(0, ('force_id.name', '=ilike', clean(row['force'])))
                if '%' in token or '_' in token:
                    raise Review('Use @module.xml_id for ' + key)
                obj = self.env[model].search(domain, limit=2)
                if len(obj) != 1:
                    raise Review('Unknown or ambiguous ' + key + '. Check the Access mapping.')
            vals[field] = obj.id
