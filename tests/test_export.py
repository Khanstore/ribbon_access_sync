from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestAccessExport(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env.user.write(
            {
                'groups_id': [
                    (4, self.env.ref('ribbon_medal.group_ribbon_medal_manager').id)
                ]
            }
        )
        self.people = self.env['res.partner']
        self.data = {
            'holder': '19',
            'bp': 'TEST-ACCESS-1900',
            'name': 'Demo & QA',
            'bn': 'নমুনা',
            'ribbons': [
                {
                    'rid': '33',
                    'prb': 'ribbon_medal_prb_ppm_sheba',
                    'year': '2020',
                    'ext': '87',
                },
                {
                    'rid': '36',
                    'prb': 'ribbon_medal_prb_unamid',
                    'year': '2021',
                    'ext': '30',
                    'attachment': 'attachment_2',
                },
            ],
        }

    def send(self, apply=True):
        return self.people.rm_access_export('qa_ribbon', [self.data], apply)[0]

    def test_preview_create_repeat_edit(self):
        self.assertEqual(self.send(False)[1:4], ['NEW', 0, 2])
        response = self.send()
        self.assertEqual(response[1], 'NEW', response)
        person = self.people.browse(response[2])
        self.assertEqual(self.send()[1], 'SAME')
        self.assertEqual(len(person.personal_acquisition_ids), 2)
        self.assertEqual(
            person.mission_ledger_ids.attachment_id,
            self.env.ref('ribbon_medal.attachment_2'),
        )
        self.assertFalse(person.personal_award_ledger_ids.attachment_id)
        self.data['ribbons'][1].update(ext='87', year='2022')
        self.assertEqual(self.send()[3:5], [0, 1])
        self.assertEqual(person.mission_ledger_ids.award_year, 2022)
        self.assertFalse(person.mission_ledger_ids.attachment_id)

    def test_phone_match_and_conflict(self):
        contact = self.people.create(
            {'name': 'Test contact', 'phone': '+880 1700-000001'}
        )
        self.data['phone'] = '01700000001'
        self.assertEqual(self.send()[2], contact.id)
        self.data.update(bp='OTHER-1900', name='Wrong')
        self.assertEqual(self.send()[1], 'REVIEW')
        self.assertNotEqual(contact.name, 'Wrong')

    def test_missing_external_id(self):
        self.data['ribbons'][1]['prb'] = 'missing_prb_for_test'
        self.assertEqual(self.send()[1], 'REVIEW')
        self.assertFalse(
            self.people.search([('access_holder_key', '=', 'qa_ribbon_19')])
        )

    def browser_preview(self):
        result = self.people.rm_access_preview('qa_web', [self.data], False)[0]
        self.assertEqual(len(result), 8)
        return self.env['rm.access.preview'].browse(result[-1])

    def test_browser_preview_and_discard(self):
        preview = self.browser_preview()
        self.assertEqual(preview.state, 'NEW')
        self.assertFalse(preview.partner_id)
        preview.action_discard()
        self.assertFalse(self.people.search([('access_holder_key', '=', 'qa_web_19')]))

    def test_browser_apply_and_stale_guard(self):
        from odoo.exceptions import UserError
        preview = self.browser_preview()
        preview.action_apply()
        self.assertEqual(preview.state, 'DONE')
        self.assertEqual(len(preview.partner_id.personal_acquisition_ids), 2)
        self.data['name'] = 'Access update'
        pending = self.browser_preview()
        self.assertEqual(pending.state, 'UPDATE')
        pending.partner_id.write({'name': 'Newer Odoo edit'})
        with self.assertRaises(UserError):
            pending.action_apply()
        self.assertEqual(pending.partner_id.name, 'Newer Odoo edit')

    def test_preview_sql_table_name(self):
        self.assertEqual(self.env['rm.access.preview']._table, 'rm_access_preview')

    def test_special_seven_mission_and_reimport(self):
        self.data['ribbons'] = [{
            'rid': '391', 'special': '7', 'year': '2020', 'ext': '87',
            'prb': 'ribbon_medal_prb_shadhinata',
        }]
        preview = self.browser_preview()
        self.assertEqual(preview.state, 'NEW')
        self.assertIn('RAB/SRB', preview.comparison)
        preview.action_apply()
        row = preview.partner_id.mission_ledger_ids
        self.assertEqual(row.prb_id, self.env.ref('ribbon_medal.ribbon_medal_prb_rab'))
        self.assertFalse(row.attachment_id)
        self.assertEqual(row.award_year, 2020)
        self.assertEqual(self.browser_preview().state, 'SAME')
