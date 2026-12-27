from markupsafe import Markup

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class AccessPreview(models.TransientModel):
    _name = 'rm.access.preview'
    _description = 'Access Contact Preview'
    _order = 'id desc'
    _transient_max_hours = 2

    name = fields.Char(readonly=True)
    holder = fields.Char(readonly=True)
    company_id = fields.Many2one('res.company', readonly=True)
    partner_id = fields.Many2one('res.partner', readonly=True, ondelete='set null')
    state = fields.Selection(
        [
            ('NEW', 'New contact'),
            ('UPDATE', 'Update contact'),
            ('SAME', 'No changes'),
            ('REVIEW', 'Needs review'),
            ('DONE', 'Applied'),
            ('CANCEL', 'Discarded'),
        ],
        readonly=True,
    )
    message = fields.Text(readonly=True)
    comparison = fields.Html(readonly=True)
    snapshot = fields.Json(readonly=True)
    request_data = fields.Json(readonly=True)

    @api.model
    def _describe(self, partner, vals, incoming, existing, creates, updates, derived):
        def display(value):
            if isinstance(value, models.BaseModel):
                return value.display_name or ''
            return str(value or '')

        people = []
        model = self.env['res.partner']
        labels = {
            'name_eng': _('Nameplate (English)'),
            'name_bng': _('Nameplate (Bengali)'),
            'rm_cap_size': _('Cap Size'),
            'rm_belt_size': _('Belt Size'),
        }
        for key in (
            'name',
            'id_number',
            'mobile',
            'phone',
            'rank_id',
            'name_eng',
            'name_bng',
            'rm_cap_size',
            'rm_belt_size',
            'is_person',
            'rm_joining_date',
            'service_confirmation_date',
            'retirement_date',
            'bcs_batch',
            'current_workplace',
            'rm_note', 'rm_access_pins', 'rm_access_velcro',
            'email',
            'access_holder_key',
        ):
            old = partner[key] if partner else False
            field = model._fields[key]
            new = vals.get(key, old)
            if key in vals and field.type == 'many2one':
                new = self.env[field.comodel_name].browse(new)
            if key in vals or old or key in labels or key in ('name', 'id_number', 'mobile', 'phone'):
                people.append([labels.get(key, field.string), display(old), display(new),
                               'Change' if key in vals else 'Keep'])

        def ribbon(prb, year, attachment):
            return ' · '.join(
                [
                    prb.rule_category_id.name,
                    prb.display_name or '',
                    str(year or '—'),
                    attachment.display_name or 'No attachment',
                ]
            )

        adds = {v['access_special_key'] for v in creates}
        edits = {v['access_special_key']: r for r, v in updates}
        linked = {r.access_special_key: r for r in existing if r.access_special_key}
        awards = []
        for key, data in incoming:
            row = edits.get(key) or linked.get(key)
            before = ribbon(row.prb_id, row.award_year, row.attachment_id) if row else ''
            after = ribbon(
                self.env['rm.prb'].browse(data['prb_id']),
                data['award_year'],
                self.env['rm.attachment'].browse(data['attachment_id']),
            )
            operation = 'Add' if key in adds else 'Update' if key in edits else 'Keep'
            awards.append([key.rsplit('_', 1)[-1], before, after, operation])
        for key in derived:
            awards.append([key.rsplit('_', 1)[-1], '', 'Automatic service rule', 'Skip'])
        return {
            'person': partner.id if partner else 0,
            'people': people,
            'awards': awards,
            'values': {k: str(v) for k, v in vals.items()},
            'incoming': [[k, v] for k, v in incoming],
            'existing': sorted([[r.id, str(r.write_date), r.access_special_key or ''] for r in existing]),
            'changed': str(partner.write_date) if partner else '',
        }

    @api.model
    def _render_comparison_table(self, title, rows):
        html = (
            Markup(
                '<h4>%s</h4><div class="table-responsive"><table class="table table-sm table-bordered"><thead><tr><th>Field / Row</th><th>Current Odoo</th><th>After approval</th><th>Action</th></tr></thead><tbody>'
            )
            % title
        )
        for field, before, after, action in rows:
            css = 'table-success' if action in ('Change', 'Add', 'Update') else ''
            html += Markup('<tr class="%s"><td style="white-space:pre-wrap">%s</td><td style="white-space:pre-wrap">%s</td><td style="white-space:pre-wrap">%s</td><td style="white-space:pre-wrap">%s</td></tr>') % (
                css,
                field,
                before or '—',
                after or '—',
                action,
            )
        return html + Markup('</tbody></table></div>')

    @api.model
    def _prepare(self, source, row, result, plan):
        holder, state, pid, added, edited, detail = result
        html = self._render_comparison_table(
            'Contact',
            plan.get('people')
            or [[key, '', row.get(key) or '', 'Review'] for key in ('name', 'bp', 'phone', 'rank', 'force')],
        )
        if plan.get('awards'):
            html += self._render_comparison_table('Awards and missions', plan['awards'])
        return self.create(
            {
                'name': 'Access #%s — %s' % (holder, row.get('name') or 'Contact'),
                'holder': holder,
                'company_id': self.env.company.id,
                'partner_id': pid or False,
                'state': state,
                'snapshot': plan,
                'comparison': html,
                'message': '%s | New ribbons %s | Updated or linked %s' % (detail, added, edited),
                'request_data': {'source': source, 'row': row},
            }
        )

    def _check_pending(self):
        self.ensure_one()
        self.check_access('write')
        if self.create_uid != self.env.user or self.company_id != self.env.company:
            raise UserError(_('Use the original Access login and company.'))
        if self.state in ('DONE', 'CANCEL'):
            raise UserError(_('This preview has already been closed.'))

    def action_apply(self):
        self._check_pending()
        if self.state not in ('NEW', 'UPDATE'):
            raise UserError(_('No changes can be applied.'))
        req = self.request_data
        contacts = self.env['res.partner']
        plan = {}
        result = contacts._access_process(req['source'], [req['row']], False, plan)[0]
        if result[1] != self.state or plan != self.snapshot:
            raise UserError(_('Odoo data or matching changed. Run PreviewHolder again in Access.'))
        saved = contacts._access_process(req['source'], [req['row']], True)[0]
        if saved[1] != self.state or not saved[2]:
            raise UserError(_('Changes were not saved. Run PreviewHolder again in Access.'))
        self.write(
            {
                'state': 'DONE',
                'partner_id': saved[2],
                'message': saved[5],
                'request_data': False,
                'snapshot': False,
            }
        )
        return self.action_open_partner()

    def action_open_partner(self):
        self.ensure_one()
        self.check_access('read')
        if not self.partner_id:
            raise UserError(_('No saved contact is linked.'))
        self.partner_id.check_access('read')
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'res.partner',
            'res_id': self.partner_id.id,
            'views': [(False, 'form')],
            'target': 'current',
        }

    def action_discard(self):
        self._check_pending()
        self.write(
            {
                'state': 'CANCEL',
                'request_data': False,
                'snapshot': False,
                'message': 'Discarded without changing the contact or ribbons.',
            }
        )
        return {'type': 'ir.actions.client', 'tag': 'reload'}
