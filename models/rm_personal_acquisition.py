from odoo import fields, models


class PersonalAcquisition(models.Model):
    _inherit = 'rm.personal.acquisition'

    access_special_key = fields.Char(
        readonly=True,
        copy=False,
        groups='ribbon_medal.group_ribbon_medal_manager',
    )
    _sql_constraints = [
        ('access_special_unique', 'unique(access_special_key)', 'Access ribbon row already linked.'),
    ]
