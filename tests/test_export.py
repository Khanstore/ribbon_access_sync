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

    def test_unmapped_rank_still_saves_both_acquisitions(self):
        self.data.update(rank='Unknown', rank_source_id='990', force='Police',
                         history_version='1', orders='0', pending='0', pins='0', velcro='0')
        preview = self.browser_preview()
        self.assertEqual(preview.state, 'NEW')
        self.assertIn('ID: 990', preview.message)
        preview.action_apply()
        partner = preview.partner_id
        self.assertFalse(partner.rank_id)
        self.assertIn('Force: Police', partner.rm_note)
        self.assertEqual(len(partner.personal_acquisition_ids), 2)
        self.assertEqual(self.browser_preview().state, 'SAME')
        self.data.update(rank='Sr SP', rank_source_id='93')
        self.browser_preview().action_apply()
        self.assertEqual(partner.rank_id.code, 'Sr SP')
        self.data.update(rank='TI', rank_source_id='49')
        self.browser_preview().action_apply()
        self.assertEqual(partner.rank_id.code, 'Sr SP')
        self.assertIn('existing rank kept', partner.rm_note)


    def test_measurements_preview_and_reimport(self):
        person = self.people.create({
            'name': 'Demo & QA', 'id_number': self.data['bp'], 'is_person': True,
            'name_eng': 'Old nameplate', 'rm_cap_size': 'M', 'rm_belt_size': '32',
            'rm_note': 'Local access note', 'comment': '<p>Keep internal note</p>',
        })
        self.data.update(en='A. Rahman', bn='রহমান', cap='56 cm', belt='34 1/2 in',
                         note='Access note', posting='Unit A', history_version='1',
                         orders='7', pending='2', pins='3', velcro='4')
        preview = self.browser_preview()
        self.assertEqual(preview.state, 'UPDATE')
        values = preview.snapshot['values']
        self.assertEqual(values['rm_cap_size'], '56 cm')
        self.assertEqual(values['rm_belt_size'], '34 1/2 in')
        for label in ('Nameplate (English)', 'Nameplate (Bengali)', 'Cap Size', 'Belt Size'):
            self.assertIn(label, preview.comparison)
        self.assertEqual(person.rm_cap_size, 'M')
        preview.action_apply()
        self.assertEqual(preview.partner_id, person)
        self.assertEqual(person.name_eng, 'A. Rahman')
        self.assertEqual(person.name_bng, 'রহমান')
        self.assertEqual(person.rm_cap_size, '56 cm')
        self.assertEqual(person.rm_belt_size, '34 1/2 in')
        self.assertIn('Local access note', person.rm_note)
        self.assertIn('Notes: Access note', person.rm_note)
        self.assertIn('Orders: 7', person.rm_note)
        self.assertIn('Keep internal note', person.comment)
        self.assertEqual(self.browser_preview().state, 'SAME')
        self.assertEqual(len(person.personal_acquisition_ids), 2)

        self.data.update(cap='  ', belt='', en='', bn='')
        preview = self.browser_preview()
        for key in ('rm_cap_size', 'rm_belt_size', 'name_eng', 'name_bng'):
            self.assertNotIn(key, preview.snapshot['values'])
        if preview.state == 'UPDATE':
            preview.action_apply()
        self.assertEqual(person.rm_cap_size, '56 cm')
        self.assertEqual(person.rm_belt_size, '34 1/2 in')
        self.assertEqual(person.name_eng, 'A. Rahman')
        self.assertEqual(person.name_bng, 'রহমান')
        self.assertEqual(len(person.personal_acquisition_ids), 2)

    def test_measurements_on_new_contact(self):
        self.data.update(en='A. Rahman', cap='L', belt='36')
        result = self.send()
        self.assertEqual(result[1], 'NEW', result)
        person = self.people.browse(result[2])
        self.assertEqual(person.name_eng, 'A. Rahman')
        self.assertEqual(person.rm_cap_size, 'L')
        self.assertEqual(person.rm_belt_size, '36')
        self.assertEqual(self.send()[1], 'SAME')
